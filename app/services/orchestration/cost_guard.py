import logging

logger = logging.getLogger(__name__)

# 모델별 USD / 1M 토큰 (입력, 출력)
MODEL_PRICES = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.8-flash": (1.50, 7.50),
    "claude-opus-5-6": (4.00, 20.00),
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "gpt-6.2-sol": (2.00, 10.00),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6-luna": (0.10, 0.50),
}
TOKENS_PER_CHAR = 0.35
ASSUMED_OUTPUT_TOKENS = 8_192


class CostGuard:
    """호출 전 최악 비용을 추정해 상한을 넘으면 경고한다. 호출을 막지는 않는다."""

    def __init__(self, model: str, max_budget_usd: float):
        self._model = model
        self._max_budget_usd = max_budget_usd

    def check(self, prompt_chars: int) -> float | None:
        tokens = int(prompt_chars * TOKENS_PER_CHAR)
        prices = MODEL_PRICES.get(self._model)
        if prices is None:
            logger.info(f"[CostGuard] {self._model} 예상 입력 {tokens:,} 토큰 (단가 미등록)")
            return None

        cost = (tokens * prices[0] + ASSUMED_OUTPUT_TOKENS * prices[1]) / 1_000_000
        log = logger.warning if cost > self._max_budget_usd else logger.info
        log(f"[CostGuard] {self._model} 예상 입력 {tokens:,} 토큰, 최악 비용 ${cost:.4f} (상한 ${self._max_budget_usd})")
        return cost
