"""Quota exhaustion error classifier & reset-time extractor.

Recognizes Antigravity 5-hour rolling quota exhaustion, HTTP 429 / RESOURCE_EXHAUSTED,
and model usage-limit messages, extracting explicit reset timestamps or durations when present.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.cron_utils import format_local_time, parse_relative_duration_seconds, parse_target_time, resolve_tz

# Strong signals of 5h quota / rate-limit exhaustion
_QUOTA_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"RESOURCE_EXHAUSTED", re.IGNORECASE),
    re.compile(r"ResourceExhausted", re.IGNORECASE),
    re.compile(r"\bHTTP\s*429\b", re.IGNORECASE),
    re.compile(r"\bcode\s*[:=]?\s*429\b", re.IGNORECASE),
    re.compile(r'"error_code"\s*:\s*429', re.IGNORECASE),
    re.compile(r"exhausted\s+your\s+capacity", re.IGNORECASE),
    re.compile(r"quota\s+(?:will\s+)?reset", re.IGNORECASE),
    re.compile(r"quota\s+(?:has\s+been\s+)?(?:exceeded|exhausted)", re.IGNORECASE),
    re.compile(r"resource\s+has\s+been\s+exhausted", re.IGNORECASE),
    re.compile(r"5[\s-]?hour\s+(?:quota|limit|usage)", re.IGNORECASE),
    re.compile(r"hit\s+your\s+usage\s+limit", re.IGNORECASE),
    re.compile(r"usage\s+limit\s+(?:reached|exceeded|exhausted)", re.IGNORECASE),
    re.compile(r"rate\s+limit\s+(?:reached|exceeded)", re.IGNORECASE),
    re.compile(r"too\s+many\s+requests", re.IGNORECASE),
    re.compile(r"额度(?:已)?(?:耗尽|用完|上限)", re.IGNORECASE),
]

# Optional transient 503 / capacity overload signals (disabled by default)
_CAPACITY_503_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bHTTP\s*503\b", re.IGNORECASE),
    re.compile(r"\bUNAVAILABLE\b.*capacity", re.IGNORECASE),
    re.compile(r"No\s+capacity\s+available", re.IGNORECASE),
]

# Patterns for relative reset duration: "reset after 3h12m4s", "in 2 hours 15 minutes", "after 45m"
_REL_RESET_RE = re.compile(
    r"(?:reset(?:s)?|try\s+again|available|retry|recover|恢复|重试)\s*(?:after|in|将?在)?\s*"
    r"((?:\d+(?:\.\d+)?\s*(?:hours?|hrs?|hr|h|小时|minutes?|mins?|min|m|分钟|seconds?|secs?|sec|s|秒)\s*(?:,|and|和)?\s*){1,3})",
    re.IGNORECASE,
)

_DURATION_PART_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|hr|h|小时|minutes?|mins?|min|m|分钟|seconds?|secs?|sec|s|秒)",
    re.IGNORECASE,
)

# ISO-8601 timestamp near reset/retry keywords
_ISO_RESET_RE = re.compile(
    r"(?:reset(?:s)?|try\s+again|until|at|after|resetTime|reset_time)[^\d]{0,24}"
    r"(\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)",
    re.IGNORECASE,
)

# Clock time with AM/PM: "try again at 1:40 PM", "resets at 03:21 AM"
_AMPM_RESET_RE = re.compile(
    r"(?:reset(?:s)?|try\s+again|available|resume|until|恢复)\s*(?:at|by|around|于|在)?\s*"
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)(?:\s*([A-Z]{2,5}|UTC[+-]\d{1,2}))?",
    re.IGNORECASE,
)

# 24-hour clock time: "try again at 14:30", "将在 06:33 恢复"
_H24_RESET_RE = re.compile(
    r"(?:reset(?:s)?|try\s+again|available|resume|until|恢复|刷新|重置|在)\s*(?:at|by|around|于)?\s*"
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*(UTC|GMT))?",
    re.IGNORECASE,
)

# Standalone remaining percentage hint: "剩余 3%", "5h限额只有3%", "3% left", "3% remaining"
_REMAINING_PCT_RE = re.compile(
    r"(?:(?:剩余|还有|只有|仅剩|剩|left|remaining|quota|限额|额度)[^\d%]{0,8}(\d{1,3}(?:\.\d+)?)\s*%"
    r"|(\d{1,3}(?:\.\d+)?)\s*%\s*(?:left|remaining|剩余|可用))",
    re.IGNORECASE,
)

# Standalone clock time anywhere in a short user-pasted quota snippet (e.g. "04:20 重置", "1:40 PM")
_LOOSE_AMPM_RE = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)\b", re.IGNORECASE)
_LOOSE_H24_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?\b")
_LOOSE_ZH_REL_RE = re.compile(
    r"((?:\d+(?:\.\d+)?\s*(?:小时|时|hours?|hrs?|hr|h|分钟|分|minutes?|mins?|min|m|秒钟|秒|seconds?|secs?|s)\s*(?:零|又|,|and|和)?\s*){1,3})\s*(?:后|之后|later)?",
    re.IGNORECASE,
)


@dataclass
class QuotaDetection:
    is_quota_error: bool
    category: str  # "quota_5h" | "capacity_503" | "none"
    reason: str
    reset_at_ts: float | None
    reset_source: str  # "parsed_relative" | "parsed_iso" | "parsed_clock" | "none"
    error_excerpt: str


def _parse_duration_chunk(chunk: str) -> float | None:
    total = 0.0
    matched = False
    for m in _DURATION_PART_RE.finditer(chunk):
        matched = True
        val = float(m.group(1))
        unit = m.group(2).lower()
        if unit in ("h", "hr", "hrs", "hour", "hours", "小时"):
            total += val * 3600.0
        elif unit in ("m", "min", "mins", "minute", "minutes", "分钟"):
            total += val * 60.0
        else:
            total += val
    # Guard against absurd durations (> 14 days) or 0
    if not matched or total <= 0 or total > 14 * 86400:
        return None
    return total


def extract_reset_timestamp(
    text: str,
    *,
    now_ts: float | None = None,
    tz_name: str | None = None,
) -> tuple[float | None, str]:
    """Extract an explicit quota reset timestamp from an error string if available."""
    if not text:
        return None, "none"
    now = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()
    tz = resolve_tz(tz_name)
    now_dt = datetime.fromtimestamp(now, tz=tz)

    # 1) Relative duration: "Your quota will reset after 3h12m4s"
    m_rel = _REL_RESET_RE.search(text)
    if m_rel:
        secs = _parse_duration_chunk(m_rel.group(1))
        if secs is not None:
            return now + secs, "parsed_relative"

    # 2) ISO-8601 timestamp
    m_iso = _ISO_RESET_RE.search(text)
    if m_iso:
        raw_iso = m_iso.group(1).strip().replace(" ", "T")
        if raw_iso.endswith("Z"):
            raw_iso = raw_iso[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw_iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz)
            ts = dt.timestamp()
            if ts > now - 300 and ts < now + 14 * 86400:
                return max(ts, now + 30.0), "parsed_iso"
        except ValueError:
            pass

    # 3) 12-hour AM/PM clock time: "try again at 1:40 PM"
    m_ampm = _AMPM_RESET_RE.search(text)
    if m_ampm:
        hh = int(m_ampm.group(1))
        mm = int(m_ampm.group(2))
        ss = int(m_ampm.group(3) or "0")
        mer = m_ampm.group(4).upper()
        tz_hint = (m_ampm.group(5) or "").upper()
        if 1 <= hh <= 12 and 0 <= mm <= 59 and 0 <= ss <= 59:
            if hh == 12:
                hh = 0 if mer == "AM" else 12
            elif mer == "PM":
                hh += 12
            use_tz = timezone.utc if tz_hint in ("UTC", "GMT") else tz
            ref_dt = datetime.fromtimestamp(now, tz=use_tz)
            cand = ref_dt.replace(hour=hh, minute=mm, second=ss, microsecond=0)
            if cand.timestamp() <= now - 120:
                cand += timedelta(days=1)
            return cand.timestamp(), "parsed_clock"

    # 4) 24-hour clock time: "resets at 14:30"
    m_24 = _H24_RESET_RE.search(text)
    if m_24:
        hh = int(m_24.group(1))
        mm = int(m_24.group(2))
        ss = int(m_24.group(3) or "0")
        tz_hint = (m_24.group(4) or "").upper()
        if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
            use_tz = timezone.utc if tz_hint in ("UTC", "GMT") else tz
            ref_dt = datetime.fromtimestamp(now, tz=use_tz)
            cand = ref_dt.replace(hour=hh, minute=mm, second=ss, microsecond=0)
            if cand.timestamp() <= now - 120:
                cand += timedelta(days=1)
            return cand.timestamp(), "parsed_clock"

    return None, "none"


def parse_quota_hint(
    text: str,
    *,
    buffer_sec: int = 180,
    now_ts: float | None = None,
    tz_name: str | None = None,
) -> dict[str, Any]:
    """Parse a user-pasted or system quota snippet (e.g. '剩余 3%，将于 04:20 刷新' or '2小时15分钟后').

    Returns:
      - ok: bool (True if a valid reset timestamp was extracted)
      - remaining_pct: float | None
      - reset_at_ts: float | None
      - reset_at_local: str
      - recommended_resume_ts: float | None  (reset_at_ts + buffer_sec, default +3 min)
      - recommended_resume_local: str
      - buffer_sec: int
      - reset_source: str
    """
    now = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()
    tz = resolve_tz(tz_name)
    raw = str(text or "").strip()

    remaining_pct: float | None = None
    m_pct = _REMAINING_PCT_RE.search(raw)
    if m_pct:
        val_str = m_pct.group(1) or m_pct.group(2)
        try:
            v = float(val_str)
            if 0.0 <= v <= 100.0:
                remaining_pct = v
        except Exception:
            pass

    reset_ts, reset_src = extract_reset_timestamp(raw, now_ts=now, tz_name=tz_name)

    # Fallback 1: Direct target-time syntax ("04:20", "+2h", "2小时15分钟后", "2026-12-29 04:20", "1:40 PM")
    if reset_ts is None and raw:
        try:
            reset_ts = parse_target_time(run_at=raw, tz_name=tz_name, now_ts=now)
            reset_src = "direct_input"
        except Exception:
            pass

    # Fallback 2: Loose relative duration inside a sentence ("剩余3%，2小时15分钟后刷新")
    if reset_ts is None and raw:
        for m_rel in _LOOSE_ZH_REL_RE.finditer(raw):
            chunk = m_rel.group(1).strip()
            secs = _parse_duration_chunk(chunk)
            if secs is not None and secs >= 60:
                # Avoid mistaking "5h限额" / "5小时限额" for a reset countdown when followed by 限额/额度
                after = raw[m_rel.end() : m_rel.end() + 8]
                if re.match(r"^\s*(?:限额|额度|quota|limit|window)", after, re.IGNORECASE):
                    continue
                reset_ts = now + secs
                reset_src = "parsed_relative"
                break

    # Fallback 3: Loose AM/PM or 24h clock time anywhere in snippet ("3% · 04:20 重置")
    if reset_ts is None and raw:
        m_ap = _LOOSE_AMPM_RE.search(raw)
        if m_ap:
            try:
                reset_ts = parse_target_time(run_at=m_ap.group(0), tz_name=tz_name, now_ts=now)
                reset_src = "parsed_clock"
            except Exception:
                pass
    if reset_ts is None and raw:
        m_24 = _LOOSE_H24_RE.search(raw)
        if m_24:
            try:
                reset_ts = parse_target_time(run_at=m_24.group(0), tz_name=tz_name, now_ts=now)
                reset_src = "parsed_clock"
            except Exception:
                pass

    buf = max(0, int(buffer_sec))
    rec_ts = (reset_ts + buf) if reset_ts is not None else None
    return {
        "ok": reset_ts is not None,
        "remaining_pct": remaining_pct,
        "reset_at_ts": reset_ts,
        "reset_at_local": format_local_time(reset_ts, tz_name) if reset_ts else "",
        "recommended_resume_ts": rec_ts,
        "recommended_resume_local": format_local_time(rec_ts, tz_name) if rec_ts else "",
        "buffer_sec": buf,
        "reset_source": reset_src,
        "raw_text": raw[:160],
    }


def detect_quota_exhaustion(
    error_text: str,
    *,
    extra_text: str = "",
    include_503: bool = False,
    now_ts: float | None = None,
    tz_name: str | None = None,
) -> QuotaDetection:
    """Classify whether `error_text` (+ optional transcript tail) indicates quota exhaustion."""
    combined = "\n".join(p.strip() for p in (error_text, extra_text) if p and p.strip())
    if not combined:
        return QuotaDetection(False, "none", "", None, "none", "")

    for pat in _QUOTA_PATTERNS:
        m = pat.search(combined)
        if m:
            reset_ts, reset_src = extract_reset_timestamp(combined, now_ts=now_ts, tz_name=tz_name)
            excerpt = combined[:320].replace("\n", " ")
            return QuotaDetection(
                is_quota_error=True,
                category="quota_5h",
                reason=f"matched:{m.group(0)}",
                reset_at_ts=reset_ts,
                reset_source=reset_src,
                error_excerpt=excerpt,
            )

    if include_503:
        for pat in _CAPACITY_503_PATTERNS:
            m = pat.search(combined)
            if m:
                excerpt = combined[:320].replace("\n", " ")
                return QuotaDetection(
                    is_quota_error=True,
                    category="capacity_503",
                    reason=f"matched:{m.group(0)}",
                    reset_at_ts=None,
                    reset_source="none",
                    error_excerpt=excerpt,
                )

    return QuotaDetection(False, "none", "", None, "none", combined[:240].replace("\n", " "))


def inspect_transcript_tail(
    transcript_path: str | Path | None,
    *,
    tail_lines: int = 12,
    include_503: bool = False,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Read the last `tail_lines` of an Antigravity transcript.jsonl to detect terminal quota errors.

    Returns a dict with:
      - last_step_index: int
      - last_step_type: str
      - last_error_step_index: int | None
      - last_error_text: str
      - last_error_created_at: str
      - has_activity_after_error: bool
      - detection: QuotaDetection
    """
    result: dict[str, Any] = {
        "exists": False,
        "last_step_index": -1,
        "last_step_type": "",
        "last_error_step_index": None,
        "last_error_text": "",
        "last_error_created_at": "",
        "has_activity_after_error": False,
        "detection": QuotaDetection(False, "none", "", None, "none", ""),
    }
    if not transcript_path:
        return result
    p = Path(transcript_path)
    if not p.is_file():
        return result
    result["exists"] = True

    try:
        # Efficiently read last ~64KB without loading multi-MB transcripts
        size = p.stat().st_size
        with p.open("rb") as fh:
            if size > 65536:
                fh.seek(size - 65536)
                fh.readline()  # discard partial line
            raw_lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except Exception:
        return result

    records: list[dict[str, Any]] = []
    for line in raw_lines[-tail_lines:]:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                records.append(obj)
        except Exception:
            continue

    if not records:
        return result

    last_rec = records[-1]
    result["last_step_index"] = int(last_rec.get("step_index") or -1)
    result["last_step_type"] = str(last_rec.get("type") or "")

    # Walk backwards to find the most recent ERROR_MESSAGE step
    last_err_idx_in_list: int | None = None
    for idx in range(len(records) - 1, -1, -1):
        rec = records[idx]
        rec_type = str(rec.get("type") or "")
        err_field = str(rec.get("error") or "")
        if rec_type == "ERROR_MESSAGE" or (err_field and str(rec.get("status") or "").upper() == "ERROR"):
            last_err_idx_in_list = idx
            result["last_error_step_index"] = int(rec.get("step_index") or -1)
            result["last_error_text"] = err_field or str(rec.get("content") or "")
            result["last_error_created_at"] = str(rec.get("created_at") or "")
            break

    if last_err_idx_in_list is not None:
        # Check if any real progress (PLANNER_RESPONSE or USER_INPUT) occurred AFTER that error
        after_recs = records[last_err_idx_in_list + 1 :]
        progressed = any(
            str(r.get("type") or "") in ("PLANNER_RESPONSE", "USER_INPUT")
            and str(r.get("status") or "").upper() == "DONE"
            for r in after_recs
        )
        result["has_activity_after_error"] = progressed
        if not progressed:
            result["detection"] = detect_quota_exhaustion(
                result["last_error_text"],
                include_503=include_503,
                now_ts=now_ts,
            )

    return result
