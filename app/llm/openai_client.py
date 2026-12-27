import openai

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


class OpenAiClient:
    def __init__(self, model: str, api_key: str):
        self.model = model
        self._client = openai.AsyncOpenAI(api_key=api_key, max_retries=0)

    async def complete(self, request: LlmRequest) -> LlmCompletion:
        try:
            response = await self._client.responses.create(
                model=self.model,
                instructions=request.system,
                input=request.prompt,
                max_output_tokens=MAX_OUTPUT_TOKENS,
                store=False,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": request.name,
                        "strict": True,
                        "schema": to_strict_schema(request.schema),
                    }
                },
            )
        except openai.APIStatusError as e:
            raise from_status("OpenAI", e.status_code, e.message) from e
        except openai.APIError as e:
            raise LlmTransientError(f"OpenAI 연결 오류: {e}") from e

        if response.status == "incomplete":
            reason = response.incomplete_details and response.incomplete_details.reason
            if reason == "content_filter":
                raise LlmRefusalError("OpenAI 콘텐츠 필터가 응답을 중단했습니다")
            raise LlmTruncatedError(f"OpenAI 응답이 잘렸습니다 ({reason})")
        if any(
            part.type == "refusal"
            for item in response.output if item.type == "message"
            for part in item.content
        ):
            raise LlmRefusalError("OpenAI가 응답을 거부했습니다")
        if response.status != "completed" or not response.output_text:
            raise LlmOutputError(f"OpenAI 응답을 사용할 수 없습니다 ({response.status})")

        usage = response.usage
        return LlmCompletion(
            text=response.output_text,
            model=response.model,
            usage=LlmUsage(usage.input_tokens, usage.output_tokens) if usage else LlmUsage(),
        )
