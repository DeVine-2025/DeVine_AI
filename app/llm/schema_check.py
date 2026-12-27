from typing import Any, Dict, Optional

_PYTHON_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "number": (int, float),
    "boolean": bool,
}


def has_text(value: Any) -> bool:
    """안쪽까지 살펴 글자가 하나라도 있는지"""
    if isinstance(value, dict):
        return any(map(has_text, value.values()))
    if isinstance(value, list):
        return any(map(has_text, value))
    return isinstance(value, str) and bool(value.strip())


def find_schema_error(value: Any, schema: Dict[str, Any], path: str = "") -> Optional[str]:
    """스키마와 처음으로 어긋난 위치와 이유. 맞으면 None. 자료형, 필수 항목, 배열 원소만 본다."""
    expected = schema["type"]
    is_bool_as_number = expected == "number" and isinstance(value, bool)
    if not isinstance(value, _PYTHON_TYPES[expected]) or is_bool_as_number:
        return f"{path or '응답'} 자료형이 {expected}가 아닙니다"

    if expected == "object":
        prefix = f"{path}." if path else ""
        for key in schema.get("required", []):
            if key not in value:
                return f"{prefix}{key} 항목이 없습니다"
        children = [(value[key], child, prefix + key) for key, child in schema["properties"].items() if key in value]
    elif expected == "array":
        children = [(item, schema["items"], f"{path}[{index}]") for index, item in enumerate(value)]
    else:
        return None
    return next(filter(None, (find_schema_error(*child) for child in children)), None)
