"""Pure-stdlib MCP (Model Context Protocol) Stdio Server for Antigravity Auto-Resume.

Exposes concise, deterministic tools to:
  - Inspect & configure 5-hour quota auto-resume (global + per-conversation)
  - Manage the quota-paused auto-resume queue (adjust reset time, resume now, cancel)
  - Create / list / update / delete persistent one-shot & Cron tasks resuming IN-PLACE
    inside any existing Antigravity conversation
  - Render the Auto Resume dashboard via MCP App (`ui://auto-resume/dashboard.html`)

Invariants:
  - 0 external dependencies (Python 3.12+ stdlib only)
  - 0-byte stderr pollution
  - Deterministic sorted `tools/list`
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.cron_utils import format_local_time, parse_target_time, preview_cron_runs  # noqa: E402
from core.dispatcher import SchedulerEngine  # noqa: E402
from core.quota_parser import parse_quota_hint  # noqa: E402
from core.store import AutoResumeStore, compute_quiet_hours_exit_ts  # noqa: E402

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
APP_URI = "ui://auto-resume/dashboard.html"
UI_FILE = PLUGIN_ROOT / "ui" / "dashboard.html"
UI_MIME_TYPE = "text/html;profile=mcp-app"


def _load_version() -> str:
    try:
        meta = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))
        return str(meta.get("version") or "1.0.0")
    except Exception:
        return "1.0.0"


PLUGIN_VERSION = _load_version()

_RAW_TOOLS: list[dict[str, Any]] = [
    {
        "name": "auto_resume_status",
        "description": (
            "Inspect Auto Resume daemon health, global 5h-quota auto-resume settings, current "
            "conversation policy, pending quota-paused queue, scheduled tasks, and recent run logs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Optional target conversation ID (defaults to current)."},
                "include_history": {"type": "boolean", "default": False, "description": "Include recovered/cancelled quota items."},
            },
        },
    },
    {
        "name": "configure_auto_resume",
        "description": (
            "Configure global 5h-quota auto-resume settings (mode, probe interval, safety buffer, "
            "default prompt, 503 toggle) and/or per-conversation guard policy (inherit/enabled/disabled)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Optional conversation ID for per-session policy."},
                "global_mode": {
                    "type": "string",
                    "enum": ["all_except_excluded", "allowlist_only", "paused"],
                    "description": "Global auto-resume mode.",
                },
                "auto_resume_policy": {
                    "type": "string",
                    "enum": ["inherit", "enabled", "disabled"],
                    "description": "Per-conversation override policy.",
                },
                "custom_resume_prompt": {"type": "string", "description": "Per-conversation custom resume prompt."},
                "default_resume_prompt": {"type": "string", "description": "Global default resume prompt."},
                "probe_interval_min": {"type": "integer", "description": "Fallback probe interval in minutes when error has no reset time (default 15)."},
                "reset_buffer_sec": {"type": "integer", "description": "Extra buffer seconds added after parsed reset timestamp (default 60)."},
                "max_quota_attempts": {"type": "integer", "description": "Max retry attempts per quota pause (default 24)."},
                "also_resume_503": {"type": "boolean", "description": "Also auto-resume transient HTTP 503 capacity errors."},
                "quiet_hours_enabled": {"type": "boolean", "description": "Optional Quiet Hours deferral (default false)."},
                "quiet_start": {"type": "string", "description": "Quiet hours start HH:MM (e.g. '23:30')."},
                "quiet_end": {"type": "string", "description": "Quiet hours end HH:MM (e.g. '08:00')."},
            },
        },
    },
    {
        "name": "manage_quota_resume",
        "description": (
            "Manage a 5h-quota paused conversation: manually enqueue it, reschedule its reset/retry time, "
            "trigger immediate resume, mark recovered, cancel, or clear finished history."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["enqueue", "reschedule", "trigger_now", "mark_recovered", "cancel", "clear_history"],
                },
                "conversation_id": {"type": "string", "description": "Target conversation ID (defaults to current)."},
                "run_at": {"type": "string", "description": "Target resume time (ISO-8601, '14:30', '1:40 PM', or '+2h')."},
                "delay_minutes": {"type": "number", "description": "Delay in minutes before resuming."},
                "resume_prompt": {"type": "string", "description": "Optional custom resume prompt."},
                "model_override": {"type": "string", "description": "Optional model override (empty keeps original model)."},
                "reason": {"type": "string", "description": "Optional note/error excerpt when manually enqueueing."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "schedule_resume",
        "description": (
            "Create a persistent one-shot or recurring Cron scheduled task that sends a user prompt "
            "directly into an EXISTING original conversation (in-place resume, surviving restarts)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Target existing conversation ID (defaults to current)."},
                "prompt": {"type": "string", "description": "Prompt text sent into the original conversation when triggered."},
                "name": {"type": "string", "description": "Short human-readable task name."},
                "schedule_type": {"type": "string", "enum": ["once", "cron"], "default": "once"},
                "delay_minutes": {"type": "number", "description": "For once: trigger after N minutes."},
                "delay_seconds": {"type": "number", "description": "For once: trigger after N seconds."},
                "run_at": {"type": "string", "description": "For once: exact time (ISO-8601, '2026-12-29 09:00', '09:30', '1:40 PM', or '+2h')."},
                "quota_reset_at": {"type": "string", "description": "Optional quota reset time/text (e.g. '04:20', '2小时15分钟后', '剩余3% 04:20刷新'); automatically schedules at reset_time + 3 minutes (configured reset_buffer_sec)."},
                "cron_expr": {"type": "string", "description": "For cron: 5-field cron expression (e.g. '0 9 * * *', '*/30 * * * *', '@daily')."},
                "timezone": {"type": "string", "default": "local", "description": "IANA timezone or 'local'."},
                "model_override": {"type": "string", "default": "", "description": "Optional model ID/tier; omit to keep original conversation model."},
                "busy_policy": {"type": "string", "enum": ["wait_idle", "skip", "force"], "default": "wait_idle"},
                "missed_policy": {"type": "string", "enum": ["fire_once", "skip"], "default": "fire_once"},
                "max_runs": {"type": "integer", "description": "Optional cap on total executions for cron tasks."},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "list_schedules",
        "description": "List persistent in-place conversation schedules (all or filtered by conversation_id).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Optional conversation ID filter; omit to list all."},
                "enabled_only": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "update_schedule",
        "description": "Modify, enable/disable, or trigger immediately an existing in-place conversation schedule.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "schedule_id": {"type": "string", "description": "Schedule ID (e.g. sch_xxxxxxxxxx)."},
                "trigger_now": {"type": "boolean", "default": False, "description": "Immediately execute this schedule once now."},
                "enabled": {"type": "boolean"},
                "name": {"type": "string"},
                "prompt": {"type": "string"},
                "cron_expr": {"type": "string"},
                "run_at": {"type": "string"},
                "delay_minutes": {"type": "number"},
                "model_override": {"type": "string"},
                "busy_policy": {"type": "string", "enum": ["wait_idle", "skip", "force"]},
                "missed_policy": {"type": "string", "enum": ["fire_once", "skip"]},
                "max_runs": {"type": "integer"},
            },
            "required": ["schedule_id"],
        },
    },
    {
        "name": "delete_schedule",
        "description": "Permanently delete a scheduled in-place resume task by schedule_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "schedule_id": {"type": "string", "description": "Schedule ID to delete."},
            },
            "required": ["schedule_id"],
        },
    },
    {
        "name": "auto_resume_ui",
        "description": "Open the Auto Resume interactive console UI (shows 5h quota queue, in-place schedules, and run logs).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Optional conversation ID to focus."},
            },
        },
        "_meta": {
            "ui": {"resourceUri": APP_URI},
            "com.google.antigravity/ui": {
                "entrypoints": [{"type": "global", "title": "Auto Resume 续跑调度"}]
            },
        },
    },
    {
        "name": "app_auto_resume_action",
        "description": "Internal app-only bridge action for the Auto Resume global sidebar UI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string"},
                "args": {"type": "object"},
            },
            "required": ["action"],
        },
        "_meta": {
            "ui": {"visibility": ["app"]},
        },
    },
]

TOOLS_SPEC = sorted(_RAW_TOOLS, key=lambda t: t["name"])


def _success(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _write_message(msg: dict[str, Any]) -> None:
    raw = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def _resolve_cid(store: AutoResumeStore, args: dict[str, Any], *, required: bool = False) -> str:
    cid = str(args.get("conversation_id") or "").strip()
    if cid and cid != "__empty__":
        return cid
    fallback = store.resolve_latest_conversation_id()
    if fallback:
        return fallback
    if required:
        raise ValueError("Unable to infer conversation_id; please pass conversation_id explicitly.")
    return ""


def build_snapshot(store: AutoResumeStore, conversation_id: str = "", include_history: bool = False) -> dict[str, Any]:
    cid = conversation_id.strip() if conversation_id and conversation_id != "__empty__" else ""
    settings = store.get_settings()
    health = store.get_daemon_health()
    current_sess = store.get_session(cid) if cid else None
    eff_on, eff_reason = store.is_auto_resume_effective(cid) if cid else (settings.get("global_mode") != "paused", settings.get("global_mode", ""))
    quota_items = store.list_quota_resumes(include_history=include_history)
    schedules = store.list_schedules()
    logs = store.list_logs(limit=40)
    sessions = store.list_sessions(limit=80, include_archived=False)
    archived_count = store.count_archived_sessions()
    quiet_exit = compute_quiet_hours_exit_ts(settings)
    quota_hint = store.get_quota_hint()

    return {
        "version": PLUGIN_VERSION,
        "now_ts": time.time(),
        "now_local": format_local_time(time.time()),
        "conversation_id": cid,
        "current_session": current_sess,
        "current_effective_auto_resume": {"enabled": eff_on, "reason": eff_reason},
        "daemon": health,
        "settings": settings,
        "quota_hint": quota_hint,
        "quiet_hours_active": quiet_exit is not None,
        "quiet_hours_exit_local": format_local_time(quiet_exit) if quiet_exit else "",
        "archived_excluded_count": archived_count,
        "quota_queue": quota_items,
        "schedules": schedules,
        "sessions": sessions,
        "logs": logs,
    }


def handle_tool_call(store: AutoResumeStore, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    engine = SchedulerEngine(store)

    if tool_name == "auto_resume_status":
        cid = _resolve_cid(store, args, required=False)
        snap = build_snapshot(store, cid, include_history=bool(args.get("include_history", False)))
        summary = {
            "daemon": snap["daemon"],
            "global_mode": snap["settings"]["global_mode"],
            "probe_interval_min": snap["settings"]["probe_interval_min"],
            "reset_buffer_sec": snap["settings"]["reset_buffer_sec"],
            "current_conversation": {
                "conversation_id": cid,
                "effective_auto_resume": snap["current_effective_auto_resume"],
                "policy": (snap["current_session"] or {}).get("auto_resume_policy", "inherit"),
            },
            "quota_queue_count": len(snap["quota_queue"]),
            "quota_queue": snap["quota_queue"][:10],
            "schedules_count": len(snap["schedules"]),
            "schedules": snap["schedules"][:15],
            "recent_logs": snap["logs"][:10],
        }
        return {
            "content": [{"type": "text", "text": json.dumps(summary, ensure_ascii=False, indent=2)}],
            "structuredContent": snap,
        }

    if tool_name == "configure_auto_resume":
        global_keys = (
            "global_mode", "default_resume_prompt", "probe_interval_min",
            "reset_buffer_sec", "max_quota_attempts", "also_resume_503",
            "quiet_hours_enabled", "quiet_start", "quiet_end",
        )
        g_patch = {k: args[k] for k in global_keys if k in args and args[k] is not None}
        updated_settings = store.update_settings(g_patch) if g_patch else store.get_settings()

        updated_sess = None
        if args.get("auto_resume_policy") is not None or args.get("custom_resume_prompt") is not None:
            cid = _resolve_cid(store, args, required=True)
            updated_sess = store.set_session_policy(
                cid,
                auto_resume_policy=args.get("auto_resume_policy"),
                custom_resume_prompt=args.get("custom_resume_prompt"),
            )
        payload = {"ok": True, "settings": updated_settings, "session": updated_sess}
        return {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
            "structuredContent": payload,
        }

    if tool_name == "manage_quota_resume":
        action = str(args.get("action") or "").strip()
        if action == "clear_history":
            removed = store.clear_quota_history()
            return {
                "content": [{"type": "text", "text": json.dumps({"ok": True, "removed": removed}, ensure_ascii=False)}],
            }
        cid = _resolve_cid(store, args, required=True)

        if action == "enqueue":
            parsed_ts = None
            rsrc = "manual"
            if any(args.get(k) is not None for k in ("run_at", "delay_minutes")):
                parsed_ts = parse_target_time(
                    run_at=args.get("run_at"),
                    delay_minutes=args.get("delay_minutes"),
                )
                rsrc = "manual_time"
            res = store.enqueue_quota_resume(
                cid,
                error_excerpt=str(args.get("reason") or "手动登记 5h 额度自动续跑"),
                reset_source=rsrc,
                parsed_reset_at=parsed_ts,
                resume_prompt=args.get("resume_prompt"),
                model_override=args.get("model_override"),
                force=True,
            )
            return {
                "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                "structuredContent": res,
            }

        if action == "reschedule":
            target_ts = parse_target_time(
                run_at=args.get("run_at"),
                delay_minutes=args.get("delay_minutes"),
            )
            item = store.update_quota_resume(
                cid,
                status="pending",
                next_retry_at=target_ts,
                resume_prompt=args.get("resume_prompt"),
                model_override=args.get("model_override"),
                reset_source="manual_adjusted",
            )
            if not item:
                return {
                    "content": [{"type": "text", "text": f"No quota resume item found for {cid}; use action='enqueue' first."}],
                    "isError": True,
                }
            return {
                "content": [{"type": "text", "text": json.dumps({"ok": True, "item": item}, ensure_ascii=False, indent=2)}],
                "structuredContent": {"ok": True, "item": item},
            }

        if action == "trigger_now":
            res = engine.trigger_quota_resume_now(cid)
            return {
                "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                "structuredContent": res,
            }

        if action == "mark_recovered":
            changed = store.mark_quota_recovered(cid, reason="manual_mark_recovered")
            return {
                "content": [{"type": "text", "text": json.dumps({"ok": changed, "conversation_id": cid}, ensure_ascii=False)}],
            }

        if action == "cancel":
            changed = store.cancel_quota_resume(cid, reason="manual_cancel")
            return {
                "content": [{"type": "text", "text": json.dumps({"ok": changed, "conversation_id": cid}, ensure_ascii=False)}],
            }

        raise ValueError(f"Unsupported action: {action!r}")

    if tool_name == "schedule_resume":
        cid = _resolve_cid(store, args, required=True)
        sched_type = str(args.get("schedule_type") or ("cron" if args.get("cron_expr") else "once"))
        run_at_val = args.get("run_at")
        hint_info = None
        if args.get("quota_reset_at"):
            buf_sec = int(store.get_settings().get("reset_buffer_sec", 180))
            hint_info = parse_quota_hint(str(args["quota_reset_at"]), buffer_sec=buf_sec)
            if not hint_info["ok"]:
                raise ValueError(f"无法识别 quota_reset_at: {args['quota_reset_at']!r}")
            store.save_quota_hint(
                reset_at_ts=float(hint_info["reset_at_ts"]),
                remaining_pct=hint_info["remaining_pct"],
                source="mcp_schedule",
                raw_text=str(args["quota_reset_at"]),
            )
            run_at_val = str(int(hint_info["recommended_resume_ts"]))
            sched_type = "once"
        created = store.create_schedule(
            conversation_id=cid,
            prompt=str(args["prompt"]),
            name=str(args.get("name") or ("额度刷新后自动续跑" if hint_info else "")),
            schedule_type=sched_type,
            run_at=run_at_val,
            delay_minutes=args.get("delay_minutes"),
            delay_seconds=args.get("delay_seconds"),
            cron_expr=args.get("cron_expr"),
            timezone_name=str(args.get("timezone") or "local"),
            model_override=str(args.get("model_override") or ""),
            busy_policy=args.get("busy_policy"),
            missed_policy=args.get("missed_policy"),
            max_runs=args.get("max_runs"),
        )
        out: dict[str, Any] = {"ok": True, "schedule": created}
        if hint_info:
            out["quota_reset_hint"] = hint_info
        if created["schedule_type"] == "cron":
            out["next_runs_preview"] = preview_cron_runs(created["cron_expr"], count=3, tz_name=created["timezone"])
        return {
            "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}],
            "structuredContent": out,
        }

    if tool_name == "list_schedules":
        cid = str(args.get("conversation_id") or "").strip() or None
        items = store.list_schedules(conversation_id=cid, enabled_only=bool(args.get("enabled_only", False)))
        payload = {"count": len(items), "schedules": items}
        return {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
            "structuredContent": payload,
        }

    if tool_name == "update_schedule":
        sid = str(args["schedule_id"]).strip()
        if args.get("trigger_now"):
            res = engine.trigger_schedule_now(sid)
            return {
                "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                "structuredContent": res,
            }
        patch = {k: v for k, v in args.items() if k not in ("schedule_id", "trigger_now") and v is not None}
        updated = store.update_schedule(sid, patch)
        if not updated:
            return {"content": [{"type": "text", "text": f"Schedule not found: {sid}"}], "isError": True}
        return {
            "content": [{"type": "text", "text": json.dumps({"ok": True, "schedule": updated}, ensure_ascii=False, indent=2)}],
            "structuredContent": {"ok": True, "schedule": updated},
        }

    if tool_name == "delete_schedule":
        sid = str(args["schedule_id"]).strip()
        ok = store.delete_schedule(sid)
        return {
            "content": [{"type": "text", "text": json.dumps({"ok": ok, "schedule_id": sid}, ensure_ascii=False)}],
        }

    if tool_name == "app_auto_resume_action":
        from sidecars.daemon.bridge import handle_bridge

        action = str(args.get("action") or "snapshot").strip()
        sub_args = dict(args.get("args") or {})
        if not sub_args.get("conversation_id") and args.get("conversation_id"):
            sub_args["conversation_id"] = args["conversation_id"]

        # Route immediate send-message triggers through the Sidecar daemon queue so they execute
        # with true sidecar `agentapi send-message --as-user` privileges within ~2 seconds.
        cid = str(sub_args.get("conversation_id") or "").strip()
        if cid == "__empty__":
            cid = ""
        if action == "quota_trigger_now":
            target = str(sub_args.get("target_conversation_id") or cid).strip()
            if not target:
                raise ValueError("请先选择目标会话")
            store.enqueue_pending_action("quota_trigger_now", target)
            snap = build_snapshot(store, cid, include_history=True)
            snap["action_result"] = {"ok": True, "queued_for_sidecar": True}
            return {
                "content": [{"type": "text", "text": json.dumps({"ok": True, "queued_for_sidecar": True}, ensure_ascii=False)}],
                "structuredContent": snap,
            }
        if action == "schedule_trigger_now":
            sid = str(sub_args.get("schedule_id") or "").strip()
            if not sid:
                raise ValueError("缺少 schedule_id")
            store.enqueue_pending_action("schedule_trigger_now", sid)
            snap = build_snapshot(store, cid, include_history=True)
            snap["action_result"] = {"ok": True, "queued_for_sidecar": True}
            return {
                "content": [{"type": "text", "text": json.dumps({"ok": True, "queued_for_sidecar": True}, ensure_ascii=False)}],
                "structuredContent": snap,
            }
        if action == "tick_now":
            store.enqueue_pending_action("tick_now", "global")
            snap = build_snapshot(store, cid, include_history=True)
            snap["action_result"] = {"ok": True, "queued_for_sidecar": True}
            return {
                "content": [{"type": "text", "text": json.dumps({"ok": True, "queued_for_sidecar": True}, ensure_ascii=False)}],
                "structuredContent": snap,
            }

        res_data = handle_bridge(action, sub_args, data_dir=str(store.data_dir))
        return {
            "content": [{"type": "text", "text": json.dumps({"ok": True}, ensure_ascii=False)}],
            "structuredContent": res_data,
        }

    if tool_name == "auto_resume_ui":
        cid = _resolve_cid(store, args, required=False)
        snap = build_snapshot(store, cid, include_history=True)
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"Auto Resume 控制台已就绪（当前会话: {cid or '未绑定'}，"
                        f"待续跑队列: {len(snap['quota_queue'])}，定时任务: {len(snap['schedules'])}，"
                        f"后台守护: {'运行中' if snap['daemon']['active'] else '待启动'}）。"
                    ),
                }
            ],
            "structuredContent": snap,
        }

    raise ValueError(f"Unknown tool: {tool_name}")


def dispatch_request(store: AutoResumeStore, msg: dict[str, Any]) -> dict[str, Any] | None:
    req_id = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") or {}

    if method == "initialize":
        client_ver = str(params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSIONS[0])
        proto_ver = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
        return _success(
            req_id,
            {
                "protocolVersion": proto_ver,
                "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
                "serverInfo": {"name": "auto-resume-scheduler", "version": PLUGIN_VERSION},
            },
        )
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return _success(req_id, {})
    if method == "resources/list":
        return _success(
            req_id,
            {
                "resources": [
                    {
                        "uri": APP_URI,
                        "name": "Auto Resume 续跑调度控制台",
                        "description": "5h 额度自动续跑队列与原会话定时任务管理面板",
                        "mimeType": UI_MIME_TYPE,
                    }
                ]
            },
        )
    if method == "resources/read":
        uri = str(params.get("uri") or "")
        if uri != APP_URI:
            return _error(req_id, -32602, f"Unknown resource URI: {uri}")
        html = UI_FILE.read_text(encoding="utf-8")
        return _success(
            req_id,
            {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": UI_MIME_TYPE,
                        "text": html,
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        )
    if method == "tools/list":
        return _success(req_id, {"tools": TOOLS_SPEC})
    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        tool_args = dict(params.get("arguments") or {})
        if not tool_args.get("conversation_id"):
            meta = params.get("_meta")
            if isinstance(meta, dict):
                for key in ("conversationId", "conversation_id", "cascadeId", "sessionId"):
                    val = meta.get(key)
                    if isinstance(val, str) and val.strip():
                        tool_args["conversation_id"] = val.strip()
                        break
                if not tool_args.get("conversation_id"):
                    for mv in meta.values():
                        if isinstance(mv, dict):
                            for key in ("conversationId", "conversation_id", "cascadeId"):
                                val = mv.get(key)
                                if isinstance(val, str) and val.strip():
                                    tool_args["conversation_id"] = val.strip()
                                    break
                            if tool_args.get("conversation_id"):
                                break
        try:
            return _success(req_id, handle_tool_call(store, tool_name, tool_args))
        except Exception as exc:
            return _success(
                req_id,
                {"content": [{"type": "text", "text": f"auto-resume error ({tool_name}): {exc}"}], "isError": True},
            )
    if req_id is not None:
        return _error(req_id, -32601, f"Method not found: {method}")
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=f"Auto Resume v{PLUGIN_VERSION} MCP Stdio Server")
    parser.add_argument("--data-dir", default=None, help="Persistent plugin data directory")
    args, _ = parser.parse_known_args()

    store = AutoResumeStore(data_dir=args.data_dir)
    stdin_stream = sys.stdin.buffer

    while True:
        raw_line = stdin_stream.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            _write_message(_error(None, -32700, f"Parse error: {exc}"))
            continue
        resp = dispatch_request(store, msg)
        if resp is not None:
            _write_message(resp)


if __name__ == "__main__":
    main()
