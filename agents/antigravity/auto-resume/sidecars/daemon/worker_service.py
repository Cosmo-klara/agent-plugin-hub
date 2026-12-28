"""Persistent resident Python worker for Auto-Resume Sidecar.

Eliminates per-tick / per-UI-request Python cold starts on Windows:
  - One long-lived process with warm in-memory transcript stat() cache & LS sync throttle
  - Background scheduler thread: drains manual triggers every 2s & runs full tick every 10s
  - Main thread serves JSON-Lines IPC requests from `main.mjs` in <5ms
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

SIDECAR_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SIDECAR_DIR.parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.dispatcher import SchedulerEngine  # noqa: E402
from core.store import AutoResumeStore  # noqa: E402
from sidecars.daemon.bridge import handle_bridge  # noqa: E402


def _write_json_line(payload: dict[str, Any]) -> None:
    raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="Auto-Resume Resident Sidecar Worker")
    parser.add_argument("--data-dir", default=None, help="Persistent plugin data directory")
    parser.add_argument("--tick-sec", type=float, default=10.0, help="Full scheduler tick interval")
    parser.add_argument("--fast-sec", type=float, default=2.0, help="Pending trigger poll interval")
    parser.add_argument("--no-bg", action="store_true", help="Disable background thread (for tests)")
    args, _ = parser.parse_known_args()

    store = AutoResumeStore(data_dir=args.data_dir)
    engine = SchedulerEngine(store)
    lock = threading.Lock()
    stop_event = threading.Event()

    def _bg_loop() -> None:
        last_full_tick = 0.0
        tick_sec = max(3.0, float(args.tick_sec))
        fast_sec = max(0.5, float(args.fast_sec))
        while not stop_event.is_set():
            now = time.monotonic()
            try:
                if (now - last_full_tick) >= tick_sec:
                    with lock:
                        engine.tick()
                    last_full_tick = time.monotonic()
                else:
                    with lock:
                        engine.process_pending_actions()
            except Exception:
                pass
            stop_event.wait(fast_sec)

    bg_thread: threading.Thread | None = None
    if not args.no_bg:
        bg_thread = threading.Thread(target=_bg_loop, name="auto-resume-scheduler", daemon=True)
        bg_thread.start()

    stdin_buf = sys.stdin.buffer
    while True:
        raw_line = stdin_buf.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        req_id: Any = None
        try:
            req = json.loads(line)
            req_id = req.get("id")
            action = str(req.get("action") or "snapshot")
            req_args = req.get("args") if isinstance(req.get("args"), dict) else {}
            with lock:
                result = handle_bridge(action, req_args, store=store, engine=engine)
            _write_json_line({"id": req_id, "ok": True, "data": result})
        except Exception as exc:
            _write_json_line({"id": req_id, "ok": False, "error": str(exc)})

    stop_event.set()
    if bg_thread is not None:
        bg_thread.join(timeout=1.0)


if __name__ == "__main__":
    main()
