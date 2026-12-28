"""Antigravity ConversationService client, agentapi dispatcher, and scheduler engine.

Uses ONLY official, documented Antigravity interfaces:
  - `product.v1.ConversationService` (`GetConversation`, `ListConversations`) over localhost Connect HTTP+JSON
  - `agentapi send-message --as-user [--model=<model>] <conversation_id> <prompt>` (sidecar-native in-place resume)

Performance & Safety Highlights:
  - Strict archived-conversation exclusion (both on sync reconciliation and dispatch-time guard)
  - In-memory `stat()` (mtime_ns, size) cache avoids re-reading unchanged transcript files
  - Throttled `ListConversations` pagination (<= 3 pages)
  - Optional Quiet Hours deferral
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from core.cron_utils import format_local_time, next_cron_timestamp
from core.quota_parser import inspect_transcript_tail
from core.store import AutoResumeStore, compute_quiet_hours_exit_ts, default_app_data_dir


class ConversationServiceClient:
    """Client for documented `product.v1.ConversationService` endpoints."""

    def __init__(
        self,
        ls_address: str | None = None,
        csrf_token: str | None = None,
        timeout: float = 4.0,
    ) -> None:
        self.ls_address = (os.environ.get("ANTIGRAVITY_LS_ADDRESS", "") if ls_address is None else ls_address).strip()
        self.csrf_token = (os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "") if csrf_token is None else csrf_token).strip()
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @property
    def configured(self) -> bool:
        return bool(self.ls_address)

    def _post(self, method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not self.ls_address:
            return None
        url = f"http://{self.ls_address}/product.v1.ConversationService/{method}"
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
        }
        if self.csrf_token:
            headers["x-antigravity-csrf-token"] = self.csrf_token
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except Exception:
            return None

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        return self._post("GetConversation", {"conversationId": conversation_id})

    def list_conversations_paged(
        self,
        *,
        page_size: int = 100,
        include_archived: bool = False,
        max_pages: int = 3,
    ) -> tuple[bool, list[dict[str, Any]], bool]:
        """Return `(ok, conversations, is_complete_list)`."""
        all_convs: list[dict[str, Any]] = []
        page_token = ""
        for _ in range(max(1, max_pages)):
            payload: dict[str, Any] = {
                "pageSize": max(1, min(page_size, 100)),
                "includeArchived": include_archived,
            }
            if page_token:
                payload["pageToken"] = page_token
            resp = self._post("ListConversations", payload)
            if not isinstance(resp, dict):
                return (len(all_convs) > 0), all_convs, False
            convs = resp.get("conversations")
            if isinstance(convs, list):
                all_convs.extend(convs)
            nxt = str(resp.get("nextPageToken") or "").strip()
            if not nxt:
                return True, all_convs, True
            page_token = nxt
        return True, all_convs, False


def resolve_agentapi_command() -> list[str] | None:
    """Resolve `agentapi` cleanly without shell-escaping hazards on Windows."""
    exe_env = (os.environ.get("ANTIGRAVITY_AGENTAPI_EXE") or "").strip()
    if exe_env and Path(exe_env).is_file():
        return [exe_env, "agentapi"]

    if sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA", ""))
        ls_exe = local_app / "Programs" / "antigravity" / "resources" / "bin" / "language_server.exe"
        if ls_exe.is_file():
            return [str(ls_exe), "agentapi"]

    for name in ("agentapi", "agentapi.exe", "agentapi.bat"):
        found = shutil.which(name)
        if found:
            if found.lower().endswith((".bat", ".cmd")) and sys.platform == "win32":
                return ["cmd.exe", "/c", found]
            return [found]

    app_bin = default_app_data_dir() / "bin"
    for cand_name in ("agentapi", "agentapi.bat"):
        cand = app_bin / cand_name
        if cand.is_file():
            if cand.suffix.lower() in (".bat", ".cmd") and sys.platform == "win32":
                return ["cmd.exe", "/c", str(cand)]
            return [str(cand)]
    return None


def send_message_to_conversation(
    conversation_id: str,
    prompt: str,
    *,
    as_user: bool = True,
    model_override: str = "",
    title: str = "",
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Deliver a resume message directly into an existing Antigravity conversation."""
    cmd_prefix = resolve_agentapi_command()
    if not cmd_prefix:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": "agentapi executable not found",
            "used_as_user": as_user,
        }

    def _run(use_as_user: bool) -> subprocess.CompletedProcess[str]:
        cmd = [*cmd_prefix, "send-message"]
        if use_as_user:
            cmd.append("--as-user")
            if model_override and model_override.strip():
                cmd.append(f"--model={model_override.strip()}")
        elif title:
            cmd.append(f"--title={title}")
        cmd.extend([conversation_id, prompt])
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=creationflags,
        )

    try:
        proc = _run(as_user)
        if proc.returncode != 0 and as_user and "sidecar" in (proc.stderr or "").lower():
            proc2 = _run(False)
            return {
                "ok": proc2.returncode == 0,
                "exit_code": proc2.returncode,
                "stdout": (proc2.stdout or "").strip()[:300],
                "stderr": (proc2.stderr or "").strip()[:300],
                "used_as_user": False,
            }
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout": (proc.stdout or "").strip()[:300],
            "stderr": (proc.stderr or "").strip()[:300],
            "used_as_user": as_user,
        }
    except Exception as exc:
        return {
            "ok": False,
            "exit_code": -2,
            "stdout": "",
            "stderr": str(exc)[:300],
            "used_as_user": as_user,
        }


SendFn = Callable[[str, str, str], dict[str, Any]]


class SchedulerEngine:
    """Persistent in-process scheduler & transcript watcher engine."""

    def __init__(
        self,
        store: AutoResumeStore,
        ls_client: ConversationServiceClient | None = None,
        send_fn: SendFn | None = None,
    ) -> None:
        self.store = store
        self.ls_client = ls_client or ConversationServiceClient()
        self.send_fn = send_fn
        # Performance caches (persist in resident Sidecar worker!)
        self._transcript_stat_cache: dict[str, tuple[int, int]] = {}
        self._last_sync_ts: float = 0.0
        self._agentapi_cmd_checked: bool = False
        self._agentapi_ok_cached: bool = False

    def _is_agentapi_ready(self) -> bool:
        if not self._agentapi_cmd_checked:
            self._agentapi_ok_cached = resolve_agentapi_command() is not None
            self._agentapi_cmd_checked = True
        return self._agentapi_ok_cached

    def _send(self, conversation_id: str, prompt: str, model_override: str = "") -> dict[str, Any]:
        if self.send_fn is not None:
            return self.send_fn(conversation_id, prompt, model_override)
        return send_message_to_conversation(
            conversation_id,
            prompt,
            as_user=True,
            model_override=model_override,
            title="Auto-Resume",
        )

    def sync_live_conversations(self, *, force: bool = False, min_interval_sec: float = 8.0) -> tuple[bool, int]:
        """Sync live unarchived conversations & reconcile newly archived ones."""
        if not self.ls_client.configured:
            return False, 0
        now = time.time()
        if not force and (now - self._last_sync_ts) < min_interval_sec:
            return True, len(self.store.list_sessions(limit=100, include_archived=False))

        ok, convs, is_complete = self.ls_client.list_conversations_paged(
            page_size=100,
            include_archived=False,
            max_pages=3,
        )
        if not ok:
            return False, 0

        self._last_sync_ts = now
        active_ids: set[str] = set()
        for c in convs:
            cid = str(c.get("id") or "").strip()
            if not cid:
                continue
            ann = c.get("annotations") or {}
            st = c.get("state") or {}
            meta = c.get("metadata") or {}
            is_arch = bool(ann.get("archived", False))
            title = str(ann.get("title") or st.get("summary") or "").strip()
            run_state = str(st.get("runState") or "RUN_STATE_IDLE")
            is_sub = bool(meta.get("parentConversationId"))
            tr_path = default_app_data_dir() / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
            self.store.upsert_session(
                cid,
                title=title or None,
                run_state=run_state,
                is_subagent=is_sub,
                archived=is_arch,
                transcript_path=str(tr_path) if tr_path.is_file() else None,
            )
            if not is_arch:
                active_ids.add(cid)

        # Authoritatively reconcile archived/deleted conversations via GetConversation
        # so we never have false positives on brand-new or paginated conversations.
        tracked = self.store.list_sessions(limit=120, include_archived=False)
        absent_ids = {
            s["conversation_id"]
            for s in tracked
            if not s.get("is_subagent") and s["conversation_id"] not in active_ids
        }
        for q in self.store.list_quota_resumes(include_history=False):
            if q["conversation_id"] not in active_ids:
                absent_ids.add(q["conversation_id"])
        for sch in self.store.list_schedules(enabled_only=True):
            if sch["conversation_id"] not in active_ids:
                absent_ids.add(sch["conversation_id"])

        for cid in absent_ids:
            conv = self.ls_client.get_conversation(cid)
            if not isinstance(conv, dict) or not conv.get("id"):
                # Deleted or no longer accessible on server
                if is_complete:
                    self.store.mark_conversation_archived(cid, reason="deleted_or_missing", now_ts=now)
                continue
            ann = conv.get("annotations") or {}
            if bool(ann.get("archived", False)):
                self.store.mark_conversation_archived(cid, reason="archived_on_sync", now_ts=now)
            else:
                st = conv.get("state") or {}
                self.store.upsert_session(
                    cid,
                    title=str(ann.get("title") or st.get("summary") or "").strip() or None,
                    run_state=str(st.get("runState") or "RUN_STATE_IDLE"),
                    archived=False,
                )

        return True, len(active_ids)

    def _check_live_conv_state(self, conversation_id: str, now_ts: float | None = None) -> tuple[str, bool]:
        """Return `(run_state, is_archived)` from live LS (or local cache if LS unavailable)."""
        now = now_ts if now_ts is not None else time.time()
        if self.ls_client.configured:
            conv = self.ls_client.get_conversation(conversation_id)
            if isinstance(conv, dict) and conv.get("id"):
                ann = conv.get("annotations") or {}
                st = conv.get("state") or {}
                is_arch = bool(ann.get("archived", False))
                rs = str(st.get("runState") or "RUN_STATE_IDLE")
                if is_arch:
                    self.store.mark_conversation_archived(conversation_id, reason="archived_before_dispatch", now_ts=now)
                    return rs, True
                self.store.upsert_session(conversation_id, run_state=rs, archived=False)
                return rs, False
        sess = self.store.get_session(conversation_id) or {}
        return str(sess.get("run_state") or "RUN_STATE_IDLE"), bool(sess.get("archived", False))

    def scan_transcripts_for_quota_stops(self, now_ts: float | None = None) -> int:
        """Zero-waste transcript watcher: skips archived sessions and unchanged files via stat() cache."""
        now = now_ts if now_ts is not None else time.time()
        settings = self.store.get_settings()
        include_503 = bool(settings.get("also_resume_503", False))
        sessions = self.store.list_sessions(limit=40, include_archived=False)
        newly_queued = 0

        for sess in sessions:
            if sess.get("archived"):
                continue
            cid = sess["conversation_id"]
            if (now - float(sess.get("updated_at") or 0)) > 12 * 3600:
                continue
            rs = sess.get("run_state") or "RUN_STATE_IDLE"
            if rs == "RUN_STATE_RUNNING":
                continue

            tr_path = sess.get("transcript_path") or ""
            if not tr_path:
                cand = default_app_data_dir() / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
                if cand.is_file():
                    tr_path = str(cand)
            if not tr_path:
                continue

            try:
                st = os.stat(tr_path)
            except OSError:
                continue
            sig = (st.st_mtime_ns, st.st_size)
            if self._transcript_stat_cache.get(tr_path) == sig:
                continue
            self._transcript_stat_cache[tr_path] = sig

            tail = inspect_transcript_tail(tr_path, include_503=include_503, now_ts=now)
            if not tail.get("exists"):
                continue

            if tail.get("has_activity_after_error"):
                if self.store.mark_quota_recovered(cid, reason="transcript_progressed"):
                    self.store.record_log(
                        source_type="quota_resume",
                        source_id=cid,
                        conversation_id=cid,
                        status="recovered",
                        detail="检测到原会话已恢复正常输出",
                        now_ts=now,
                    )
                continue

            det = tail["detection"]
            err_step = tail.get("last_error_step_index")
            if det.is_quota_error and err_step is not None:
                res = self.store.enqueue_quota_resume(
                    cid,
                    error_excerpt=det.error_excerpt,
                    category=det.category,
                    reset_source=det.reset_source,
                    parsed_reset_at=det.reset_at_ts,
                    error_step_index=int(err_step),
                    now_ts=now,
                )
                if res.get("queued"):
                    newly_queued += 1
                    self.store.record_log(
                        source_type="quota_resume",
                        source_id=cid,
                        conversation_id=cid,
                        status="queued",
                        detail=f"日志巡检捕获额度中断 ({det.reason}): {det.error_excerpt[:140]}",
                        now_ts=now,
                    )
        return newly_queued

    def process_due_quota_resumes(self, now_ts: float | None = None) -> int:
        now = now_ts if now_ts is not None else time.time()
        settings = self.store.get_settings()
        if settings.get("global_mode") == "paused":
            return 0
        due = self.store.get_due_quota_resumes(now_ts=now)
        if not due:
            return 0

        # Quiet hours check (optional, disabled by default)
        quiet_exit = compute_quiet_hours_exit_ts(settings, now_ts=now)
        if quiet_exit is not None:
            for item in due:
                self.store.update_quota_resume(
                    item["conversation_id"],
                    next_retry_at=quiet_exit,
                    last_attempt_result=f"deferred_quiet_hours_until_{format_local_time(quiet_exit)[11:16]}",
                )
            return 0

        dispatched = 0
        probe_sec = int(settings.get("probe_interval_min", 15)) * 60
        defer_sec = int(settings.get("busy_defer_sec", 30))

        for item in due:
            cid = item["conversation_id"]
            rs, is_arch = self._check_live_conv_state(cid, now_ts=now)
            if is_arch:
                # Already cancelled & logged by mark_conversation_archived
                continue
            if rs == "RUN_STATE_RUNNING":
                self.store.update_quota_resume(
                    cid,
                    next_retry_at=now + defer_sec,
                    last_attempt_result="deferred_running",
                )
                continue

            prompt = item.get("resume_prompt") or str(settings.get("default_resume_prompt"))
            model_ov = item.get("model_override") or ""
            res = self._send(cid, prompt, model_ov)

            if res.get("ok"):
                dispatched += 1
                next_probe = now + probe_sec
                attempts_after = int(item.get("attempt_count") or 0) + 1
                max_att = int(item.get("max_attempts") or settings.get("max_quota_attempts", 24))
                new_status = "resuming" if attempts_after < max_att else "exhausted_retries"
                self.store.update_quota_resume(
                    cid,
                    status=new_status,
                    next_retry_at=next_probe,
                    attempt_delta=1,
                    last_attempt_at=now,
                    last_attempt_result=f"dispatched (as_user={res.get('used_as_user')})",
                )
                self.store.record_log(
                    source_type="quota_resume",
                    source_id=cid,
                    conversation_id=cid,
                    prompt_preview=prompt,
                    status="dispatched",
                    detail=f"第 {attempts_after} 次自动续跑已投递至原会话",
                    exit_code=res.get("exit_code"),
                    now_ts=now,
                )
            else:
                self.store.update_quota_resume(
                    cid,
                    next_retry_at=now + min(probe_sec, 180),
                    attempt_delta=1,
                    last_attempt_at=now,
                    last_attempt_result=f"send_failed: {res.get('stderr', '')[:160]}",
                )
                self.store.record_log(
                    source_type="quota_resume",
                    source_id=cid,
                    conversation_id=cid,
                    prompt_preview=prompt,
                    status="failed",
                    detail=res.get("stderr") or "agentapi send-message failed",
                    exit_code=res.get("exit_code"),
                    now_ts=now,
                )
        return dispatched

    def trigger_quota_resume_now(self, conversation_id: str, now_ts: float | None = None) -> dict[str, Any]:
        now = now_ts if now_ts is not None else time.time()
        _, is_arch = self._check_live_conv_state(conversation_id, now_ts=now)
        if is_arch:
            return {"ok": False, "error": "目标会话已归档，已跳过续跑"}
        settings = self.store.get_settings()
        items = {q["conversation_id"]: q for q in self.store.list_quota_resumes(include_history=True)}
        item = items.get(conversation_id)
        sess = self.store.get_session(conversation_id) or {}
        prompt = (
            (item or {}).get("resume_prompt")
            or sess.get("custom_resume_prompt")
            or str(settings.get("default_resume_prompt"))
        )
        model_ov = (item or {}).get("model_override") or ""
        res = self._send(conversation_id, prompt, model_ov)
        if item:
            self.store.update_quota_resume(
                conversation_id,
                status="resuming" if res.get("ok") else "pending",
                next_retry_at=now + int(settings.get("probe_interval_min", 15)) * 60,
                attempt_delta=1,
                last_attempt_at=now,
                last_attempt_result="manual_trigger_ok" if res.get("ok") else f"manual_trigger_failed:{res.get('stderr', '')[:120]}",
            )
        self.store.record_log(
            source_type="quota_resume",
            source_id=conversation_id,
            conversation_id=conversation_id,
            prompt_preview=prompt,
            status="dispatched" if res.get("ok") else "failed",
            detail="手动立即续跑" if res.get("ok") else (res.get("stderr") or "手动续跑失败"),
            exit_code=res.get("exit_code"),
            now_ts=now,
        )
        return {"ok": bool(res.get("ok")), "result": res}

    def trigger_schedule_now(self, schedule_id: str, now_ts: float | None = None) -> dict[str, Any]:
        now = now_ts if now_ts is not None else time.time()
        sched = self.store.get_schedule(schedule_id)
        if not sched:
            return {"ok": False, "error": f"Schedule not found: {schedule_id}"}
        return self._execute_schedule(sched, now_ts=now, manual=True)

    def _execute_schedule(self, sched: dict[str, Any], *, now_ts: float, manual: bool = False) -> dict[str, Any]:
        settings = self.store.get_settings()
        sid = sched["id"]
        cid = sched["conversation_id"]
        prompt = sched["prompt"]
        model_ov = sched.get("model_override") or ""
        busy_policy = sched.get("busy_policy") or "wait_idle"
        missed_policy = sched.get("missed_policy") or "fire_once"
        tz = sched.get("timezone") or "local"

        # Hard archive guard (even for manual trigger)
        rs, is_arch = self._check_live_conv_state(cid, now_ts=now_ts)
        if is_arch:
            return {"ok": False, "status": "paused_archived", "error": "目标会话已归档，已自动暂停该定时任务"}

        # Quiet hours check for non-manual schedules
        if not manual:
            quiet_exit = compute_quiet_hours_exit_ts(settings, now_ts=now_ts)
            if quiet_exit is not None:
                self.store.update_schedule(
                    sid,
                    {
                        "next_run_at": quiet_exit,
                        "last_status": "deferred_quiet",
                        "last_error": f"静默时段内，顺延至 {format_local_time(quiet_exit)[11:16]} 执行",
                    },
                    now_ts=now_ts,
                )
                return {"ok": True, "status": "deferred_quiet"}

        scheduled_ts = float(sched.get("next_run_at") or now_ts)
        if not manual and (now_ts - scheduled_ts) > 300 and missed_policy == "skip":
            next_ts = (
                next_cron_timestamp(sched["cron_expr"], after_ts=now_ts, tz_name=tz)
                if sched["schedule_type"] == "cron"
                else None
            )
            self.store.update_schedule(
                sid,
                {
                    "next_run_at": next_ts,
                    "enabled": False if sched["schedule_type"] == "once" else True,
                    "defer_count": 0,
                    "last_status": "skipped_missed",
                    "last_error": "错过预定时间超过5分钟，按策略跳过",
                },
                now_ts=now_ts,
            )
            self.store.record_log(
                source_type="schedule",
                source_id=sid,
                conversation_id=cid,
                prompt_preview=prompt,
                status="skipped",
                detail="过期任务按 skip 策略跳过",
                now_ts=now_ts,
            )
            return {"ok": True, "status": "skipped_missed"}

        if not manual and busy_policy != "force" and rs == "RUN_STATE_RUNNING":
            if busy_policy == "skip":
                next_ts = (
                    next_cron_timestamp(sched["cron_expr"], after_ts=now_ts, tz_name=tz)
                    if sched["schedule_type"] == "cron"
                    else None
                )
                self.store.update_schedule(
                    sid,
                    {
                        "next_run_at": next_ts,
                        "enabled": False if sched["schedule_type"] == "once" else True,
                        "defer_count": 0,
                        "last_status": "skipped_busy",
                        "last_error": "目标会话正在运行，按策略跳过",
                    },
                    now_ts=now_ts,
                )
                self.store.record_log(
                    source_type="schedule",
                    source_id=sid,
                    conversation_id=cid,
                    prompt_preview=prompt,
                    status="skipped",
                    detail="目标会话忙碌(RUN_STATE_RUNNING)，跳过本次触发",
                    now_ts=now_ts,
                )
                return {"ok": True, "status": "skipped_busy"}

            defer_count = int(sched.get("defer_count") or 0) + 1
            max_defers = int(settings.get("max_busy_defers", 60))
            defer_sec = int(settings.get("busy_defer_sec", 30))
            if defer_count <= max_defers:
                self.store.update_schedule(
                    sid,
                    {
                        "next_run_at": now_ts + defer_sec,
                        "defer_count": defer_count,
                        "last_status": "deferred_busy",
                        "last_error": f"目标会话忙碌，顺延 {defer_sec}s (第 {defer_count} 次)",
                    },
                    now_ts=now_ts,
                )
                if defer_count == 1:
                    self.store.record_log(
                        source_type="schedule",
                        source_id=sid,
                        conversation_id=cid,
                        prompt_preview=prompt,
                        status="deferred",
                        detail=f"目标会话正在运行，等待空闲后投递（每 {defer_sec}s 检查一次）",
                        now_ts=now_ts,
                    )
                return {"ok": True, "status": "deferred_busy"}

        res = self._send(cid, prompt, model_ov)
        new_run_count = int(sched.get("run_count") or 0) + (1 if res.get("ok") else 0)
        max_runs = sched.get("max_runs")
        reached_cap = (max_runs is not None) and (new_run_count >= int(max_runs))

        patch: dict[str, Any] = {
            "run_count": new_run_count,
            "defer_count": 0,
            "last_run_at": now_ts,
            "last_status": "dispatched" if res.get("ok") else "failed",
            "last_error": "" if res.get("ok") else (res.get("stderr") or "send failed"),
        }

        if not manual:
            if sched["schedule_type"] == "once" or reached_cap:
                patch["enabled"] = False
                patch["next_run_at"] = None
            else:
                patch["next_run_at"] = next_cron_timestamp(sched["cron_expr"], after_ts=now_ts, tz_name=tz)
        elif reached_cap:
            patch["enabled"] = False
            patch["next_run_at"] = None

        self.store.update_schedule(sid, patch, now_ts=now_ts)
        self.store.record_log(
            source_type="schedule",
            source_id=sid,
            conversation_id=cid,
            prompt_preview=prompt,
            status="dispatched" if res.get("ok") else "failed",
            detail=("手动触发成功" if manual else "定时触发成功") if res.get("ok") else (res.get("stderr") or "投递失败"),
            exit_code=res.get("exit_code"),
            now_ts=now_ts,
        )
        return {"ok": bool(res.get("ok")), "status": patch["last_status"], "result": res}

    def process_due_schedules(self, now_ts: float | None = None) -> int:
        now = now_ts if now_ts is not None else time.time()
        due = self.store.get_due_schedules(now_ts=now)
        fired = 0
        for sched in due:
            res = self._execute_schedule(sched, now_ts=now, manual=False)
            if res.get("status") == "dispatched":
                fired += 1
        return fired

    def process_pending_actions(self, now_ts: float | None = None) -> int:
        """Execute immediate trigger requests queued by Left-Sidebar MCP App via real Sidecar agentapi."""
        now = now_ts if now_ts is not None else time.time()
        actions = self.store.pop_pending_actions()
        handled = 0
        for act in actions:
            atype = str(act.get("action_type") or "")
            tid = str(act.get("target_id") or "")
            if atype == "quota_trigger_now" and tid:
                self.trigger_quota_resume_now(tid, now_ts=now)
                handled += 1
            elif atype == "schedule_trigger_now" and tid:
                self.trigger_schedule_now(tid, now_ts=now)
                handled += 1
            elif atype == "tick_now":
                self.sync_live_conversations(force=True)
                self.scan_transcripts_for_quota_stops(now_ts=now)
                handled += 1
        return handled

    def tick(self, now_ts: float | None = None, worker_id: str = "sidecar:daemon", *, force_sync: bool = False) -> dict[str, Any]:
        now = now_ts if now_ts is not None else time.time()
        pending_handled = self.process_pending_actions(now_ts=now)
        ls_ok, conv_count = self.sync_live_conversations(force=force_sync)
        scanned_quota = self.scan_transcripts_for_quota_stops(now_ts=now)
        resumed_quota = self.process_due_quota_resumes(now_ts=now)
        fired_schedules = self.process_due_schedules(now_ts=now)
        agentapi_ok = self._is_agentapi_ready()
        detail = (
            f"convs={conv_count}, new_quota={scanned_quota}, "
            f"resumed={resumed_quota}, schedules_fired={fired_schedules}"
        )
        self.store.record_heartbeat(
            worker_id=worker_id,
            agentapi_available=agentapi_ok,
            ls_available=ls_ok,
            detail=detail,
            now_ts=now,
        )
        return {
            "ls_ok": ls_ok,
            "agentapi_ok": agentapi_ok,
            "conv_count": conv_count,
            "pending_handled": pending_handled,
            "scanned_quota": scanned_quota,
            "resumed_quota": resumed_quota,
            "fired_schedules": fired_schedules,
        }
