"""Main-graph bridge. Run identity is checkpointed before entering the child graph."""

import threading
import time
from functools import lru_cache
from pathlib import Path

from langchain_core.callbacks import BaseCallbackHandler
from langgraph.errors import GraphInterrupt

from betterchatbi.analysis.execution.docker import DockerExecutor
from betterchatbi.analysis.models import AnalysisConfig, now
from betterchatbi.analysis.store import EvidenceStore, encode
from betterchatbi.analysis.tools.runtime import AnalysisRuntime
from betterchatbi.analysis.validation import read_report, submit_report
from betterchatbi.runtime.limits import ExecutionBudgetExceeded
from betterchatbi.runtime.resources import DEFAULT_DATA_SOURCE


class AnalysisService:
    def __init__(self, config: AnalysisConfig, model, resources_factory, *, store=None, resources_for_source=None):
        self.config, self.model, self.resources_factory = (
            config,
            model,
            lru_cache(maxsize=1)(resources_factory),
        )
        self.resources_for_source = resources_for_source
        self.store = store or EvidenceStore(config.evidence_dir)
        self.store.prune(config.retention_days)
        self.executor = DockerExecutor(config)
        self.cancellations = {}

    def extend_model_budget(self, session, run, limit, reason):
        """Local operator recovery only; no model tool or HTTP endpoint exposes this method."""
        record = self.store.get(session, run, "run")
        old = record.get("model_call_limit", self.config.max_model_calls)
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit <= old
            or limit > self.config.max_model_calls * 2
            or not reason
        ):
            raise ValueError(
                "recovery budget must increase once within twice the configured model limit"
            )
        record["model_call_limit"] = limit
        record.setdefault("budget_adjustments", []).append(
            {
                "old_limit": old,
                "new_limit": limit,
                "reason": reason,
                "created_at": now(),
            }
        )
        self.store.save("run", run, session, run, record)
        return record["budget_adjustments"][-1]

    def database_schema(self, source=DEFAULT_DATA_SOURCE):
        """Supply real column names without spending a business query on schema discovery."""
        factory = self._source_factory(source)
        resources = factory()
        catalog = getattr(resources, "catalog", None)
        if not callable(getattr(catalog, "get_table_list", None)):
            return {}
        columns = resources.adapter.list_columns(catalog.get_table_list())
        return {
            "dialect": resources.adapter.dialect,
            "tables": {table: sorted(names) for table, names in columns.items()},
        }

    def _source_factory(self, source):
        if self.resources_for_source is None:
            return self.resources_factory
        return lambda: self.resources_for_source(source)

    def cancel(self, session, run):
        self.store.get(session, run, "run")
        self.cancellations.setdefault(run, threading.Event()).set()
        return {"status": "cancellation_requested", "run_id": run}

    def start(self, session, turn, task, request=""):
        return self.store.create_run(session, turn, task.model_dump(), request)

    def invoke(self, session, run, config):
        record = self.store.get(session, run, "run")
        reports = self.store.list(session, run, "report")
        if record["status"] != "running" and reports:
            return read_report(self.store, session, reports[-1])
        started = time.monotonic()
        source = config.get("configurable", {}).get("data_source", DEFAULT_DATA_SOURCE)
        runtime = AnalysisRuntime(
            self.store, session, run, self.config, self._source_factory(source), self.executor
        )
        runtime.cancel_event = self.cancellations.setdefault(run, threading.Event())
        runtime.remaining = lambda: (
            self.config.run_seconds
            - record["active_seconds"]
            - (time.monotonic() - started)
        )
        owner = self

        class Budget(BaseCallbackHandler):
            raise_error = True

            def on_chat_model_start(self, serialized, messages, **kwargs):
                if runtime.cancel_event.is_set():
                    raise ValueError("cancelled")
                if runtime.remaining() <= 0:
                    raise ExecutionBudgetExceeded("budget_exhausted:wall_clock")
                try:
                    owner.store.consume(
                        session,
                        run,
                        "models",
                        record.get("model_call_limit", owner.config.max_model_calls),
                    )
                except ValueError as exc:
                    raise ExecutionBudgetExceeded(str(exc)) from exc

        child_config = dict(config)
        callbacks = config.get("callbacks")
        if callbacks is not None and not isinstance(callbacks, list):
            callbacks = callbacks.copy()
            callbacks.add_handler(Budget(), inherit=True)
        else:
            callbacks = [*(callbacks or []), Budget()]
        child_config["callbacks"] = callbacks
        child_config["recursion_limit"] = 100
        try:
            from betterchatbi.analysis.agent import build_data_analysis_agent

            graph = build_data_analysis_agent(self.model, runtime)
            result = graph.invoke(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": encode(
                                {
                                    "task": record["task"],
                                    "database_schema": (
                                        self.database_schema(source) if source != DEFAULT_DATA_SOURCE else self.database_schema()
                                    )
                                    if not record["task"]["input_dataset_ids"]
                                    else {},
                                    "input_datasets": [
                                        self.store.get(session, identity, "dataset")
                                        for identity in record["task"][
                                            "input_dataset_ids"
                                        ]
                                    ],
                                }
                            ).decode(),
                        }
                    ]
                },
                config=child_config,
            )
            if result.get("__interrupt__"):
                raise GraphInterrupt(result["__interrupt__"])
            reports = self.store.list(session, run, "report")
            if not reports and not runtime.cancel_event.is_set():
                # A text-only final answer is not a persisted, validated report.
                # Allow one bounded completion using the same history and budgets.
                result = graph.invoke(
                    {
                        "messages": [
                            *result.get("messages", []),
                            {
                                "role": "user",
                                "content": "你尚未调用 submit_analysis_report，任务尚未完成。"
                                "请复用上面已成功的证据和产物，立即提交结构化报告；"
                                "不要重复查询或绘图。只发布已有证据支持的数值，"
                                "未完成部分明确写入 limitations/unresolved_questions。",
                            },
                        ]
                    },
                    config=child_config,
                )
                if result.get("__interrupt__"):
                    raise GraphInterrupt(result["__interrupt__"])
                reports = self.store.list(session, run, "report")
            cancelled = runtime.cancel_event.is_set()
            report = (
                reports[-1]
                if reports
                else submit_report(
                    self.store,
                    session,
                    run,
                    [],
                    ["子 Agent 未提交报告"],
                    status="cancelled" if cancelled else "failed",
                )
            )
            if cancelled:
                report["status"] = "cancelled"
            record["status"] = report["status"]
            self.store.save("report", report["report_id"], session, run, report)
            return read_report(self.store, session, report)
        except GraphInterrupt:
            raise
        except Exception as exc:
            runtime.abort_pending(str(exc))
            cancelled = str(exc) == "cancelled" or runtime.cancel_event.is_set()
            reports = self.store.list(session, run, "report")
            if reports:
                report = read_report(self.store, session, reports[-1])
                report["status"] = "partial" if report["claims"] else "failed"
                report["limitations"].append(str(exc)[:1000])
                self.store.save("report", report["report_id"], session, run, report)
            else:
                report = submit_report(
                    self.store,
                    session,
                    run,
                    [],
                    [str(exc)[:1000]],
                    status="cancelled" if cancelled else "failed",
                )
            if cancelled:
                report["status"] = "cancelled"
            record["status"] = report["status"]
            self.store.save("report", report["report_id"], session, run, report)
            return report
        finally:
            record["active_seconds"] += time.monotonic() - started
            self.store.save("run", run, session, run, record)


def load_analysis_service(model, resources_factory, config_path=None, *, resources_for_source=None):
    from betterchatbi.runtime.resources import CONFIG_PATH, _read_config, create_llm

    path = Path(config_path or CONFIG_PATH)
    if not path.is_file():
        return None
    raw = _read_config(path)
    config = AnalysisConfig.model_validate(raw.get("analysis") or {})
    if not config.enabled:
        return None
    root = Path(config.evidence_dir)
    if not root.is_absolute():
        config = config.model_copy(update={"evidence_dir": str(path.parent / root)})
    if config.model:
        model = create_llm(path, config={**raw, "default_llm": config.model})
    return AnalysisService(config, model, resources_factory, resources_for_source=resources_for_source)


def load_analysis_store(config_path=None):
    """Open existing archives even when new analyses are disabled; no Docker/DeepAgents."""
    from betterchatbi.runtime.resources import CONFIG_PATH, _read_config

    path = Path(config_path or CONFIG_PATH)
    raw = _read_config(path) if path.is_file() else {}
    root = Path((raw.get("analysis") or {}).get("evidence_dir", "var/analysis"))
    if not root.is_absolute():
        root = path.parent / root
    return EvidenceStore(root) if (root / "evidence.sqlite").is_file() else None
