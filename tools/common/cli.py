from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from common.runtime import display_path, display_string, normalize_text_paths, resolve_root
from common.toon import dump as dump_toon


def add_common_output_args(
    parser: argparse.ArgumentParser,
    *,
    include_summary: bool = True,
    include_max_results: bool = True,
    include_context_lines: bool = False,
    include_max_depth: bool = False,
    include_format_overrides: bool = True,
    suppress_defaults: bool = False,
) -> None:
    def _d(value: Any) -> Any:
        return argparse.SUPPRESS if suppress_defaults else value

    parser.add_argument(
        "--root",
        default=_d(None),
        help="Pasta raiz analisada. Padrão: N8N_AGENT_ROOT ou diretório atual.",
    )
    if include_format_overrides:
        parser.add_argument("--format", choices=("toon", "json", "text"), default=_d("toon"))
    elif not suppress_defaults:
        parser.set_defaults(format="text")
    parser.add_argument("--output", default=_d(None), help="Arquivo de saída opcional.")
    if include_summary:
        parser.add_argument("--summary-only", action="store_true", default=_d(False))
    if include_max_results:
        parser.add_argument("--max-results", type=int, default=_d(10))
    if include_max_depth:
        parser.add_argument("--max-depth", type=int, default=_d(None))
    if include_context_lines:
        parser.add_argument("--context-lines", type=int, default=_d(0))
    parser.add_argument(
        "--include",
        action="append",
        default=_d([]),
        help="Glob relativo. Aceita repetição e listas separadas por vírgula.",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=_d([]),
        help="Glob relativo extra para exclusão. Aceita repetição e vírgulas.",
    )
    parser.add_argument("--excludes-file", default=_d(None), help="Arquivo TOML ou KEY=VALUE com exclusões extras.")
    parser.add_argument("--no-default-excludes", action="store_true", default=_d(False))
    parser.add_argument(
        "--include-all",
        action="store_true",
        default=_d(False),
        help="Ignora todas as exclusões. Use só quando fizer sentido varrer tudo.",
    )
    parser.add_argument("--quiet", action="store_true", default=_d(False))
    parser.add_argument("--verbose", action="store_true", default=_d(False))


def common_output_subparser(**kwargs: Any) -> argparse.ArgumentParser:
    """Create a parent parser with SUPPRESS defaults so common flags work after subcommands too."""
    sub = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    add_common_output_args(sub, suppress_defaults=True, **kwargs)
    return sub


def json_ready(value: Any) -> Any:
    if is_dataclass(value):
        return json_ready(asdict(value))
    if isinstance(value, Path):
        return display_path(value)
    if isinstance(value, str):
        return display_string(value)
    if isinstance(value, dict):
        return {str(key): json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_ready(item) for item in value]
    return value


SUMMARY_DROP_KEYS = {
    "workflows",
    "hits",
    "results",
    "nodes",
    "routing",
    "ai_connections",
    "sticky_notes",
    "parameters",
    "credentials",
    "connections",
    "diff",
    "raw_json",
}


def summary_ready(value: Any) -> Any:
    value = json_ready(value)
    if not isinstance(value, dict):
        return value
    summarized: dict[str, Any] = {}
    for key, item in value.items():
        if key in SUMMARY_DROP_KEYS:
            continue
        if isinstance(item, list):
            summarized[f"{key}_count"] = len(item)
            continue
        summarized[key] = item
    return summarized


def emit_result(
    args: argparse.Namespace,
    payload: Any,
    render_text: Callable[[Any], str],
) -> None:
    prepared = summary_ready(payload) if getattr(args, "summary_only", False) else json_ready(payload)
    if args.format == "json":
        content = json.dumps(prepared, ensure_ascii=False, indent=2)
    elif args.format == "toon":
        content = dump_toon(prepared)
    else:
        content = normalize_text_paths(render_text(payload))

    output_path = Path(args.output).resolve() if args.output else None
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(content, encoding="utf-8")
        return
    print(content)


def non_empty(values: Iterable[str] | None) -> list[str]:
    return [str(value).strip() for value in values or [] if str(value).strip()]


def log(args: argparse.Namespace, message: str, *, level: str = "info") -> None:
    if getattr(args, "quiet", False):
        return
    if level == "debug" and not getattr(args, "verbose", False):
        return
    print(message, file=sys.stderr)
