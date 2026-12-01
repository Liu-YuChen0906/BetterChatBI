"""One validated structured-output boundary for model extraction tasks."""
from typing import TypeVar
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from langchain_core.messages import HumanMessage, SystemMessage

T = TypeVar('T', bound=BaseModel)

class Extraction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    rewrite_question: StrictStr = ''
    keywords: list[StrictStr] = Field(default_factory=list)
    dimensions: list[StrictStr] = Field(default_factory=list)
    metrics: list[StrictStr] = Field(default_factory=list)
    value_terms: list[StrictStr] = Field(default_factory=list)

class Clarification(Extraction):
    needs_clarification: StrictBool
    clarification_question: StrictStr = ''

class TableSelection(BaseModel):
    table: StrictStr
    columns: list[StrictStr]

class Selection(BaseModel):
    tables: list[TableSelection]

class Score(BaseModel):
    score: float = Field(ge=0, le=1, strict=True)
    reasons: list[StrictStr]


def invoke_structured(model, schema: type[T], messages, *, max_tokens=16000) -> T:
    """DeepSeek thinking rejects forced tool_choice; use its supported JSON mode."""
    import json
    from langchain_deepseek import ChatDeepSeek
    method = 'json_mode' if isinstance(model, ChatDeepSeek) else 'function_calling'
    instructions = SystemMessage(content='返回 JSON，严格符合以下 JSON Schema：' +
                                 json.dumps(schema.model_json_schema(), ensure_ascii=False))
    from betterchatbi.runtime.context import bounded_messages
    system = instructions.content + '\n' + '\n'.join(
        str(m.content) for m in messages if isinstance(m, SystemMessage))
    request = bounded_messages(system,
        [m for m in messages if not isinstance(m, SystemMessage)], max_tokens=max_tokens)
    output = model.with_structured_output(schema, method=method).invoke(request)
    return output if isinstance(output, schema) else schema.model_validate(output)


def structured_call(model, schema: type[T], system: str, user: str) -> T:
    return invoke_structured(model, schema,
        [SystemMessage(content=system), HumanMessage(content=user)])
