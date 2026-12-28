"""Thread-safe SQLite WAL state store for Antigravity Auto-Resume."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from core.cron_utils import (
    format_local_time,
    get_local_tz,
    next_cron_timestamp,
    parse_cron,
    parse_target_time,
)

DEFAULT_SETTINGS: dict[str, Any] = {
    # "all_except_excluded" | "allowlist_only" | "paused"
    "global_mode": "all_except_excluded",
    "default_resume_prompt": (
        "5小时额度已恢复，请继续从刚才中断的位置执行未完成的任务，不需要重复已完成的工作。"
    ),
    "probe_interval_min": 15,
    "reset_buffer_sec": 180,
    "max_quota_attempts": 24,
    "also_resume_503": False,
    "skip_subagents": True,
    "default_busy_policy": "wait_idle",
    "default_missed_policy": "fire_once",
    "busy_defer_sec": 30,
    "max_busy_defers": 60,
    "quiet_hours_enabled": False,
    "quiet_start": "23:30",
    "quiet_end": "08:00",
}


def default_app_data_dir() -> Path:
    env_dir = os.environ.get("ANTIGRAVITY_APP_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".gemini" / "antigravity"


def default_data_dir() -> Path:
    for key in ("AUTO_RESUME_DATA_DIR", "PLUGIN_DATA"):
        val = os.environ.get(key)
        if val and val.strip():
            return Path(val.strip())
    return default_app_data_dir() / "plugin_data" / "auto-resume"


def _parse_hhmm(value: str, fallback: tuple[int, int]) -> tuple[int, int]:
    parts = str(value or "").strip().split(":")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        hh, mm = int(parts[0]), int(parts[1])
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh, mm
    return fallback


def compute_quiet_hours_exit_ts(
    settings: dict[str, Any],
    now_ts: float | None = None,
) -> float | None:
    """If `now_ts` falls inside configured Quiet Hours, return the UTC epoch when Quiet Hours end; else None."""
    if not settings.get("quiet_hours_enabled", False):
        return None
    now = now_ts if now_ts is not None else time.time()
    tz = get_local_tz()
    dt = datetime.fromtimestamp(now, tz=tz)
    sh, sm = _parse_hhmm(str(settings.get("quiet_start") or "23:30"), (23, 30))
    eh, em = _parse_hhmm(str(settings.get("quiet_end") or "08:00"), (8, 0))
    if (sh, sm) == (eh, em):
        return None

    cur_m = dt.hour * 60 + dt.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em

    in_quiet = False
    if start_m < end_m:
        # Same-day window, e.g. 12:00 -> 14:00
        in_quiet = start_m <= cur_m < end_m
        exit_dt = dt.replace(hour=eh, minute=em, second=0, microsecond=0)
    else:
        # Overnight window, e.g. 23:30 -> 08:00
        in_quiet = cur_m >= start_m or cur_m < end_m
        if cur_m >= start_m:
            exit_dt = (dt + timedelta(days=1)).replace(hour=eh, minute=em, second=0, microsecond=0)
        else:
            exit_dt = dt.replace(hour=eh, minute=em, second=0, microsecond=0)

    if not in_quiet:
        return None
    return max(exit_dt.timestamp(), now + 60.0)


class AutoResumeStore:
    """Persistent WAL SQLite store shared across Hooks, MCP server, and Sidecar daemon."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "auto_resume.db"
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=8000;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    conversation_id TEXT PRIMARY KEY,
                    title TEXT DEFAULT '',
                    workspace_path TEXT DEFAULT '',
                    transcript_path TEXT DEFAULT '',
                    model_name TEXT DEFAULT '',
                    run_state TEXT DEFAULT 'RUN_STATE_IDLE',
                    is_subagent INTEGER DEFAULT 0,
                    archived INTEGER DEFAULT 0,
                    auto_resume_policy TEXT DEFAULT 'inherit',
                    custom_resume_prompt TEXT DEFAULT '',
                    last_stop_reason TEXT DEFAULT '',
                    last_error TEXT DEFAULT '',
                    last_seen_step_index INTEGER DEFAULT -1,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS quota_resumes (
                    conversation_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    error_excerpt TEXT DEFAULT '',
                    category TEXT DEFAULT 'quota_5h',
                    detected_at REAL NOT NULL,
                    reset_source TEXT DEFAULT 'none',
                    parsed_reset_at REAL,
                    next_retry_at REAL NOT NULL,
                    attempt_count INTEGER DEFAULT 0,
                    max_attempts INTEGER DEFAULT 24,
                    resume_prompt TEXT DEFAULT '',
                    model_override TEXT DEFAULT '',
                    last_attempt_at REAL,
                    last_attempt_result TEXT DEFAULT '',
                    error_step_index INTEGER DEFAULT -1,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS schedules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    conversation_title TEXT DEFAULT '',
                    prompt TEXT NOT NULL,
                    model_override TEXT DEFAULT '',
                    schedule_type TEXT NOT NULL,
                    cron_expr TEXT DEFAULT '',
                    timezone TEXT DEFAULT 'local',
                    next_run_at REAL,
                    enabled INTEGER DEFAULT 1,
                    busy_policy TEXT DEFAULT 'wait_idle',
                    missed_policy TEXT DEFAULT 'fire_once',
                    max_runs INTEGER,
                    run_count INTEGER DEFAULT 0,
                    defer_count INTEGER DEFAULT 0,
                    last_run_at REAL,
                    last_status TEXT DEFAULT '',
                    last_error TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS run_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_type TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    conversation_title TEXT DEFAULT '',
                    prompt_preview TEXT DEFAULT '',
                    status TEXT NOT NULL,
                    detail TEXT DEFAULT '',
                    exit_code INTEGER,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daemon_heartbeat (
                    worker_id TEXT PRIMARY KEY,
                    last_beat_ts REAL NOT NULL,
                    agentapi_available INTEGER DEFAULT 0,
                    ls_available INTEGER DEFAULT 0,
                    detail TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS pending_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_schedules_due
                    ON schedules (enabled, next_run_at);
                CREATE INDEX IF NOT EXISTS idx_quota_status
                    ON quota_resumes (status, next_retry_at);
                CREATE INDEX IF NOT EXISTS idx_logs_created
                    ON run_logs (created_at DESC);
                """
            )
            # Safe schema migration for existing v1.0/v1.1 databases missing `archived`
            cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
            if "archived" not in cols:
                conn.execute("ALTER TABLE sessions ADD COLUMN archived INTEGER DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_active ON sessions (archived, is_subagent, updated_at DESC)")

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        merged = dict(DEFAULT_SETTINGS)
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
        for row in rows:
            if row["key"] not in DEFAULT_SETTINGS:
                continue
            try:
                merged[row["key"]] = json.loads(row["value_json"])
            except Exception:
                pass
        return merged

    def get_quota_hint(self, now_ts: float | None = None) -> dict[str, Any] | None:
        """Return latest known upcoming 5h quota reset hint if still relevant (not expired > 10m ago)."""
        now = now_ts if now_ts is not None else time.time()
        with self._connect() as conn:
            row = conn.execute("SELECT value_json FROM settings WHERE key = '_quota_hint'").fetchone()
        if not row:
            return None
        try:
            data = json.loads(row["value_json"])
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        reset_ts = data.get("reset_at_ts")
        if not reset_ts or float(reset_ts) < (now - 600):
            return None
        buf = int(self.get_settings().get("reset_buffer_sec", 180))
        rec_ts = float(reset_ts) + buf
        data["buffer_sec"] = buf
        data["recommended_resume_ts"] = rec_ts
        data["reset_at_local"] = format_local_time(float(reset_ts))
        data["recommended_resume_local"] = format_local_time(rec_ts)
        data["seconds_until_reset"] = max(0, int(float(reset_ts) - now))
        data["seconds_until_resume"] = max(0, int(rec_ts - now))
        return data

    def save_quota_hint(
        self,
        *,
        reset_at_ts: float,
        remaining_pct: float | None = None,
        source: str = "user_input",
        raw_text: str = "",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        now = now_ts if now_ts is not None else time.time()
        payload = {
            "reset_at_ts": float(reset_at_ts),
            "remaining_pct": remaining_pct,
            "source": source,
            "raw_text": raw_text[:160],
            "updated_at": now,
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value_json, updated_at)
                VALUES ('_quota_hint', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (json.dumps(payload, ensure_ascii=False), now),
            )
        return self.get_quota_hint(now_ts=now) or payload

    def clear_quota_hint(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM settings WHERE key = '_quota_hint'")

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        allowed = set(DEFAULT_SETTINGS.keys())
        cleaned: dict[str, Any] = {}
        for k, v in patch.items():
            if k not in allowed or v is None:
                continue
            if k == "global_mode" and v not in ("all_except_excluded", "allowlist_only", "paused"):
                raise ValueError(f"Invalid global_mode: {v!r}")
            if k == "probe_interval_min":
                v = max(1, min(240, int(v)))
            elif k == "reset_buffer_sec":
                v = max(0, min(1800, int(v)))
            elif k == "max_quota_attempts":
                v = max(1, min(100, int(v)))
            elif k in ("also_resume_503", "skip_subagents", "quiet_hours_enabled"):
                v = bool(v)
            elif k in ("quiet_start", "quiet_end"):
                hh, mm = _parse_hhmm(str(v), (23, 30) if k == "quiet_start" else (8, 0))
                v = f"{hh:02d}:{mm:02d}"
            elif k == "default_busy_policy" and v not in ("wait_idle", "skip", "force"):
                raise ValueError(f"Invalid default_busy_policy: {v!r}")
            elif k == "default_missed_policy" and v not in ("fire_once", "skip"):
                raise ValueError(f"Invalid default_missed_policy: {v!r}")
            elif k == "busy_defer_sec":
                v = max(10, min(600, int(v)))
            elif k == "max_busy_defers":
                v = max(1, min(500, int(v)))
            cleaned[k] = v

        if cleaned:
            with self._connect() as conn:
                for k, v in cleaned.items():
                    conn.execute(
                        """
                        INSERT INTO settings (key, value_json, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET
                            value_json = excluded.value_json,
                            updated_at = excluded.updated_at
                        """,
                        (k, json.dumps(v, ensure_ascii=False), now),
                    )
        return self.get_settings()

    # ------------------------------------------------------------------
    # Sessions & Archive Handling
    # ------------------------------------------------------------------
    def upsert_session(
        self,
        conversation_id: str,
        *,
        title: str | None = None,
        workspace_path: str | None = None,
        transcript_path: str | None = None,
        model_name: str | None = None,
        run_state: str | None = None,
        is_subagent: bool | None = None,
        archived: bool | None = None,
        last_stop_reason: str | None = None,
        last_error: str | None = None,
        last_seen_step_index: int | None = None,
    ) -> dict[str, Any]:
        cid = conversation_id.strip()
        if not cid:
            raise ValueError("conversation_id is required")
        now = time.time()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM sessions WHERE conversation_id = ?", (cid,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO sessions (
                        conversation_id, title, workspace_path, transcript_path,
                        model_name, run_state, is_subagent, archived, auto_resume_policy,
                        custom_resume_prompt, last_stop_reason, last_error,
                        last_seen_step_index, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'inherit', '', ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        (title or "").strip(),
                        (workspace_path or "").strip(),
                        (transcript_path or "").strip(),
                        (model_name or "").strip(),
                        (run_state or "RUN_STATE_IDLE").strip(),
                        1 if is_subagent else 0,
                        1 if archived else 0,
                        (last_stop_reason or "").strip(),
                        (last_error or "").strip()[:500],
                        int(last_seen_step_index) if last_seen_step_index is not None else -1,
                        now,
                    ),
                )
            else:
                new_title = title.strip() if (title is not None and title.strip()) else existing["title"]
                new_ws = workspace_path.strip() if (workspace_path is not None and workspace_path.strip()) else existing["workspace_path"]
                new_tr = transcript_path.strip() if (transcript_path is not None and transcript_path.strip()) else existing["transcript_path"]
                new_model = model_name.strip() if (model_name is not None and model_name.strip()) else existing["model_name"]
                new_rs = run_state.strip() if (run_state is not None and run_state.strip()) else existing["run_state"]
                new_sub = (1 if is_subagent else 0) if is_subagent is not None else existing["is_subagent"]
                new_arch = (1 if archived else 0) if archived is not None else existing["archived"]
                new_stop = last_stop_reason.strip() if last_stop_reason is not None else existing["last_stop_reason"]
                new_err = last_error.strip()[:500] if last_error is not None else existing["last_error"]
                new_step = (
                    max(int(existing["last_seen_step_index"]), int(last_seen_step_index))
                    if last_seen_step_index is not None
                    else existing["last_seen_step_index"]
                )
                conn.execute(
                    """
                    UPDATE sessions SET
                        title = ?, workspace_path = ?, transcript_path = ?,
                        model_name = ?, run_state = ?, is_subagent = ?, archived = ?,
                        last_stop_reason = ?, last_error = ?,
                        last_seen_step_index = ?, updated_at = ?
                    WHERE conversation_id = ?
                    """,
                    (
                        new_title, new_ws, new_tr, new_model, new_rs,
                        new_sub, new_arch, new_stop, new_err, new_step, now, cid,
                    ),
                )
            row = conn.execute(
                "SELECT * FROM sessions WHERE conversation_id = ?", (cid,)
            ).fetchone()
        return dict(row) if row else {}

    def mark_conversation_archived(
        self,
        conversation_id: str,
        *,
        reason: str = "conversation_archived",
        now_ts: float | None = None,
    ) -> dict[str, int]:
        """Mark a session archived and automatically cancel its quota resume & pause its schedules."""
        cid = conversation_id.strip()
        if not cid:
            return {"quota_cancelled": 0, "schedules_paused": 0}
        now = now_ts if now_ts is not None else time.time()
        with self._connect() as conn:
            conn.execute(
                "UPDATE sessions SET archived = 1, updated_at = ? WHERE conversation_id = ?",
                (now, cid),
            )
            q_cur = conn.execute(
                """
                UPDATE quota_resumes
                SET status = 'cancelled', last_attempt_result = ?, updated_at = ?
                WHERE conversation_id = ? AND status IN ('pending', 'resuming')
                """,
                (reason, now, cid),
            )
            s_cur = conn.execute(
                """
                UPDATE schedules
                SET enabled = 0, last_status = 'paused_archived',
                    last_error = '会话已归档，定时任务已自动暂停', updated_at = ?
                WHERE conversation_id = ? AND enabled = 1
                """,
                (now, cid),
            )
        if q_cur.rowcount > 0:
            self.record_log(
                source_type="quota_resume",
                source_id=cid,
                conversation_id=cid,
                status="skipped",
                detail="会话已归档，已自动取消待续跑任务",
                now_ts=now,
            )
        if s_cur.rowcount > 0:
            self.record_log(
                source_type="schedule",
                source_id=cid,
                conversation_id=cid,
                status="skipped",
                detail=f"会话已归档，已自动暂停 {s_cur.rowcount} 个原会话定时任务",
                now_ts=now,
            )
        return {"quota_cancelled": int(q_cur.rowcount), "schedules_paused": int(s_cur.rowcount)}

    def reconcile_archived_sessions(self, active_ids: set[str], now_ts: float | None = None) -> int:
        """Mark tracked non-subagent sessions absent from the complete unarchived list as archived."""
        now = now_ts if now_ts is not None else time.time()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT conversation_id FROM sessions WHERE archived = 0 AND is_subagent = 0"
            ).fetchall()
        archived_count = 0
        for r in rows:
            cid = str(r["conversation_id"])
            if cid not in active_ids:
                self.mark_conversation_archived(cid, reason="archived_on_sync", now_ts=now)
                archived_count += 1
        return archived_count

    def count_archived_sessions(self) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM sessions WHERE archived = 1 AND is_subagent = 0"
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def set_session_policy(
        self,
        conversation_id: str,
        *,
        auto_resume_policy: str | None = None,
        custom_resume_prompt: str | None = None,
    ) -> dict[str, Any]:
        cid = conversation_id.strip()
        if not cid:
            raise ValueError("conversation_id is required")
        if auto_resume_policy is not None and auto_resume_policy not in ("inherit", "enabled", "disabled"):
            raise ValueError(f"Invalid auto_resume_policy: {auto_resume_policy!r}")
        self.upsert_session(cid)
        now = time.time()
        with self._connect() as conn:
            if auto_resume_policy is not None:
                conn.execute(
                    "UPDATE sessions SET auto_resume_policy = ?, updated_at = ? WHERE conversation_id = ?",
                    (auto_resume_policy, now, cid),
                )
            if custom_resume_prompt is not None:
                conn.execute(
                    "UPDATE sessions SET custom_resume_prompt = ?, updated_at = ? WHERE conversation_id = ?",
                    (custom_resume_prompt.strip(), now, cid),
                )
            row = conn.execute(
                "SELECT * FROM sessions WHERE conversation_id = ?", (cid,)
            ).fetchone()
        return dict(row) if row else {}

    def get_session(self, conversation_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE conversation_id = ?",
                (conversation_id.strip(),),
            ).fetchone()
        return dict(row) if row else None

    def list_sessions(self, limit: int = 50, *, include_archived: bool = False) -> list[dict[str, Any]]:
        where = "" if include_archived else "WHERE archived = 0"
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM sessions {where} ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [dict(r) for r in rows]

    def resolve_latest_conversation_id(self) -> str:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT conversation_id FROM sessions WHERE archived = 0 AND is_subagent = 0 ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            if not row:
                row = conn.execute(
                    "SELECT conversation_id FROM sessions WHERE archived = 0 ORDER BY updated_at DESC LIMIT 1"
                ).fetchone()
        return str(row["conversation_id"]) if row else ""

    def is_auto_resume_effective(self, conversation_id: str) -> tuple[bool, str]:
        """Evaluate archive state, global mode, and per-session policy."""
        settings = self.get_settings()
        sess = self.get_session(conversation_id)
        if sess and sess.get("archived"):
            return False, "conversation_archived"
        if sess and sess.get("is_subagent") and settings.get("skip_subagents", True):
            if sess.get("auto_resume_policy") != "enabled":
                return False, "subagent_skipped"

        global_mode = settings.get("global_mode", "all_except_excluded")
        policy = (sess or {}).get("auto_resume_policy", "inherit")
        if global_mode == "paused":
            return False, "global_paused"
        if policy == "disabled":
            return False, "session_disabled"
        if policy == "enabled":
            return True, "session_enabled"
        if global_mode == "allowlist_only":
            return False, "not_in_allowlist"
        return True, "global_default"

    # ------------------------------------------------------------------
    # Quota Auto-Resume Queue
    # ------------------------------------------------------------------
    def enqueue_quota_resume(
        self,
        conversation_id: str,
        *,
        error_excerpt: str,
        category: str = "quota_5h",
        reset_source: str = "none",
        parsed_reset_at: float | None = None,
        error_step_index: int = -1,
        resume_prompt: str | None = None,
        model_override: str | None = None,
        force: bool = False,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        cid = conversation_id.strip()
        if not cid:
            raise ValueError("conversation_id is required")
        now = now_ts if now_ts is not None else time.time()
        settings = self.get_settings()
        sess = self.get_session(cid) or {}

        # Never auto-resume archived conversations (even if force=False; allow explicit force only if unarchived)
        if sess.get("archived"):
            return {"queued": False, "reason": "conversation_archived", "conversation_id": cid}

        allowed, policy_reason = self.is_auto_resume_effective(cid)
        if not force and not allowed:
            return {"queued": False, "reason": policy_reason, "conversation_id": cid}

        buffer_sec = int(settings.get("reset_buffer_sec", 60))
        probe_sec = int(settings.get("probe_interval_min", 15)) * 60
        max_attempts = int(settings.get("max_quota_attempts", 24))

        if parsed_reset_at and parsed_reset_at > now:
            next_retry = parsed_reset_at + buffer_sec
            # Remember this upcoming 5h reset time globally for proactive recommendations
            self.save_quota_hint(
                reset_at_ts=parsed_reset_at,
                remaining_pct=0.0,
                source=f"auto_detected:{reset_source}",
                raw_text=error_excerpt[:120],
                now_ts=now,
            )
        else:
            next_retry = now + probe_sec

        effective_prompt = (
            (resume_prompt or "").strip()
            or (sess.get("custom_resume_prompt") or "").strip()
            or str(settings.get("default_resume_prompt", DEFAULT_SETTINGS["default_resume_prompt"]))
        )

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM quota_resumes WHERE conversation_id = ?", (cid,)
            ).fetchone()

            if existing is not None:
                prev_status = existing["status"]
                prev_step = int(existing["error_step_index"] or -1)
                if (
                    not force
                    and prev_status in ("pending", "resuming")
                    and error_step_index >= 0
                    and prev_step == error_step_index
                ):
                    return {"queued": False, "reason": "already_queued_same_step", "item": self._enrich_quota(dict(existing))}

                attempt_count = int(existing["attempt_count"] or 0) if prev_status in ("pending", "resuming") else 0
                if attempt_count >= max_attempts:
                    conn.execute(
                        """
                        UPDATE quota_resumes SET
                            status = 'exhausted_retries',
                            error_excerpt = ?,
                            last_attempt_result = 'hit_max_attempts',
                            updated_at = ?
                        WHERE conversation_id = ?
                        """,
                        (error_excerpt[:400], now, cid),
                    )
                    row = conn.execute("SELECT * FROM quota_resumes WHERE conversation_id = ?", (cid,)).fetchone()
                    return {"queued": False, "reason": "max_attempts_reached", "item": self._enrich_quota(dict(row))}

                keep_prompt = resume_prompt.strip() if (resume_prompt and resume_prompt.strip()) else (existing["resume_prompt"] or effective_prompt)
                keep_model = model_override.strip() if (model_override is not None) else (existing["model_override"] or "")
                conn.execute(
                    """
                    UPDATE quota_resumes SET
                        status = 'pending',
                        error_excerpt = ?,
                        category = ?,
                        detected_at = CASE WHEN status IN ('pending', 'resuming') THEN detected_at ELSE ? END,
                        reset_source = ?,
                        parsed_reset_at = ?,
                        next_retry_at = ?,
                        attempt_count = ?,
                        max_attempts = ?,
                        resume_prompt = ?,
                        model_override = ?,
                        error_step_index = ?,
                        updated_at = ?
                    WHERE conversation_id = ?
                    """,
                    (
                        error_excerpt[:400], category, now, reset_source,
                        parsed_reset_at, next_retry, attempt_count, max_attempts,
                        keep_prompt, keep_model, error_step_index, now, cid,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO quota_resumes (
                        conversation_id, status, error_excerpt, category, detected_at,
                        reset_source, parsed_reset_at, next_retry_at, attempt_count,
                        max_attempts, resume_prompt, model_override, error_step_index, updated_at
                    ) VALUES (?, 'pending', ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid, error_excerpt[:400], category, now, reset_source,
                        parsed_reset_at, next_retry, max_attempts, effective_prompt,
                        (model_override or "").strip(), error_step_index, now,
                    ),
                )
            row = conn.execute("SELECT * FROM quota_resumes WHERE conversation_id = ?", (cid,)).fetchone()
        return {"queued": True, "reason": policy_reason, "item": self._enrich_quota(dict(row))}

    def _enrich_quota(self, item: dict[str, Any]) -> dict[str, Any]:
        sess = self.get_session(item["conversation_id"]) or {}
        now = time.time()
        next_ts = item.get("next_retry_at")
        item["conversation_title"] = sess.get("title") or item["conversation_id"][:8]
        item["model_name"] = sess.get("model_name") or ""
        item["run_state"] = sess.get("run_state") or "RUN_STATE_IDLE"
        item["archived"] = bool(sess.get("archived"))
        item["next_retry_local"] = format_local_time(next_ts)
        item["parsed_reset_local"] = format_local_time(item.get("parsed_reset_at"))
        item["detected_local"] = format_local_time(item.get("detected_at"))
        item["seconds_remaining"] = max(0, int(next_ts - now)) if next_ts else 0
        return item

    def list_quota_resumes(self, include_history: bool = False) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if include_history:
                rows = conn.execute(
                    "SELECT * FROM quota_resumes ORDER BY updated_at DESC LIMIT 50"
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM quota_resumes
                    WHERE status IN ('pending', 'resuming')
                    ORDER BY next_retry_at ASC
                    """
                ).fetchall()
        return [self._enrich_quota(dict(r)) for r in rows]

    def get_due_quota_resumes(self, now_ts: float | None = None) -> list[dict[str, Any]]:
        now = now_ts if now_ts is not None else time.time()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM quota_resumes
                WHERE status = 'pending' AND next_retry_at <= ?
                ORDER BY next_retry_at ASC
                """,
                (now,),
            ).fetchall()
        return [self._enrich_quota(dict(r)) for r in rows]

    def update_quota_resume(
        self,
        conversation_id: str,
        *,
        status: str | None = None,
        next_retry_at: float | None = None,
        resume_prompt: str | None = None,
        model_override: str | None = None,
        attempt_delta: int = 0,
        last_attempt_at: float | None = None,
        last_attempt_result: str | None = None,
        reset_source: str | None = None,
    ) -> dict[str, Any] | None:
        cid = conversation_id.strip()
        now = time.time()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM quota_resumes WHERE conversation_id = ?", (cid,)
            ).fetchone()
            if existing is None:
                return None
            new_status = status if status is not None else existing["status"]
            new_next = next_retry_at if next_retry_at is not None else existing["next_retry_at"]
            new_prompt = resume_prompt.strip() if resume_prompt is not None else existing["resume_prompt"]
            new_model = model_override.strip() if model_override is not None else existing["model_override"]
            new_attempts = int(existing["attempt_count"] or 0) + attempt_delta
            new_last_at = last_attempt_at if last_attempt_at is not None else existing["last_attempt_at"]
            new_last_res = last_attempt_result if last_attempt_result is not None else existing["last_attempt_result"]
            new_rsrc = reset_source if reset_source is not None else existing["reset_source"]
            conn.execute(
                """
                UPDATE quota_resumes SET
                    status = ?, next_retry_at = ?, resume_prompt = ?,
                    model_override = ?, attempt_count = ?, last_attempt_at = ?,
                    last_attempt_result = ?, reset_source = ?, updated_at = ?
                WHERE conversation_id = ?
                """,
                (
                    new_status, new_next, new_prompt, new_model, new_attempts,
                    new_last_at, new_last_res, new_rsrc, now, cid,
                ),
            )
            row = conn.execute("SELECT * FROM quota_resumes WHERE conversation_id = ?", (cid,)).fetchone()
        return self._enrich_quota(dict(row)) if row else None

    def mark_quota_recovered(self, conversation_id: str, reason: str = "completed") -> bool:
        now = time.time()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE quota_resumes
                SET status = 'recovered', last_attempt_result = ?, updated_at = ?
                WHERE conversation_id = ? AND status IN ('pending', 'resuming')
                """,
                (reason, now, conversation_id.strip()),
            )
            return cur.rowcount > 0

    def cancel_quota_resume(self, conversation_id: str, reason: str = "cancelled") -> bool:
        now = time.time()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE quota_resumes
                SET status = 'cancelled', last_attempt_result = ?, updated_at = ?
                WHERE conversation_id = ? AND status IN ('pending', 'resuming')
                """,
                (reason, now, conversation_id.strip()),
            )
            return cur.rowcount > 0

    def clear_quota_history(self) -> int:
        """Delete finished (recovered / cancelled / exhausted_retries) quota items."""
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM quota_resumes WHERE status NOT IN ('pending', 'resuming')"
            )
            return int(cur.rowcount)

    # ------------------------------------------------------------------
    # Scheduled Tasks (One-shot & Cron in Original Conversation)
    # ------------------------------------------------------------------
    def create_schedule(
        self,
        *,
        conversation_id: str,
        prompt: str,
        name: str = "",
        schedule_type: str = "once",
        run_at: str | None = None,
        delay_minutes: float | None = None,
        delay_seconds: float | None = None,
        cron_expr: str | None = None,
        timezone_name: str = "local",
        model_override: str = "",
        busy_policy: str | None = None,
        missed_policy: str | None = None,
        max_runs: int | None = None,
        enabled: bool = True,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        cid = conversation_id.strip()
        if not cid:
            raise ValueError("conversation_id is required")
        sess = self.get_session(cid) or {}
        if sess.get("archived"):
            raise ValueError("目标会话已归档，无法创建定时续跑任务（请先取消归档）")
        prompt_text = prompt.strip()
        if not prompt_text:
            raise ValueError("prompt is required")
        if schedule_type not in ("once", "cron"):
            raise ValueError("schedule_type must be 'once' or 'cron'")

        settings = self.get_settings()
        now = now_ts if now_ts is not None else time.time()
        tz = (timezone_name or "local").strip() or "local"

        if schedule_type == "cron":
            if not cron_expr or not cron_expr.strip():
                raise ValueError("cron_expr is required for schedule_type='cron'")
            parsed = parse_cron(cron_expr)
            clean_cron = str(parsed["expr"])
            if parsed.get("tz_override"):
                tz = str(parsed["tz_override"])
            next_run = next_cron_timestamp(clean_cron, after_ts=now, tz_name=tz)
        else:
            clean_cron = ""
            next_run = parse_target_time(
                run_at=run_at,
                delay_seconds=delay_seconds,
                delay_minutes=delay_minutes,
                tz_name=tz,
                now_ts=now,
            )

        bpol = busy_policy or str(settings.get("default_busy_policy", "wait_idle"))
        mpol = missed_policy or str(settings.get("default_missed_policy", "fire_once"))
        if bpol not in ("wait_idle", "skip", "force"):
            raise ValueError(f"Invalid busy_policy: {bpol!r}")
        if mpol not in ("fire_once", "skip"):
            raise ValueError(f"Invalid missed_policy: {mpol!r}")

        conv_title = sess.get("title") or cid[:8]
        task_name = name.strip() or (
            f"Cron ({clean_cron})" if schedule_type == "cron" else f"定时续跑 ({format_local_time(next_run, tz)[5:16]})"
        )
        sid = "sch_" + uuid.uuid4().hex[:10]

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO schedules (
                    id, name, conversation_id, conversation_title, prompt,
                    model_override, schedule_type, cron_expr, timezone,
                    next_run_at, enabled, busy_policy, missed_policy,
                    max_runs, run_count, defer_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
                """,
                (
                    sid, task_name, cid, conv_title, prompt_text,
                    model_override.strip(), schedule_type, clean_cron, tz,
                    next_run, 1 if enabled else 0, bpol, mpol,
                    int(max_runs) if max_runs is not None else None,
                    now, now,
                ),
            )
            row = conn.execute("SELECT * FROM schedules WHERE id = ?", (sid,)).fetchone()
        return self._enrich_schedule(dict(row))

    def _enrich_schedule(self, item: dict[str, Any]) -> dict[str, Any]:
        sess = self.get_session(item["conversation_id"]) or {}
        now = time.time()
        tz = item.get("timezone") or "local"
        item["enabled"] = bool(item.get("enabled"))
        if sess.get("title"):
            item["conversation_title"] = sess["title"]
        item["run_state"] = sess.get("run_state") or "RUN_STATE_IDLE"
        item["archived"] = bool(sess.get("archived"))
        item["next_run_local"] = format_local_time(item.get("next_run_at"), tz)
        item["last_run_local"] = format_local_time(item.get("last_run_at"), tz)
        nxt = item.get("next_run_at")
        item["seconds_remaining"] = max(0, int(nxt - now)) if (nxt and item["enabled"]) else 0
        return item

    def get_schedule(self, schedule_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id.strip(),)).fetchone()
        return self._enrich_schedule(dict(row)) if row else None

    def list_schedules(self, conversation_id: str | None = None, enabled_only: bool = False) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if conversation_id and conversation_id.strip():
            clauses.append("conversation_id = ?")
            params.append(conversation_id.strip())
        if enabled_only:
            clauses.append("enabled = 1")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM schedules {where} ORDER BY enabled DESC, COALESCE(next_run_at, 9999999999) ASC",
                params,
            ).fetchall()
        return [self._enrich_schedule(dict(r)) for r in rows]

    def get_due_schedules(self, now_ts: float | None = None) -> list[dict[str, Any]]:
        now = now_ts if now_ts is not None else time.time()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM schedules
                WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?
                ORDER BY next_run_at ASC
                """,
                (now,),
            ).fetchall()
        return [self._enrich_schedule(dict(r)) for r in rows]

    def update_schedule(self, schedule_id: str, patch: dict[str, Any], now_ts: float | None = None) -> dict[str, Any] | None:
        sid = schedule_id.strip()
        now = now_ts if now_ts is not None else time.time()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM schedules WHERE id = ?", (sid,)).fetchone()
            if existing is None:
                return None
            data = dict(existing)

            if "name" in patch and patch["name"] is not None:
                data["name"] = str(patch["name"]).strip() or data["name"]
            if "prompt" in patch and patch["prompt"] is not None:
                p = str(patch["prompt"]).strip()
                if p:
                    data["prompt"] = p
            if "model_override" in patch and patch["model_override"] is not None:
                data["model_override"] = str(patch["model_override"]).strip()
            if "busy_policy" in patch and patch["busy_policy"] in ("wait_idle", "skip", "force"):
                data["busy_policy"] = patch["busy_policy"]
            if "missed_policy" in patch and patch["missed_policy"] in ("fire_once", "skip"):
                data["missed_policy"] = patch["missed_policy"]
            if "max_runs" in patch:
                val = patch["max_runs"]
                data["max_runs"] = int(val) if val not in (None, "", 0) else None
            if "timezone" in patch and patch["timezone"]:
                data["timezone"] = str(patch["timezone"]).strip()

            recompute_next = False
            if "schedule_type" in patch and patch["schedule_type"] in ("once", "cron"):
                data["schedule_type"] = patch["schedule_type"]
                recompute_next = True
            if "cron_expr" in patch and patch["cron_expr"] is not None:
                if data["schedule_type"] == "cron":
                    parsed = parse_cron(str(patch["cron_expr"]))
                    data["cron_expr"] = str(parsed["expr"])
                    recompute_next = True
            if any(k in patch and patch[k] is not None for k in ("run_at", "delay_minutes", "delay_seconds")):
                data["next_run_at"] = parse_target_time(
                    run_at=patch.get("run_at"),
                    delay_minutes=patch.get("delay_minutes"),
                    delay_seconds=patch.get("delay_seconds"),
                    tz_name=data["timezone"],
                    now_ts=now,
                )
                recompute_next = False
            elif "next_run_at" in patch:
                data["next_run_at"] = patch["next_run_at"]
                recompute_next = False

            if "enabled" in patch and patch["enabled"] is not None:
                new_en = 1 if bool(patch["enabled"]) else 0
                if new_en == 1 and data["enabled"] == 0 and data["schedule_type"] == "cron":
                    recompute_next = True
                data["enabled"] = new_en

            if recompute_next and data["schedule_type"] == "cron" and data["cron_expr"]:
                data["next_run_at"] = next_cron_timestamp(data["cron_expr"], after_ts=now, tz_name=data["timezone"])

            if "run_count" in patch and patch["run_count"] is not None:
                data["run_count"] = int(patch["run_count"])
            if "defer_count" in patch and patch["defer_count"] is not None:
                data["defer_count"] = int(patch["defer_count"])
            if "last_run_at" in patch:
                data["last_run_at"] = patch["last_run_at"]
            if "last_status" in patch and patch["last_status"] is not None:
                data["last_status"] = str(patch["last_status"])
            if "last_error" in patch and patch["last_error"] is not None:
                data["last_error"] = str(patch["last_error"])[:400]

            conn.execute(
                """
                UPDATE schedules SET
                    name = ?, prompt = ?, model_override = ?, schedule_type = ?,
                    cron_expr = ?, timezone = ?, next_run_at = ?, enabled = ?,
                    busy_policy = ?, missed_policy = ?, max_runs = ?,
                    run_count = ?, defer_count = ?, last_run_at = ?,
                    last_status = ?, last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    data["name"], data["prompt"], data["model_override"], data["schedule_type"],
                    data["cron_expr"], data["timezone"], data["next_run_at"], data["enabled"],
                    data["busy_policy"], data["missed_policy"], data["max_runs"],
                    data["run_count"], data["defer_count"], data["last_run_at"],
                    data["last_status"], data["last_error"], now, sid,
                ),
            )
            row = conn.execute("SELECT * FROM schedules WHERE id = ?", (sid,)).fetchone()
        return self._enrich_schedule(dict(row)) if row else None

    def delete_schedule(self, schedule_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id.strip(),))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Run Logs, Daemon Heartbeat, & Pending Trigger Queue
    # ------------------------------------------------------------------
    def record_log(
        self,
        *,
        source_type: str,
        source_id: str,
        conversation_id: str,
        status: str,
        detail: str = "",
        prompt_preview: str = "",
        exit_code: int | None = None,
        now_ts: float | None = None,
    ) -> None:
        now = now_ts if now_ts is not None else time.time()
        sess = self.get_session(conversation_id) or {}
        title = sess.get("title") or conversation_id[:8]
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO run_logs (
                    source_type, source_id, conversation_id, conversation_title,
                    prompt_preview, status, detail, exit_code, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_type, source_id, conversation_id, title,
                    prompt_preview[:160], status, detail[:400], exit_code, now,
                ),
            )
            conn.execute(
                """
                DELETE FROM run_logs
                WHERE id NOT IN (SELECT id FROM run_logs ORDER BY id DESC LIMIT 300)
                """
            )

    def list_logs(self, limit: int = 40, conversation_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if conversation_id and conversation_id.strip():
                rows = conn.execute(
                    "SELECT * FROM run_logs WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
                    (conversation_id.strip(), max(1, min(limit, 200))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM run_logs ORDER BY id DESC LIMIT ?",
                    (max(1, min(limit, 200)),),
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["created_local"] = format_local_time(d.get("created_at"))
            out.append(d)
        return out

    def clear_logs(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM run_logs")
            return int(cur.rowcount)

    def record_heartbeat(
        self,
        worker_id: str = "sidecar:daemon",
        *,
        agentapi_available: bool = False,
        ls_available: bool = False,
        detail: str = "",
        now_ts: float | None = None,
    ) -> None:
        now = now_ts if now_ts is not None else time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO daemon_heartbeat (worker_id, last_beat_ts, agentapi_available, ls_available, detail)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(worker_id) DO UPDATE SET
                    last_beat_ts = excluded.last_beat_ts,
                    agentapi_available = excluded.agentapi_available,
                    ls_available = excluded.ls_available,
                    detail = excluded.detail
                """,
                (worker_id, now, 1 if agentapi_available else 0, 1 if ls_available else 0, detail[:240]),
            )

    def get_daemon_health(self, now_ts: float | None = None) -> dict[str, Any]:
        now = now_ts if now_ts is not None else time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM daemon_heartbeat ORDER BY last_beat_ts DESC LIMIT 1"
            ).fetchone()
        if not row:
            return {
                "active": False,
                "last_beat_age_sec": None,
                "agentapi_available": False,
                "ls_available": False,
                "worker_id": None,
                "detail": "尚未检测到后台 Sidecar 心跳（请确认插件已启用）",
            }
        age = max(0, int(now - float(row["last_beat_ts"])))
        return {
            "active": age <= 45,
            "last_beat_age_sec": age,
            "agentapi_available": bool(row["agentapi_available"]),
            "ls_available": bool(row["ls_available"]),
            "worker_id": row["worker_id"],
            "detail": row["detail"],
        }

    def enqueue_pending_action(self, action_type: str, target_id: str) -> int:
        now = time.time()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO pending_actions (action_type, target_id, created_at) VALUES (?, ?, ?)",
                (action_type.strip(), target_id.strip(), now),
            )
            return int(cur.lastrowid or 0)

    def pop_pending_actions(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM pending_actions ORDER BY id ASC LIMIT ?",
                (max(1, min(limit, 50)),),
            ).fetchall()
            if not rows:
                return []
            ids = [int(r["id"]) for r in rows]
            placeholders = ",".join("?" for _ in ids)
            conn.execute(f"DELETE FROM pending_actions WHERE id IN ({placeholders})", ids)
        return [dict(r) for r in rows]
