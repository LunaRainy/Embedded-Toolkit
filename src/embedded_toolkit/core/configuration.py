"""Strict bounded JSON for editable offline application configurations."""

import json
import math
from typing import Any

MAX_CONFIG_BYTES = 4 * 1024 * 1024
MAX_CONFIG_DEPTH = 128


def _check_limits(text: str, max_bytes: int, max_depth: int) -> None:
    size = len(text.encode("utf-8"))
    if size > max_bytes:
        raise ValueError(f"Configuration size {size} bytes exceeds limit {max_bytes}")
    depth = 0
    in_string = False
    escaped = False
    for offset, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > max_depth:
                raise ValueError(
                    f"Configuration nesting exceeds {max_depth} at character offset {offset}"
                )
        elif char in "]}":
            depth -= 1


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate configuration key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON number is forbidden: {value}")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"JSON number exceeds finite floating-point range: {text}")
    return value


def _validate_unicode(value: Any) -> None:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ValueError("Configuration contains an unpaired Unicode surrogate") from exc
        elif isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)


def load_config_json(
    text: str, *, max_bytes: int = MAX_CONFIG_BYTES, max_depth: int = MAX_CONFIG_DEPTH
) -> Any:
    _check_limits(text, max_bytes, max_depth)
    try:
        value = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
        _validate_unicode(value)
        return value
    except RecursionError as exc:
        raise ValueError("Configuration nesting exceeds the parser resource limit") from exc


def dump_config_json(value: Any) -> str:
    try:
        # Bound output while encoding: deeply indented compact input must not
        # allocate its entire expanded representation before the size check.
        encoder = json.JSONEncoder(ensure_ascii=False, indent=2, allow_nan=False)
        chunks = []
        size = 0
        for chunk in encoder.iterencode(value):
            size += len(chunk.encode("utf-8"))
            if size > MAX_CONFIG_BYTES:
                raise ValueError(
                    f"Configuration size exceeds limit {MAX_CONFIG_BYTES} during serialization"
                )
            chunks.append(chunk)
        text = "".join(chunks)
    except RecursionError as exc:
        raise ValueError("Configuration nesting exceeds the serializer resource limit") from exc
    except UnicodeEncodeError as exc:
        raise ValueError("Configuration contains an unpaired Unicode surrogate") from exc
    _check_limits(text, MAX_CONFIG_BYTES, MAX_CONFIG_DEPTH)
    return text
