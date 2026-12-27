import anthropic

from app.llm.base import LlmCompletion, LlmRequest, LlmUsage
from app.llm.errors import (
    LlmOutputError,
    LlmRefusalError,
    LlmTransientError,
    LlmTruncatedError,
    from_status,
)
from app.llm.strict_schema import to_strict_schema

MAX_OUTPUT_TOKENS = 32_000


class ClaudeClient:
    def __init__(self, model: str, api_key: str):
        self.model = model
        self._client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=0)

    async def complete(self, request: LlmRequest) -> LlmCompletion:
        try:
            async with self._client.messages.stream(
                model=self.model,
                max_tokens=MAX_OUTPUT_TOKENS,
                system=request.system,
                messages=[{"role": "user", "content": request.prompt}],
                output_config={
                    "format": {"type": "json_schema", "schema": to_strict_schema(request.schema)}
                },
            ) as stream:
                message = await stream.get_final_message()
        except anthropic.APIStatusError as e:
            # 스트림 도중 오류는 최초 응답의 200 상태로 올라온다
            if e.status_code < 400:
                raise LlmTransientError(f"Claude 스트림 오류: {e.message}") from e
            raise from_status("Claude", e.status_code, e.message) from e
        except anthropic.APIError as e:
            raise LlmTransientError(f"Claude 연결 오류: {e}") from e

        if message.stop_reason in ("max_tokens", "model_context_window_exceeded"):
            raise LlmTruncatedError(f"Claude 응답이 잘렸습니다 ({message.stop_reason})")
        if message.stop_reason == "refusal":
            raise LlmRefusalError("Claude가 응답을 거부했습니다")
        text = next((b.text for b in reversed(message.content) if b.type == "text"), "")
        if message.stop_reason != "end_turn" or not text:
            raise LlmOutputError(f"Claude 응답을 사용할 수 없습니다 ({message.stop_reason})")

        return LlmCompletion(
            text=text,
            model=message.model,
            usage=LlmUsage(message.usage.input_tokens, message.usage.output_tokens),
        )
