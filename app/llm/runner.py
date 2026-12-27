import asyncio
import logging
import time
from dataclasses import replace
from typing import Callable, Optional, Sequence

from app.llm.base import LlmClient, LlmRequest, LlmResult
from app.llm.errors import LlmError, LlmOutputError, LlmTimeoutError
from app.llm.json_parser import parse_json_object
from app.llm.schema_check import find_schema_error
from app.utils.secret_filter import mask_secrets

logger = logging.getLogger(__name__)


class LlmRunner:
    """재시도, 전체 시간 제한, 모델 전환을 담당한다.

    남은 시간은 남은 모델 수로 나눠 배정하고, 다음 모델이 있으면 switch_after초까지만 기다린다.
    """

    def __init__(
        self,
        clients: Sequence[LlmClient],
        max_attempts: int = 3,
        base_delay: float = 2.0,
        max_delay: float = 10.0,
        notify: Optional[Callable[[str], None]] = None,
        switch_after: Optional[float] = None,
    ):
        if not clients:
            raise ValueError("LLM 클라이언트가 하나 이상 필요합니다")
        self._clients = list(clients)
        self._max_attempts = max_attempts
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._notify = notify or (lambda message: None)
        self._switch_after = switch_after

    async def generate_json(self, request: LlmRequest) -> LlmResult:
        request = replace(request, prompt=mask_secrets(request.prompt))
        deadline = time.monotonic() + request.total_timeout
        error: Optional[LlmError] = None

        for index, client in enumerate(self._clients):
            client_deadline = self._client_deadline(deadline, len(self._clients) - index)
            try:
                return await self._run_client(client, request, client_deadline)
            except LlmError as e:
                error = e
                remaining = self._clients[index + 1:]
                if not remaining or time.monotonic() >= deadline:
                    break
                self._report(f"[{request.name}] {client.model} 실패, {remaining[0].model}로 전환: {e}")

        self._report(f"[{request.name}] LLM 호출 최종 실패: {error}")
        raise error

    def _client_deadline(self, deadline: float, models_left: int) -> float:
        now = time.monotonic()
        share = (deadline - now) / models_left
        if models_left > 1 and self._switch_after is not None:
            share = min(share, self._switch_after)
        return now + share

    async def _run_client(self, client: LlmClient, request: LlmRequest, deadline: float) -> LlmResult:
        for attempt in range(1, self._max_attempts + 1):
            try:
                return await self._attempt(client, request, deadline)
            except LlmError as e:
                delay = min(self._base_delay * 2 ** (attempt - 1), self._max_delay)
                out_of_time = time.monotonic() + delay >= deadline
                if not e.retryable or attempt == self._max_attempts or out_of_time:
                    raise
                logger.warning(f"[{request.name}] {client.model} {attempt}회 실패, {delay}초 후 재시도: {e}")
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def _attempt(self, client: LlmClient, request: LlmRequest, deadline: float) -> LlmResult:
        timeout = min(request.attempt_timeout, max(deadline - time.monotonic(), 0))
        try:
            completion = await asyncio.wait_for(client.complete(request), timeout)
        except asyncio.TimeoutError as e:
            raise LlmTimeoutError(f"{client.model} 호출 시간 초과 ({timeout:.0f}초)") from e

        data = parse_json_object(completion.text)
        schema_error = find_schema_error(data, request.schema)
        if schema_error:
            raise LlmOutputError(f"{client.model} 응답 형식이 잘못됐습니다: {schema_error}")
        if request.has_content and not request.has_content(data):
            raise LlmOutputError(f"{client.model} 응답의 핵심 내용이 비어 있습니다")
        if completion.model != client.model:
            logger.warning(f"[{request.name}] 요청 모델 {client.model}, 실제 응답 모델 {completion.model}")
        return LlmResult(data=data, usage=completion.usage, model=completion.model)

    def _report(self, message: str) -> None:
        logger.warning(message)
        self._notify(message)
