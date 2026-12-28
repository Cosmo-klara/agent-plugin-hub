"""Pure-stdlib 5-field Cron parser & flexible timestamp parser.

Supports standard 5-field cron syntax:
  minute (0-59) hour (0-23) day-of-month (1-31) month (1-12) day-of-week (0-6, 0/7=Sun)
Supports wildcards (*), steps (*/n, a-b/n), ranges (a-b), lists (a,b,c),
month names (JAN-DEC), weekday names (SUN-SAT), and common @macros (@hourly, @daily, @weekly).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Iterable

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]

MONTH_NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

DOW_NAMES = {
    "sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6,
}

CRON_MACROS = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
}


def get_local_tz():
    return datetime.now().astimezone().tzinfo or timezone.utc


def resolve_tz(tz_name: str | None):
    if not tz_name or tz_name.strip().lower() in ("local", "system", "auto"):
        return get_local_tz()
    cleaned = tz_name.strip()
    if cleaned.upper() in ("UTC", "Z"):
        return timezone.utc
    if ZoneInfo is not None:
        try:
            return ZoneInfo(cleaned)
        except Exception:
            pass
    # Fallback fixed offset like +08:00 / -05:00 / UTC+8
    m = re.match(r"^(?:UTC|GMT)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$", cleaned, re.IGNORECASE)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hh = int(m.group(2))
        mm = int(m.group(3) or "0")
        return timezone(timedelta(hours=sign * hh, minutes=sign * mm))
    return get_local_tz()


def _replace_names(token: str, mapping: dict[str, int]) -> str:
    def _sub(match: re.Match[str]) -> str:
        key = match.group(0).lower()
        return str(mapping.get(key, match.group(0)))
    return re.sub(r"[A-Za-z]{3}", _sub, token)


def _parse_field(
    expr: str,
    min_val: int,
    max_val: int,
    *,
    is_dow: bool = False,
    names: dict[str, int] | None = None,
) -> tuple[set[int], bool]:
    raw = expr.strip()
    if not raw:
        raise ValueError("Empty cron field")
    if names:
        raw = _replace_names(raw, names)
    is_wildcard = raw in ("*", "?")
    if raw == "?":
        raw = "*"

    values: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Empty segment in cron field: {expr!r}")
        step = 1
        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2 or not pieces[1].isdigit():
                raise ValueError(f"Invalid step in cron field: {part!r}")
            step = int(pieces[1])
            if step <= 0:
                raise ValueError(f"Step must be > 0 in cron field: {part!r}")
            base = pieces[0]
        else:
            base = part

        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            bounds = base.split("-")
            if len(bounds) != 2 or not bounds[0].isdigit() or not bounds[1].isdigit():
                raise ValueError(f"Invalid range in cron field: {part!r}")
            start, end = int(bounds[0]), int(bounds[1])
            if is_dow and end == 7:
                # 5-7 means Fri, Sat, Sun (5, 6, 0)
                for v in range(start, 7, step):
                    if min_val <= v <= 6:
                        values.add(v)
                if (7 - start) % step == 0:
                    values.add(0)
                continue
        else:
            if not base.isdigit():
                raise ValueError(f"Invalid value in cron field: {part!r}")
            val = int(base)
            if is_dow and val == 7:
                val = 0
            if "/" in part:
                start, end = val, max_val
            else:
                if val < min_val or val > max_val:
                    raise ValueError(f"Value {val} out of range [{min_val}, {max_val}]")
                values.add(val)
                continue

        if is_dow:
            if start == 7:
                start = 0
            if end == 7:
                end = 6
        if start < min_val or end > max_val or start > end:
            raise ValueError(f"Range {start}-{end} out of bounds [{min_val}, {max_val}]")
        for v in range(start, end + 1, step):
            values.add(0 if (is_dow and v == 7) else v)

    if not values:
        raise ValueError(f"Cron field matched no values: {expr!r}")
    return values, is_wildcard


def parse_cron(expr: str) -> dict[str, object]:
    """Validate and parse a 5-field cron expression (optionally prefixed with CRON_TZ=...)."""
    cleaned = expr.strip()
    tz_override: str | None = None
    if cleaned.startswith(("CRON_TZ=", "TZ=")):
        first, _, rest = cleaned.partition(" ")
        tz_override = first.split("=", 1)[1].strip()
        cleaned = rest.strip()
    if cleaned.lower() in CRON_MACROS:
        cleaned = CRON_MACROS[cleaned.lower()]

    fields = cleaned.split()
    if len(fields) != 5:
        raise ValueError(f"Expected 5 cron fields (min hour dom month dow), got {len(fields)}: {expr!r}")

    minutes, _ = _parse_field(fields[0], 0, 59)
    hours, _ = _parse_field(fields[1], 0, 23)
    doms, dom_wild = _parse_field(fields[2], 1, 31)
    months, _ = _parse_field(fields[3], 1, 12, names=MONTH_NAMES)
    dows, dow_wild = _parse_field(fields[4], 0, 6, is_dow=True, names=DOW_NAMES)

    return {
        "expr": cleaned,
        "tz_override": tz_override,
        "minutes": sorted(minutes),
        "hours": sorted(hours),
        "doms": doms,
        "dom_wild": dom_wild,
        "months": months,
        "dows": dows,
        "dow_wild": dow_wild,
    }


def _day_matches(dt: datetime, parsed: dict[str, object]) -> bool:
    # Python weekday(): Mon=0..Sun=6 -> Cron dow: Sun=0, Mon=1..Sat=6
    cron_dow = (dt.weekday() + 1) % 7
    dom_match = dt.day in parsed["doms"]  # type: ignore[operator]
    dow_match = cron_dow in parsed["dows"]  # type: ignore[operator]
    dom_wild = bool(parsed["dom_wild"])
    dow_wild = bool(parsed["dow_wild"])
    if dom_wild and dow_wild:
        return True
    if dom_wild:
        return dow_match
    if dow_wild:
        return dom_match
    # Standard Vixie cron semantics: OR when both DOM and DOW are restricted
    return dom_match or dow_match


def next_cron_timestamp(
    expr: str,
    after_ts: float | None = None,
    tz_name: str | None = None,
    max_search_days: int = 366 * 4,
) -> float:
    """Compute next UTC epoch timestamp strictly after `after_ts` matching `expr`."""
    parsed = parse_cron(expr)
    effective_tz = resolve_tz(parsed.get("tz_override") or tz_name)  # type: ignore[arg-type]
    base_dt = datetime.fromtimestamp(after_ts if after_ts is not None else datetime.now(timezone.utc).timestamp(), tz=effective_tz)
    # Advance to next whole minute
    cand = base_dt.replace(second=0, microsecond=0) + timedelta(minutes=1)

    months: set[int] = parsed["months"]  # type: ignore[assignment]
    hours: list[int] = parsed["hours"]  # type: ignore[assignment]
    minutes: list[int] = parsed["minutes"]  # type: ignore[assignment]

    limit_dt = cand + timedelta(days=max_search_days)
    while cand <= limit_dt:
        if cand.month not in months:
            # Jump to 1st of next month 00:00
            if cand.month == 12:
                cand = cand.replace(year=cand.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                cand = cand.replace(month=cand.month + 1, day=1, hour=0, minute=0)
            continue

        if not _day_matches(cand, parsed):
            cand = (cand + timedelta(days=1)).replace(hour=0, minute=0)
            continue

        if cand.hour not in hours:
            next_hours = [h for h in hours if h > cand.hour]
            if next_hours:
                cand = cand.replace(hour=next_hours[0], minute=minutes[0])
            else:
                cand = (cand + timedelta(days=1)).replace(hour=0, minute=0)
            continue

        next_mins = [m for m in minutes if m >= cand.minute]
        if next_mins:
            cand = cand.replace(minute=next_mins[0])
            return cand.timestamp()

        next_hours = [h for h in hours if h > cand.hour]
        if next_hours:
            cand = cand.replace(hour=next_hours[0], minute=minutes[0])
        else:
            cand = (cand + timedelta(days=1)).replace(hour=0, minute=0)

    raise ValueError(f"No matching run time found within {max_search_days} days for cron: {expr!r}")


def parse_target_time(
    *,
    run_at: str | None = None,
    delay_seconds: float | None = None,
    delay_minutes: float | None = None,
    tz_name: str | None = None,
    now_ts: float | None = None,
) -> float:
    """Parse flexible one-shot target time into UTC epoch timestamp.

    Accepts:
      - delay_seconds / delay_minutes
      - run_at as ISO-8601 (`2026-12-29T09:00:00+08:00`, `2026-12-29 09:00`)
      - run_at as clock time (`09:30`, `14:05`, `1:40 PM`) -> next occurrence in target tz
      - run_at as relative shorthand (`+2h`, `+30m`, `+1h30m`, `in 45m`, `2小时后`)
    """
    now = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()
    if delay_seconds is not None and delay_seconds > 0:
        return now + float(delay_seconds)
    if delay_minutes is not None and delay_minutes > 0:
        return now + float(delay_minutes) * 60.0

    if not run_at or not str(run_at).strip():
        raise ValueError("Must provide run_at, delay_minutes, or delay_seconds")

    text = str(run_at).strip()
    tz = resolve_tz(tz_name)
    now_dt = datetime.fromtimestamp(now, tz=tz)

    # Numeric epoch seconds
    if re.fullmatch(r"\d{10}(?:\.\d+)?", text):
        return float(text)

    # Relative shorthand: +2h30m, 45m, 2小时30分后
    rel_sec = parse_relative_duration_seconds(text)
    if rel_sec is not None and rel_sec > 0:
        return now + rel_sec

    # ISO-8601 or "YYYY-MM-DD HH:MM[:SS]"
    iso_cand = text.replace(" ", "T")
    if iso_cand.endswith("Z"):
        iso_cand = iso_cand[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(iso_cand)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.timestamp()
    except ValueError:
        pass

    # Clock time: "HH:MM[:SS]" or "H:MM AM/PM"
    m_ampm = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(?::(\d{2}))?\s*(AM|PM)", text, re.IGNORECASE)
    if m_ampm:
        hh = int(m_ampm.group(1))
        mm = int(m_ampm.group(2) or "0")
        ss = int(m_ampm.group(3) or "0")
        mer = m_ampm.group(4).upper()
        if hh == 12:
            hh = 0 if mer == "AM" else 12
        elif mer == "PM":
            hh += 12
        cand = now_dt.replace(hour=hh, minute=mm, second=ss, microsecond=0)
        if cand.timestamp() <= now:
            cand += timedelta(days=1)
        return cand.timestamp()

    m_24 = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", text)
    if m_24:
        hh, mm, ss = int(m_24.group(1)), int(m_24.group(2)), int(m_24.group(3) or "0")
        if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
            cand = now_dt.replace(hour=hh, minute=mm, second=ss, microsecond=0)
            if cand.timestamp() <= now:
                cand += timedelta(days=1)
            return cand.timestamp()

    raise ValueError(f"Unsupported run_at format: {run_at!r}")


def parse_relative_duration_seconds(text: str) -> float | None:
    """Parse relative durations like '+2h 15m', '3h12m4s', '45 minutes', '2小时30分钟后'."""
    s = text.strip()
    if not s:
        return None
    # Strip optional leading '+' or 'in ' / 'after ' and trailing '后'
    s_clean = re.sub(r"^(?:\+|in\s+|after\s+)", "", s, flags=re.IGNORECASE)
    s_clean = re.sub(r"(?:后|之后|later)$", "", s_clean, flags=re.IGNORECASE).strip()

    pattern = re.compile(
        r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|hr|h|小时|时|minutes?|mins?|min|m|分钟|分|seconds?|secs?|sec|s|秒钟|秒)",
        re.IGNORECASE,
    )
    matches = list(pattern.finditer(s_clean))
    if not matches:
        return None
    # Ensure string consists only of matched duration parts and separators
    reconstructed = pattern.sub("", s_clean)
    reconstructed = re.sub(r"[\s,and和、]+", "", reconstructed, flags=re.IGNORECASE)
    if reconstructed:
        return None

    total = 0.0
    for m in matches:
        val = float(m.group(1))
        unit = m.group(2).lower()
        if unit in ("h", "hr", "hrs", "hour", "hours", "小时", "时"):
            total += val * 3600.0
        elif unit in ("m", "min", "mins", "minute", "minutes", "分钟", "分"):
            total += val * 60.0
        else:
            total += val
    return total if total > 0 else None


def format_local_time(ts: float | None, tz_name: str | None = None) -> str:
    if not ts:
        return ""
    tz = resolve_tz(tz_name)
    return datetime.fromtimestamp(ts, tz=tz).strftime("%Y-%m-%d %H:%M:%S")


def preview_cron_runs(expr: str, count: int = 3, tz_name: str | None = None) -> list[str]:
    out: list[str] = []
    cursor = datetime.now(timezone.utc).timestamp()
    for _ in range(max(1, min(count, 10))):
        nxt = next_cron_timestamp(expr, after_ts=cursor, tz_name=tz_name)
        out.append(format_local_time(nxt, tz_name=tz_name))
        cursor = nxt
    return out
