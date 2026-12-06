"""Explicit publication and unpublication with observable state."""
from __future__ import annotations
import argparse
from common.cli import add_common_output_args, emit_result
from common.remote_scope import add_remote_args
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error
from n8n_cloud.workflow_write import publication
from n8n_local._shared import project_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Publica uma versão deliberadamente; não executa nem comprova prontidão do webhook.")
    add_common_output_args(parser, include_max_results=False)
    add_cloud_args(parser)
    add_remote_args(parser)
    parser.add_argument("workflow_id")
    parser.add_argument("--version-id")
    parser.add_argument("--unpublish", action="store_true")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    if args.unpublish and args.version_id:
        raise ValueError("--version-id is only valid for publication.")
    result = publication(build_client(args), args.workflow_id, publish=not args.unpublish,
                         version_id=args.version_id, root=project_root(args), profile=args.profile, source_args=args)
    result.pop("observed", None)
    return result


def main() -> None:
    args = build_parser().parse_args()
    try:
        result = collect_payload(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, result, lambda payload: "\n".join(f"{key}: {value}" for key, value in payload.items()))
    if not result.get("publication_confirmed") or result.get("error"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
