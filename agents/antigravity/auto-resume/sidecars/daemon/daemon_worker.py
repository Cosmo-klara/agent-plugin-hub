"""Single-tick background worker executed by the Auto-Resume Sidecar daemon."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

SIDECAR_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SIDECAR_DIR.parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.dispatcher import SchedulerEngine  # noqa: E402
from core.store import AutoResumeStore  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Auto-Resume Sidecar Scheduler Worker")
    parser.add_argument("--data-dir", default=None, help="Persistent plugin data directory")
    parser.add_argument("--interval", type=float, default=10.0, help="Loop interval in seconds")
    parser.add_argument("--once", action="store_true", help="Run one full tick and exit")
    parser.add_argument("--fast-triggers", action="store_true", help="Process only queued manual triggers and exit")
    args = parser.parse_args()

    store = AutoResumeStore(data_dir=args.data_dir)
    engine = SchedulerEngine(store)

    if args.fast_triggers:
        handled = engine.process_pending_actions()
        sys.stdout.write(json.dumps({"pending_handled": handled}, ensure_ascii=False) + "\n")
        return

    if args.once:
        res = engine.tick()
        sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
        return

    while True:
        try:
            engine.tick()
        except Exception:
            pass
        time.sleep(max(3.0, args.interval))


if __name__ == "__main__":
    main()
