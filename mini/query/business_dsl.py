"""Business-readable query plan used as the input to SQL generation."""

import json
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from mini.runtime.structured import structured_call

Clause = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1)]
DSL_DRAFT_ERROR = "这次没能整理出查询内容。请重新发送问题试试。"


class BusinessDSL(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source: Clause | Annotated[list[Clause], Field(min_length=1)]
    metrics: list[Clause] = Field(min_length=1)
    filters: list[Clause]
    grouping: list[Clause]
    ordering: list[Clause]
    limit: int | None = Field(ge=1, strict=True)

    @field_validator("source")
    @classmethod
    def normalize_source(cls, value: str | list[str]) -> str:
        return "；".join(value) if isinstance(value, list) else value


def draft_business_dsl(
    question: str, context: str, previous_dsl: dict, feedback: str, llm: Any,
) -> dict:
    plan = structured_call(
        llm, BusinessDSL,
        "把查数需求写成一张业务同事能独立确认的查询清单。用日常中文，每条说清一件事，"
        "优先沿用用户的业务用词。只写业务对象和规则，避免 SQL、数据库表名、字段名、函数名和技术术语。"
        "source 优先用一段文字写数据来自哪些业务记录。需要合并多类记录时，说清按什么对应，以及找不到对应记录时是否仍计入。"
        "metrics 写用户会看到什么，以及怎么算。用‘同一个订单只算一次’表达去重，"
        "用‘已付款订单数除以全部订单数’表达具体比率，保留单位和分母。"
        "filters 写哪些记录算进去。时间尽量写成清楚的日期或业务时段，有边界时说明是否包含当天。"
        "grouping 写按什么分别看，例如‘按付款月份’。ordering 写按什么排、从大到小还是从小到大。"
        "limit 写业务要求的最多条数。没有筛选、分组或排序时用空数组，没有条数限制时用 null。"
        "示例只用于说明表达方式。保留当前需求和目录中的实际业务规则，禁止擅自补充规则。"
        "有人工修改意见时，以修改意见为准并保留其余查询规则。",
        json.dumps({
            "查数需求": question, "数据目录与业务规则": context,
            "上一版 DSL": previous_dsl, "人工修改意见": feedback,
        }, ensure_ascii=False),
    )
    return plan.model_dump()


def approved_dsl_request(dsl: dict) -> str:
    return (
        "将以下已人工确认的业务查询 DSL 转成 SQL。严格保留数据范围、计算口径、"
        "分组、排序与条数限制。目录上下文只用于映射字段和实现这些口径。\n"
        + json.dumps(dsl, ensure_ascii=False)
    )
