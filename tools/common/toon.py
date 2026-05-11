from __future__ import annotations

from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from common.runtime import normalize_text_paths


def _json_ready(value: Any) -> Any:
    if is_dataclass(value):
        return _json_ready(asdict(value))
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_ready(item) for item in value]
    return value


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _is_inline(value: Any) -> bool:
    if _is_scalar(value):
        return "\n" not in str(value)
    if isinstance(value, (list, tuple)):
        return all(_is_inline(item) for item in value)
    return False


def _format_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if not text:
        return '""'
    if "\n" in text:
        return "|"
    if text.strip() != text:
        return repr(text)
    return text


def _format_inline(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        return "[" + ", ".join(_format_inline(item) for item in value) + "]"
    return _format_scalar(value)


def _drop_empty(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned = {key: _drop_empty(item) for key, item in value.items()}
        return {
            key: item
            for key, item in cleaned.items()
            if item not in (None, "", [], {})
        }
    if isinstance(value, list):
        return [item for item in (_drop_empty(item) for item in value) if item not in (None, "", [], {})]
    return value


def _emit(value: Any, *, level: int, indent: int, lines: list[str], key: str | None = None) -> None:
    prefix = " " * (level * indent)
    if _is_scalar(value):
        scalar = _format_scalar(value)
        if scalar == "|":
            if key is not None:
                lines.append(f"{prefix}{key}: |")
            else:
                lines.append(f"{prefix}|")
            for raw_line in str(value).splitlines() or [""]:
                lines.append(f"{prefix}{' ' * indent}{raw_line}")
            return
        if key is not None:
            lines.append(f"{prefix}{key}: {scalar}")
        else:
            lines.append(f"{prefix}{scalar}")
        return

    if isinstance(value, dict):
        if key is not None:
            lines.append(f"{prefix}{key}:")
            level += 1
            prefix = " " * (level * indent)
        if not value:
            if key is None:
                lines.append(f"{prefix}{{}}")
            return
        for child_key, child_value in value.items():
            _emit(child_value, level=level, indent=indent, lines=lines, key=str(child_key))
        return

    if isinstance(value, list):
        if key is not None:
            lines.append(f"{prefix}{key}:")
            level += 1
            prefix = " " * (level * indent)
        if not value:
            return
        for item in value:
            if _is_scalar(item):
                lines.append(f"{prefix}- {_format_scalar(item)}")
            elif isinstance(item, dict):
                if all(_is_inline(child_value) for child_value in item.values()):
                    pairs = "; ".join(
                        f"{child_key}: {_format_inline(child_value)}"
                        for child_key, child_value in item.items()
                    )
                    lines.append(f"{prefix}- {pairs}")
                    continue
                lines.append(f"{prefix}-")
                for child_key, child_value in item.items():
                    _emit(child_value, level=level + 1, indent=indent, lines=lines, key=str(child_key))
            else:
                lines.append(f"{prefix}-")
                _emit(item, level=level + 1, indent=indent, lines=lines)
        return

    _emit(str(value), level=level, indent=indent, lines=lines, key=key)


def dump(payload: Any, indent: int = 2) -> str:
    lines: list[str] = []
    _emit(_json_ready(payload), level=0, indent=indent, lines=lines)
    return normalize_text_paths("\n".join(lines))


def dump_summary(payload: Any, indent: int = 2) -> str:
    return dump(_drop_empty(_json_ready(payload)), indent=indent)
