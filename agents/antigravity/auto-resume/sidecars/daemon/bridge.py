"""JSON action bridge shared by the resident Sidecar worker and MCP App tool."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SIDECAR_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SIDECAR_DIR.parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.cron_utils import parse_target_time, preview_cron_runs  # noqa: E402
from core.dispatcher import SchedulerEngine  # noqa: E402
from core.quota_parser import parse_quota_hint  # noqa: E402
from core.store import AutoResumeStore  # noqa: E402
from server.mcp_server import build_snapshot  # noqa: E402


def handle_bridge(
    action: str,
    args: dict[str, Any],
    data_dir: str | None = None,
    *,
    store: AutoResumeStore | None = None,
    engine: SchedulerEngine | None = None,
) -> dict[str, Any]:
    st = store or AutoResumeStore(data_dir=data_dir)
    eng = engine or SchedulerEngine(st)
    cid = str(args.get("conversation_id") or "").strip()
    if cid == "__empty__":
        cid = ""

    if action == "snapshot":
        force_sync = bool(args.get("force_sync", False))
        try:
            eng.sync_live_conversations(force=force_sync)
        except Exception:
            pass
        return build_snapshot(st, cid, include_history=bool(args.get("include_history", True)))

    if action == "tick_now":
        res = eng.tick(force_sync=True)
        snap = build_snapshot(st, cid, include_history=True)
        snap["action_result"] = res
        return snap

    if action == "update_settings":
        st.update_settings(args)
        return build_snapshot(st, cid, include_history=True)

    if action == "set_session_policy":
        target = str(args.get("target_conversation_id") or cid).strip()
        if not target:
            raise ValueError("请先打开或选择一个会话")
        st.set_session_policy(
            target,
            auto_resume_policy=args.get("auto_resume_policy"),
            custom_resume_prompt=args.get("custom_resume_prompt"),
        )
        return build_snapshot(st, cid, include_history=True)

    if action == "quota_enqueue":
        target = str(args.get("target_conversation_id") or cid).strip()
        if not target:
            raise ValueError("请先选择一个会话")
        parsed_ts = None
        rsrc = "manual"
        if args.get("run_at") or args.get("delay_minutes"):
            parsed_ts = parse_target_time(
                run_at=args.get("run_at") or None,
                delay_minutes=float(args["delay_minutes"]) if args.get("delay_minutes") else None,
            )
            rsrc = "manual_time"
        res = st.enqueue_quota_resume(
            target,
            error_excerpt=str(args.get("reason") or "用户在面板手动登记 5h 额度自动续跑"),
            reset_source=rsrc,
            parsed_reset_at=parsed_ts,
            resume_prompt=args.get("resume_prompt") or None,
            model_override=args.get("model_override") or "",
            force=True,
        )
        snap = build_snapshot(st, cid, include_history=True)
        snap["action_result"] = res
        return snap

    if action == "quota_reschedule":
        target = str(args.get("target_conversation_id") or cid).strip()
        add_buf = bool(args.get("add_buffer", False))
        buf_sec = int(st.get_settings().get("reset_buffer_sec", 180)) if add_buf else 0
        raw_run_at = args.get("run_at") or None
        if raw_run_at and add_buf:
            hint = parse_quota_hint(str(raw_run_at), buffer_sec=buf_sec)
            if not hint["ok"]:
                raise ValueError(f"未能识别时间格式：{raw_run_at}")
            target_ts = float(hint["recommended_resume_ts"])
            st.save_quota_hint(
                reset_at_ts=float(hint["reset_at_ts"]),
                remaining_pct=hint["remaining_pct"],
                source="user_reschedule",
                raw_text=str(raw_run_at),
            )
        else:
            target_ts = parse_target_time(
                run_at=raw_run_at,
                delay_minutes=float(args["delay_minutes"]) if args.get("delay_minutes") else None,
            ) + buf_sec
        st.update_quota_resume(
            target,
            status="pending",
            next_retry_at=target_ts,
            resume_prompt=args.get("resume_prompt") if args.get("resume_prompt") is not None else None,
            reset_source="manual_reset_plus_buffer" if add_buf else "manual_adjusted",
        )
        return build_snapshot(st, cid, include_history=True)

    if action == "parse_quota_hint":
        raw_text = str(args.get("text") or "").strip()
        buf_sec = int(st.get_settings().get("reset_buffer_sec", 180))
        return parse_quota_hint(raw_text, buffer_sec=buf_sec)

    if action == "save_quota_hint":
        raw_text = str(args.get("text") or "").strip()
        buf_sec = int(st.get_settings().get("reset_buffer_sec", 180))
        hint = parse_quota_hint(raw_text, buffer_sec=buf_sec)
        if not hint["ok"]:
            raise ValueError("未能从输入中识别出刷新时间，请输入如 04:20、2小时15分钟后 或 剩余3% 04:20刷新")
        saved = st.save_quota_hint(
            reset_at_ts=float(hint["reset_at_ts"]),
            remaining_pct=hint["remaining_pct"],
            source="user_input",
            raw_text=raw_text,
        )
        snap = build_snapshot(st, cid, include_history=True)
        snap["action_result"] = {"ok": True, "quota_hint": saved}
        return snap

    if action == "clear_quota_hint":
        st.clear_quota_hint()
        return build_snapshot(st, cid, include_history=True)

    if action == "quota_trigger_now":
        target = str(args.get("target_conversation_id") or cid).strip()
        res = eng.trigger_quota_resume_now(target)
        snap = build_snapshot(st, cid, include_history=True)
        snap["action_result"] = res
        return snap

    if action == "quota_mark_recovered":
        target = str(args.get("target_conversation_id") or cid).strip()
        st.mark_quota_recovered(target, reason="ui_mark_recovered")
        return build_snapshot(st, cid, include_history=True)

    if action == "quota_cancel":
        target = str(args.get("target_conversation_id") or cid).strip()
        st.cancel_quota_resume(target, reason="ui_cancelled")
        return build_snapshot(st, cid, include_history=True)

    if action == "quota_clear_history":
        removed = st.clear_quota_history()
        snap = build_snapshot(st, cid, include_history=True)
        snap["action_result"] = {"ok": True, "removed": removed}
        return snap

    if action == "logs_clear":
        removed = st.clear_logs()
        snap = build_snapshot(st, cid, include_history=True)
        snap["action_result"] = {"ok": True, "removed": removed}
        return snap

    if action == "schedule_create":
        target = str(args.get("target_conversation_id") or cid).strip()
        if not target:
            raise ValueError("请选择目标原会话")
        sched_type = str(args.get("schedule_type") or "once")
        run_at_val = args.get("run_at") or None
        quota_reset_text = str(args.get("quota_reset_text") or "").strip()
        if quota_reset_text:
            buf_sec = int(st.get_settings().get("reset_buffer_sec", 180))
            hint = parse_quota_hint(quota_reset_text, buffer_sec=buf_sec)
            if not hint["ok"]:
                raise ValueError("未能识别额度刷新时间，请输入如 04:20、2小时15分钟后 或 剩余3% 04:20刷新")
            st.save_quota_hint(
                reset_at_ts=float(hint["reset_at_ts"]),
                remaining_pct=hint["remaining_pct"],
                source="user_schedule",
                raw_text=quota_reset_text,
            )
            run_at_val = str(int(hint["recommended_resume_ts"]))
            sched_type = "once"
        created = st.create_schedule(
            conversation_id=target,
            prompt=str(args.get("prompt") or ""),
            name=str(args.get("name") or ""),
            schedule_type=sched_type,
            run_at=run_at_val,
            delay_minutes=float(args["delay_minutes"]) if args.get("delay_minutes") else None,
            delay_seconds=float(args["delay_seconds"]) if args.get("delay_seconds") else None,
            cron_expr=args.get("cron_expr") or None,
            timezone_name=str(args.get("timezone") or "local"),
            model_override=str(args.get("model_override") or ""),
            busy_policy=args.get("busy_policy") or None,
            missed_policy=args.get("missed_policy") or None,
            max_runs=int(args["max_runs"]) if args.get("max_runs") not in (None, "", 0) else None,
        )
        snap = build_snapshot(st, cid, include_history=True)
        snap["action_result"] = {"ok": True, "schedule": created}
        return snap

    if action == "schedule_update":
        sid = str(args.get("schedule_id") or "").strip()
        patch = {k: v for k, v in args.items() if k not in ("schedule_id", "conversation_id") and v is not None}
        st.update_schedule(sid, patch)
        return build_snapshot(st, cid, include_history=True)

    if action == "schedule_delete":
        sid = str(args.get("schedule_id") or "").strip()
        st.delete_schedule(sid)
        return build_snapshot(st, cid, include_history=True)

    if action == "schedule_trigger_now":
        sid = str(args.get("schedule_id") or "").strip()
        res = eng.trigger_schedule_now(sid)
        snap = build_snapshot(st, cid, include_history=True)
        snap["action_result"] = res
        return snap

    if action == "preview_cron":
        expr = str(args.get("cron_expr") or "").strip()
        tz = str(args.get("timezone") or "local").strip()
        return {"ok": True, "runs": preview_cron_runs(expr, count=4, tz_name=tz)}

    raise ValueError(f"Unknown bridge action: {action}")


def main() -> None:
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace").strip()
    req = json.loads(raw) if raw else {}
    action = str(req.get("action") or "snapshot")
    args = req.get("args") if isinstance(req.get("args"), dict) else {}
    out = handle_bridge(action, args)
    sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
