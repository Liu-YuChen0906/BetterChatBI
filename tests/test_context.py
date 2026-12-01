"""Long conversations retain bounded context and valid model/tool protocols."""
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.runnables import RunnableLambda
from betterchatbi.runtime.context import bounded_messages, complete_messages, prepare_context, ContextPolicy


def test_tool_pairs_and_budget():
    call = AIMessage(content='', tool_calls=[{'name': 'search', 'args': {}, 'id': 'c'}])
    reply = ToolMessage(content='result', tool_call_id='c')
    assert complete_messages([reply, HumanMessage(content='new')])[0].type == 'human'
    assert complete_messages([HumanMessage(content='new'), call])[-1].type == 'human'
    messages = [HumanMessage(content='old' * 1000), AIMessage(content='answer'),
                HumanMessage(content='current'), call, reply]
    result = bounded_messages('rules', messages, max_tokens=800)
    assert result[0].type == 'system'
    assert 'current' in result[1].content
    assert result[-2:] == [call, reply]
    assert count_tokens_approximately(result) <= 800
    with pytest.raises(ValueError, match='超出'):
        bounded_messages('rules', [HumanMessage(content='x' * 10000)], max_tokens=500)


def test_summary_is_incremental_and_checkpointable():
    class Model:
        calls = 0
        def with_structured_output(self, schema, **kwargs):
            def run(messages):
                self.calls += 1
                assert '排除退款' in messages[-1].content
                return schema(summary='用户要求排除退款；历史数值须重新查询。')
            return RunnableLambda(run)
    model = Model()
    state = {'messages': [HumanMessage(content='排除退款' + 'x' * 3000), AIMessage(content='确认'),
                          HumanMessage(content='新问题')]}
    policy = ContextPolicy(max_tokens=3000, history_tokens=200)
    result, updates = prepare_context(model, state, 'rules', policy)
    assert updates['summary_count'] == 2
    assert '排除退款' in result[0].content
    result, second = prepare_context(model, {**state, **updates}, 'rules', policy)
    assert second == {} and model.calls == 1
    assert '新问题' == result[-1].content


def test_summary_failure_keeps_checkpoint_and_reports_warning():
    class Failing:
        def with_structured_output(self, *args, **kwargs):
            raise RuntimeError('offline')
    state = {'messages': [HumanMessage(content='old' * 1000), AIMessage(content='ok'),
                          HumanMessage(content='current')]}
    result, updates = prepare_context(Failing(), state, 'rules', ContextPolicy(max_tokens=1000, history_tokens=100))
    assert 'summary_count' not in updates
    assert updates['context_warning']
    assert result[-1].content == 'current'


def test_summary_survives_graph_checkpoint_reopen(tmp_path):
    import sqlite3
    from langgraph.graph import StateGraph, START, END, MessagesState
    from langgraph.checkpoint.sqlite import SqliteSaver
    class State(MessagesState):
        conversation_summary: str
        summary_count: int
    class Model:
        def with_structured_output(self, schema, **kwargs):
            return RunnableLambda(lambda messages: schema(summary='保留：排除退款'))
    def compact(state):
        _, updates = prepare_context(Model(), state, 'rules', ContextPolicy(max_tokens=3000, history_tokens=100))
        return updates
    builder = StateGraph(State)
    builder.add_node('compact', compact); builder.add_edge(START, 'compact'); builder.add_edge('compact', END)
    path = tmp_path / 'state.sqlite'
    config = {'configurable': {'thread_id': 'session'}}
    with sqlite3.connect(path, check_same_thread=False) as db:
        graph = builder.compile(checkpointer=SqliteSaver(db))
        graph.invoke({'messages': [HumanMessage(content='排除退款' + 'x' * 2000), AIMessage(content='ok'), HumanMessage(content='next')]}, config)
    with sqlite3.connect(path, check_same_thread=False) as db:
        reopened = builder.compile(checkpointer=SqliteSaver(db)).get_state(config)
        assert reopened.values['summary_count'] == 2
        assert '排除退款' in reopened.values['conversation_summary']
