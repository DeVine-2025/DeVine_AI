import httpx
from google import genai
from google.genai import errors, types

from app.llm.base import LlmCompletion, LlmRequest, LlmUsage
from app.llm.errors import LlmRefusalError, LlmTransientError, LlmTruncatedError, from_status


class GeminiClient:
    def __init__(self, model: str, api_key: str):
        self.model = model
        self._client = genai.Client(api_key=api_key)

    async def complete(self, request: LlmRequest) -> LlmCompletion:
        try:
            response = await self._client.aio.models.generate_content(
                model=self.model,
                contents=request.prompt,
                config=types.GenerateContentConfig(
                    system_instruction=request.system,
                    response_mime_type="application/json",
                    response_schema=request.schema,
                ),
            )
        except errors.APIError as e:
            raise from_status("Gemini", e.code, e.message) from e
        except httpx.TransportError as e:
            raise LlmTransientError(f"Gemini 연결 오류: {e}") from e

        reason = response.candidates[0].finish_reason if response.candidates else None
        if reason == types.FinishReason.MAX_TOKENS:
            raise LlmTruncatedError("Gemini 응답이 출력 한도에서 잘렸습니다")
        if reason != types.FinishReason.STOP or not response.text:
            raise LlmRefusalError(f"Gemini가 응답을 완성하지 않았습니다 (사유: {reason})")

        usage = response.usage_metadata
        return LlmCompletion(
            text=response.text,
            model=response.model_version or self.model,
            usage=LlmUsage(
                input_tokens=(usage and usage.prompt_token_count) or 0,
                output_tokens=((usage and usage.candidates_token_count) or 0)
                + ((usage and usage.thoughts_token_count) or 0),
            ),
        )
