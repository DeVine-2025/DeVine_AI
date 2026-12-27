from app.errors.exceptions import AppException


class LlmError(AppException):
    retryable = False

    def __init__(self, message: str = "LLM 호출 실패"):
        super().__init__(500, "LLM_API_FAILED", message)


class LlmConfigError(LlmError):
    pass


class LlmRequestError(LlmError):
    pass


class LlmTimeoutError(LlmError):
    pass


class LlmRefusalError(LlmError):
    pass


class LlmTruncatedError(LlmError):
    pass


class LlmTransientError(LlmError):
    retryable = True


class LlmOutputError(LlmError):
    retryable = True


_TRANSIENT_STATUS = {408, 409, 429}


def from_status(provider: str, status: int, detail: object) -> LlmError:
    message = f"{provider} API 오류 ({status}): {detail}"
    if status in _TRANSIENT_STATUS or status >= 500:
        return LlmTransientError(message)
    return LlmRequestError(message)
