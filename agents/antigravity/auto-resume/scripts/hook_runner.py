"""Antigravity Lifecycle Hook Runner for Auto-Resume.

Handles:
  - SessionStart  : Registers conversation metadata & transcript path in SQLite.
  - PreInvocation : Refreshes active session & model metadata (on invocationNum == 0).
  - Stop          : Detects 5h quota exhaustion (from Stop.error + transcript tail),
                    enqueues automatic resume, or marks recovered / respects USER_CANCELED.

Strict invariants:
  - Guaranteed Fail-Open & 0-byte stderr
  - Fast execution (< 30ms typical)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.cron_utils import format_local_time  # noqa: E402
from core.quota_parser import detect_quota_exhaustion, inspect_transcript_tail  # noqa: E402
from core.store import AutoResumeStore  # noqa: E402


def _workspace_first(payload: dict[str, Any]) -> str:
    ws = payload.get("workspacePaths")
    if isinstance(ws, list) and ws:
        return str(ws[0])
    return str(payload.get("cwd") or "")


def handle_session_start(store: AutoResumeStore, payload: dict[str, Any]) -> dict[str, Any]:
    cid = str(payload.get("conversationId") or "").strip()
    if not cid:
        return {}
    store.upsert_session(
        cid,
        workspace_path=_workspace_first(payload),
        transcript_path=str(payload.get("transcriptPath") or ""),
        model_name=str(payload.get("modelName") or ""),
        run_state="RUN_STATE_RUNNING",
    )
    return {}


def handle_pre_invocation(store: AutoResumeStore, payload: dict[str, Any]) -> dict[str, Any]:
    cid = str(payload.get("conversationId") or "").strip()
    if not cid:
        return {}
    inv_num = int(payload.get("invocationNum") or 0)
    if inv_num == 0:
        store.upsert_session(
            cid,
            workspace_path=_workspace_first(payload),
            transcript_path=str(payload.get("transcriptPath") or ""),
            model_name=str(payload.get("modelName") or ""),
            run_state="RUN_STATE_RUNNING",
        )
    return {}


def handle_stop(store: AutoResumeStore, payload: dict[str, Any]) -> dict[str, Any]:
    cid = str(payload.get("conversationId") or "").strip()
    if not cid:
        return {"decision": "allow"}

    term_reason = str(payload.get("terminationReason") or "NO_TOOL_CALL").strip()
    error_text = str(payload.get("error") or "").strip()
    tr_path = str(payload.get("transcriptPath") or "").strip()
    now = time.time()

    store.upsert_session(
        cid,
        workspace_path=_workspace_first(payload),
        transcript_path=tr_path,
        model_name=str(payload.get("modelName") or ""),
        run_state="RUN_STATE_IDLE",
        last_stop_reason=term_reason,
        last_error=error_text,
    )

    # 1) User explicitly cancelled: respect user intent & cancel any pending quota auto-resume
    if term_reason == "USER_CANCELED":
        if store.cancel_quota_resume(cid, reason="user_canceled"):
            store.record_log(
                source_type="quota_resume",
                source_id=cid,
                conversation_id=cid,
                status="skipped",
                detail="检测到用户主动取消，已取消该会话的自动续跑队列",
                now_ts=now,
            )
        return {"decision": "allow"}

    # 2) Normal completion: clear any active quota auto-resume state as recovered
    if term_reason == "NO_TOOL_CALL" and not error_text:
        if store.mark_quota_recovered(cid, reason="turn_completed"):
            store.record_log(
                source_type="quota_resume",
                source_id=cid,
                conversation_id=cid,
                status="recovered",
                detail="会话正常完成，5h 额度自动续跑任务已自动结单",
                now_ts=now,
            )
        return {"decision": "allow"}

    # 3) Inspect Stop.error AND transcript tail for 5h quota exhaustion
    settings = store.get_settings()
    include_503 = bool(settings.get("also_resume_503", False))
    tail = inspect_transcript_tail(tr_path, include_503=include_503, now_ts=now) if tr_path else {}
    tail_err = str(tail.get("last_error_text") or "")
    err_step = tail.get("last_error_step_index")
    if err_step is None:
        err_step = -1

    det = detect_quota_exhaustion(
        error_text,
        extra_text=tail_err,
        include_503=include_503,
        now_ts=now,
    )

    if det.is_quota_error:
        res = store.enqueue_quota_resume(
            cid,
            error_excerpt=det.error_excerpt,
            category=det.category,
            reset_source=det.reset_source,
            parsed_reset_at=det.reset_at_ts,
            error_step_index=int(err_step),
            now_ts=now,
        )
        if res.get("queued"):
            item = res.get("item") or {}
            next_local = format_local_time(item.get("next_retry_at"))
            store.record_log(
                source_type="quota_resume",
                source_id=cid,
                conversation_id=cid,
                status="queued",
                detail=f"Stop Hook 捕获额度耗尽 ({det.reason})，预计 {next_local} 自动原会话续跑",
                now_ts=now,
            )

    return {"decision": "allow"}


def process_hook(payload: dict[str, Any], data_dir: str | Path | None = None) -> dict[str, Any]:
    store = AutoResumeStore(data_dir=data_dir)
    event = str(payload.get("hookEventName") or "")
    if event == "SessionStart":
        return handle_session_start(store, payload)
    if event == "PreInvocation":
        return handle_pre_invocation(store, payload)
    if event == "Stop":
        return handle_stop(store, payload)
    return {}


def main() -> None:
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace").strip()
    if not raw:
        sys.stdout.write("{}\n")
        return
    try:
        payload = json.loads(raw)
        out = process_hook(payload)
    except Exception:
        event = ""
        try:
            event = str(json.loads(raw).get("hookEventName") or "")
        except Exception:
            pass
        out = {"decision": "allow"} if event == "Stop" else {}
    sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
