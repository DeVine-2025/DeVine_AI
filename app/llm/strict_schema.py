from typing import Any, Dict


def to_strict_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Claude와 OpenAI strict 모드 규칙에 맞춘 사본: 모든 object를 닫고 모든 속성을 필수로 둔다."""
    strict = dict(schema)
    if "properties" in schema:
        strict["properties"] = {
            name: to_strict_schema(child) for name, child in schema["properties"].items()
        }
        strict["required"] = list(schema["properties"])
        strict["additionalProperties"] = False
    if "items" in schema:
        strict["items"] = to_strict_schema(schema["items"])
    return strict
