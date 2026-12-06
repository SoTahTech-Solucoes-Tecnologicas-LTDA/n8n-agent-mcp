"""Safe execution observations; operational payloads require explicit opt-in."""
from __future__ import annotations

from typing import Any

TERMINAL = frozenset({"success", "error", "canceled", "cancelled", "crashed"})


def execution_metadata(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("Execution response must be an object.")
    result = {key: data[key] for key in ("id", "workflowId", "status", "mode", "startedAt", "stoppedAt", "waitTill", "retryOf", "retrySuccessId")
              if key in data and (data[key] is None or isinstance(data[key], (str, int)) and not isinstance(data[key], bool))}
    if isinstance(data.get("finished"), bool):
        result["finished"] = data["finished"]
    status = result.get("status")
    terminal = status in TERMINAL or data.get("finished") is True
    # A future status with a stop timestamp is observable without rejecting its enum.
    if result.get("stoppedAt") and status not in {"new", "running", "waiting"}:
        terminal = True
    result["terminal"] = terminal
    result["outcome"] = ("success" if status == "success" else "failed" if status in {"error", "crashed"} else "cancelled" if status in {"canceled", "cancelled"} else "unknown")
    result["error_present"] = status in {"error", "crashed"} or bool(isinstance(data.get("data"), dict) and isinstance(data["data"].get("resultData"), dict) and data["data"]["resultData"].get("error"))
    result["operational_data_omitted"] = True
    return result
