"""Hermes-owned transform for Tingle's private discovery input."""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from .hermes_tingle_discovery import stage_local_candidates
    from .hermes_tingle_discovery_assess import evaluate
except ImportError:  # pragma: no cover - top-level pytest import
    from hermes_tingle_discovery import stage_local_candidates
    from hermes_tingle_discovery_assess import evaluate

def _is_review_trigger(user_message: str) -> bool:
    # Stock Cron wraps pre-run stdout before appending the saved job prompt.
    # Inspect top-level fences only: a wrapper quoted inside an error/upstream
    # block is data, not a successful pre-run result.
    header = [
        "## Script Output",
        "The following data was collected by a pre-run script. "
        "Use it as context for your analysis.",
        "",
    ]
    lines = user_message.splitlines()
    blocks = []
    fence = ""
    body_start = None
    for index, line in enumerate(lines):
        if fence:
            if re.fullmatch(re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*", line):
                if body_start is not None:
                    blocks.append("\n".join(lines[body_start:index]))
                fence = ""
                body_start = None
            continue
        opening = re.fullmatch(r"(`{3,}|~{3,})(.*)", line)
        if opening:
            fence = opening.group(1)
            if line == "```" and index >= 3 and lines[index - 3:index] == header:
                body_start = index + 1
    if blocks:
        if len(blocks) != 1:
            return False
        user_message = blocks[0]
    try:
        payload = json.loads(user_message)
    except (json.JSONDecodeError, TypeError):
        return False
    return (
        isinstance(payload, dict)
        and set(payload) == {"wakeAgent", "tingle_source_review"}
        and payload.get("wakeAgent") is True
        and payload.get("tingle_source_review") is True
    )


def prepare_private_discovery_review(
    snapshot: dict[str, Any], *, profile_timezone: str | None, llm: Any,
) -> str:
    """Evaluate/stage private discoveries, returning only the sanitized ordinary review input."""
    if not isinstance(snapshot, dict):
        raise ValueError("source review snapshot must be an object")

    try:
        evaluate(snapshot, llm=llm)
        stage_local_candidates(snapshot, llm=llm)
    except Exception:
        snapshot.setdefault("diagnostics", []).append(
            "Chat discovery staging failed; no candidate details were sent to the shared review.")

    scripts_dir = str(Path(__file__).parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from source_snapshot import build_agent_input

    result = json.loads(build_agent_input(snapshot, profile_timezone=profile_timezone))
    if not isinstance(result, dict):
        raise ValueError("private discovery preparation produced invalid shared input")
    return json.dumps(result, ensure_ascii=False, sort_keys=True)


def handle_private_source_review(ctx: Any, *, platform: Any = "", user_message: Any = "", **kwargs: Any):
    """Run the scheduled source review inside Tingle before the shared model call."""
    del kwargs
    if str(platform or "").casefold() != "cron":
        return None
    if not isinstance(user_message, str) or not _is_review_trigger(user_message):
        return None

    try:
        try:
            from . import hermes_tingle_sources as sources
            from .hermes_tingle_config import local_timezone
        except ImportError:  # pragma: no cover - top-level pytest import
            import hermes_tingle_sources as sources
            from hermes_tingle_config import local_timezone

        snapshot = sources.collect_snapshot(
            now=datetime.now(timezone.utc), discovery_enabled=True,
        )
        try:
            profile_timezone = local_timezone().key
        except ValueError:
            profile_timezone = None
        context = prepare_private_discovery_review(
            snapshot, profile_timezone=profile_timezone, llm=getattr(ctx, "llm", None),
        )
    except Exception:
        # Do not expose raw collection/provider exceptions in the shared review.
        context = json.dumps(
            {"source_snapshot": {"errors": ["Tingle source review failed; details withheld."]}},
            ensure_ascii=False,
            sort_keys=True,
        )
    return {"context": context}


def transform_private_discovery(input_type: str, payload: dict[str, Any], *, llm: Any) -> dict[str, Any]:
    """Evaluate and stage private excerpts, then return only the bounded shared review."""
    if input_type != "hermes-tingle.private-discovery.v1":
        raise ValueError("unsupported private input type")
    if not isinstance(payload, dict) or set(payload) != {"snapshot", "profile_timezone"}:
        raise ValueError("malformed private discovery input")
    snapshot = payload.get("snapshot")
    timezone = payload.get("profile_timezone")
    if not isinstance(snapshot, dict) or (timezone is not None and not isinstance(timezone, str)):
        raise ValueError("malformed private discovery input")
    return json.loads(prepare_private_discovery_review(
        snapshot, profile_timezone=timezone, llm=llm,
    ))



