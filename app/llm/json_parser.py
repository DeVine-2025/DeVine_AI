import json
import re
from typing import Any, Dict

from json_repair import repair_json

from app.llm.errors import LlmOutputError


def parse_json_object(text: str) -> Dict[str, Any]:
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    match = re.search(r"\{[\s\S]*\}", text)
    for candidate in (text, match.group() if match else ""):
        try:
            repaired = repair_json(candidate, return_objects=True)
        except Exception:
            continue
        if isinstance(repaired, dict) and repaired:
            return repaired

    raise LlmOutputError("LLM 응답을 JSON 객체로 파싱할 수 없습니다")
