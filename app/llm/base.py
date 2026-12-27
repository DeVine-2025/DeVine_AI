from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Protocol


@dataclass(frozen=True)
class LlmRequest:
    """has_content가 False를 돌려주는 응답은 내용이 없는 것으로 보고 실패로 처리한다."""

    name: str
    system: str
    prompt: str
    schema: Dict[str, Any]
    attempt_timeout: float
    total_timeout: float
    has_content: Optional[Callable[[Dict[str, Any]], bool]] = None


@dataclass(frozen=True)
class LlmUsage:
    """output_tokens는 thinking/reasoning 토큰을 포함한다."""

    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class LlmCompletion:
    """model은 요청한 이름이 아니라 실제로 응답한 모델이다."""

    text: str
    usage: LlmUsage
    model: str


@dataclass(frozen=True)
class LlmResult:
    data: Dict[str, Any]
    usage: LlmUsage
    model: str


class LlmClient(Protocol):
    """provider 하나의 요청/응답 변환만 담당한다. 실패는 LlmError로 올린다."""

    model: str

    async def complete(self, request: LlmRequest) -> LlmCompletion: ...


class JsonGenerator(Protocol):
    async def generate_json(self, request: LlmRequest) -> LlmResult: ...
