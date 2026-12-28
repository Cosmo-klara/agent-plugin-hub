"""Comprehensive test suite for Antigravity Auto-Resume plugin."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.cron_utils import (
    next_cron_timestamp,
    parse_cron,
    parse_relative_duration_seconds,
    parse_target_time,
)
from core.dispatcher import SchedulerEngine
from core.quota_parser import detect_quota_exhaustion, extract_reset_timestamp, inspect_transcript_tail
from core.store import AutoResumeStore
from scripts.hook_runner import process_hook
from server.mcp_server import dispatch_request
from sidecars.daemon.bridge import handle_bridge


class TestCronUtils(unittest.TestCase):
    def test_parse_cron_valid_and_next(self) -> None:
        base = datetime(2026, 12, 29, 8, 30, 0, tzinfo=timezone.utc).timestamp()
        nxt = next_cron_timestamp("0 9 * * *", after_ts=base, tz_name="UTC")
        dt = datetime.fromtimestamp(nxt, tz=timezone.utc)
        self.assertEqual((dt.year, dt.month, dt.day, dt.hour, dt.minute), (2026, 12, 29, 9, 0))

        # Step expression */15
        nxt2 = next_cron_timestamp("*/15 * * * *", after_ts=base, tz_name="UTC")
        dt2 = datetime.fromtimestamp(nxt2, tz=timezone.utc)
        self.assertEqual((dt2.hour, dt2.minute), (8, 45))

        # Weekday names MON-FRI (2026-12-29 is Tuesday)
        parsed = parse_cron("30 10 * * MON-FRI")
        self.assertEqual(parsed["dows"], {1, 2, 3, 4, 5})

        # Macro
        parsed_daily = parse_cron("@daily")
        self.assertEqual(parsed_daily["expr"], "0 0 * * *")

    def test_parse_cron_invalid(self) -> None:
        with self.assertRaises(ValueError):
            parse_cron("0 9 * *")
        with self.assertRaises(ValueError):
            parse_cron("99 9 * * *")

    def test_parse_target_time_variants(self) -> None:
        now = datetime(2026, 12, 29, 10, 0, 0, tzinfo=timezone.utc).timestamp()
        self.assertAlmostEqual(parse_target_time(delay_minutes=30, now_ts=now), now + 1800, places=2)
        self.assertAlmostEqual(parse_target_time(run_at="+2h15m", now_ts=now), now + 8100, places=2)
        self.assertAlmostEqual(parse_target_time(run_at="2小时30分钟后", now_ts=now), now + 9000, places=2)

        # Clock time later today
        ts_pm = parse_target_time(run_at="1:40 PM", tz_name="UTC", now_ts=now)
        dt_pm = datetime.fromtimestamp(ts_pm, tz=timezone.utc)
        self.assertEqual((dt_pm.day, dt_pm.hour, dt_pm.minute), (29, 13, 40))

        # Clock time earlier today -> rolls to tomorrow
        ts_early = parse_target_time(run_at="08:00", tz_name="UTC", now_ts=now)
        dt_early = datetime.fromtimestamp(ts_early, tz=timezone.utc)
        self.assertEqual((dt_early.day, dt_early.hour, dt_early.minute), (30, 8, 0))

    def test_relative_duration_parser(self) -> None:
        self.assertEqual(parse_relative_duration_seconds("3h12m4s"), 3 * 3600 + 12 * 60 + 4)
        self.assertIsNone(parse_relative_duration_seconds("not a duration"))


class TestQuotaParser(unittest.TestCase):
    def test_detect_429_without_reset_time(self) -> None:
        err = "transport error (ResourceExhausted, HTTP 429): Resource has been exhausted (e.g. check quota)."
        det = detect_quota_exhaustion(err)
        self.assertTrue(det.is_quota_error)
        self.assertEqual(det.category, "quota_5h")
        self.assertIsNone(det.reset_at_ts)

    def test_detect_relative_reset_time(self) -> None:
        now = 1_800_000_000.0
        err = "HTTP 429: You have exhausted your capacity on this model. Your quota will reset after 2h15m10s."
        det = detect_quota_exhaustion(err, now_ts=now)
        self.assertTrue(det.is_quota_error)
        self.assertEqual(det.reset_source, "parsed_relative")
        self.assertAlmostEqual(det.reset_at_ts or 0.0, now + 2 * 3600 + 15 * 60 + 10, places=1)

    def test_detect_ampm_clock_reset_time(self) -> None:
        now = datetime(2026, 12, 29, 12, 16, 0, tzinfo=timezone.utc).timestamp()
        err = "You've hit your usage limit, try again at 1:40 PM UTC"
        ts, src = extract_reset_timestamp(err, now_ts=now, tz_name="UTC")
        self.assertEqual(src, "parsed_clock")
        dt = datetime.fromtimestamp(ts or 0, tz=timezone.utc)
        self.assertEqual((dt.day, dt.hour, dt.minute), (29, 13, 40))

    def test_503_excluded_by_default_and_optional(self) -> None:
        err = "UNAVAILABLE (code 503): No capacity available for model gemini-4-neon-high"
        self.assertFalse(detect_quota_exhaustion(err, include_503=False).is_quota_error)
        det = detect_quota_exhaustion(err, include_503=True)
        self.assertTrue(det.is_quota_error)
        self.assertEqual(det.category, "capacity_503")

    def test_transcript_tail_inspector(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tr = Path(td) / "transcript.jsonl"
            lines = [
                json.dumps({"step_index": 1, "type": "USER_INPUT", "status": "DONE", "content": "run tests"}),
                json.dumps({
                    "step_index": 2,
                    "type": "ERROR_MESSAGE",
                    "status": "DONE",
                    "error": "RESOURCE_EXHAUSTED (code 429): Your quota will reset after 1h30m",
                }),
            ]
            tr.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tail = inspect_transcript_tail(tr)
            self.assertTrue(tail["exists"])
            self.assertFalse(tail["has_activity_after_error"])
            self.assertEqual(tail["last_error_step_index"], 2)
            self.assertTrue(tail["detection"].is_quota_error)

            # Append a subsequent completed planner response -> should mark progressed
            with tr.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE"}) + "\n")
            tail2 = inspect_transcript_tail(tr)
            self.assertTrue(tail2["has_activity_after_error"])
            self.assertFalse(tail2["detection"].is_quota_error)

    def test_parse_quota_hint_plus_3min(self) -> None:
        from core.quota_parser import parse_quota_hint

        now = datetime(2026, 12, 29, 1, 0, 0, tzinfo=timezone.utc).timestamp()
        h1 = parse_quota_hint("5h限额只有3%，将于 04:20 刷新", buffer_sec=180, now_ts=now, tz_name="UTC")
        self.assertTrue(h1["ok"])
        self.assertEqual(h1["remaining_pct"], 3.0)
        dt_rec = datetime.fromtimestamp(h1["recommended_resume_ts"], tz=timezone.utc)
        self.assertEqual((dt_rec.hour, dt_rec.minute), (4, 23))

        h2 = parse_quota_hint("剩余 3%，2小时15分钟后刷新", buffer_sec=180, now_ts=now, tz_name="UTC")
        self.assertTrue(h2["ok"])
        self.assertEqual(h2["remaining_pct"], 3.0)
        self.assertAlmostEqual(h2["recommended_resume_ts"], now + (2 * 3600 + 18 * 60), places=1)


class TestHooksStoreAndDispatcher(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.store = AutoResumeStore(data_dir=self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_hook_lifecycle_quota_and_recovery(self) -> None:
        cid = "conv-quota-001"
        process_hook(
            {"hookEventName": "SessionStart", "conversationId": cid, "modelName": "gemini-4-neon-high"},
            data_dir=self.data_dir,
        )
        # Stop with 429 error -> auto-enqueued
        out = process_hook(
            {
                "hookEventName": "Stop",
                "conversationId": cid,
                "terminationReason": "ERROR",
                "error": "HTTP 429 RESOURCE_EXHAUSTED: quota will reset after 2h",
            },
            data_dir=self.data_dir,
        )
        self.assertEqual(out.get("decision"), "allow")
        queue = self.store.list_quota_resumes()
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["conversation_id"], cid)
        self.assertEqual(queue[0]["reset_source"], "parsed_relative")

        # Stop with NO_TOOL_CALL -> auto-recovered
        process_hook(
            {"hookEventName": "Stop", "conversationId": cid, "terminationReason": "NO_TOOL_CALL"},
            data_dir=self.data_dir,
        )
        self.assertEqual(len(self.store.list_quota_resumes(include_history=False)), 0)
        hist = self.store.list_quota_resumes(include_history=True)
        self.assertEqual(hist[0]["status"], "recovered")

    def test_user_cancel_clears_quota_queue(self) -> None:
        cid = "conv-cancel-002"
        self.store.enqueue_quota_resume(cid, error_excerpt="HTTP 429", force=True)
        self.assertEqual(len(self.store.list_quota_resumes()), 1)
        process_hook(
            {"hookEventName": "Stop", "conversationId": cid, "terminationReason": "USER_CANCELED"},
            data_dir=self.data_dir,
        )
        self.assertEqual(len(self.store.list_quota_resumes()), 0)

    def test_policy_modes_and_session_override(self) -> None:
        cid = "conv-pol-003"
        self.store.upsert_session(cid)
        self.assertTrue(self.store.is_auto_resume_effective(cid)[0])

        self.store.set_session_policy(cid, auto_resume_policy="disabled")
        self.assertFalse(self.store.is_auto_resume_effective(cid)[0])

        self.store.update_settings({"global_mode": "allowlist_only"})
        self.store.set_session_policy(cid, auto_resume_policy="inherit")
        self.assertFalse(self.store.is_auto_resume_effective(cid)[0])
        self.store.set_session_policy(cid, auto_resume_policy="enabled")
        self.assertTrue(self.store.is_auto_resume_effective(cid)[0])

    def test_dispatcher_quota_and_schedules_with_busy_guard(self) -> None:
        cid = "conv-sched-004"
        self.store.upsert_session(cid, title="Experiment Run", run_state="RUN_STATE_RUNNING")

        sent: list[tuple[str, str, str]] = []

        def fake_send(conv_id: str, prompt: str, model: str) -> dict:
            sent.append((conv_id, prompt, model))
            return {"ok": True, "exit_code": 0, "stdout": "sent", "stderr": "", "used_as_user": True}

        engine = SchedulerEngine(self.store, send_fn=fake_send)
        now = time.time()

        # Create a one-shot schedule due immediately while conversation is RUNNING
        s1 = self.store.create_schedule(
            conversation_id=cid,
            prompt="Check experiment metrics",
            schedule_type="once",
            delay_seconds=1,
            busy_policy="wait_idle",
            now_ts=now - 5,
        )
        fired = engine.process_due_schedules(now_ts=now)
        self.assertEqual(fired, 0)
        self.assertEqual(len(sent), 0)
        s1_after = self.store.get_schedule(s1["id"])
        self.assertEqual(s1_after["last_status"], "deferred_busy")
        self.assertEqual(s1_after["defer_count"], 1)

        # Now conversation becomes IDLE and deferred time arrives -> dispatches!
        self.store.upsert_session(cid, run_state="RUN_STATE_IDLE")
        fired2 = engine.process_due_schedules(now_ts=now + 60)
        self.assertEqual(fired2, 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], cid)
        self.assertEqual(sent[0][1], "Check experiment metrics")
        s1_done = self.store.get_schedule(s1["id"])
        self.assertFalse(s1_done["enabled"])
        self.assertEqual(s1_done["run_count"], 1)

        # Cron schedule with max_runs=2
        c1 = self.store.create_schedule(
            conversation_id=cid,
            prompt="Hourly status check",
            schedule_type="cron",
            cron_expr="0 * * * *",
            max_runs=2,
            now_ts=now,
        )
        due_t1 = float(c1["next_run_at"]) + 1
        self.assertEqual(engine.process_due_schedules(now_ts=due_t1), 1)
        c1_mid = self.store.get_schedule(c1["id"])
        self.assertTrue(c1_mid["enabled"])
        self.assertEqual(c1_mid["run_count"], 1)

        due_t2 = float(c1_mid["next_run_at"]) + 1
        self.assertEqual(engine.process_due_schedules(now_ts=due_t2), 1)
        c1_end = self.store.get_schedule(c1["id"])
        self.assertFalse(c1_end["enabled"])
        self.assertEqual(c1_end["run_count"], 2)

    def test_mcp_server_and_ui_bridge_roundtrip(self) -> None:
        cid = "conv-mcp-005"
        self.store.upsert_session(cid, title="MCP Test Session")

        init_resp = dispatch_request(self.store, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "auto-resume-scheduler")

        tools_resp = dispatch_request(self.store, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
        self.assertIn("schedule_resume", tool_names)
        self.assertIn("manage_quota_resume", tool_names)

        # Create schedule via MCP tool with _meta injected conversationId
        call_resp = dispatch_request(
            self.store,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "schedule_resume",
                    "arguments": {"prompt": "Resume analysis", "delay_minutes": 45},
                    "_meta": {"conversationId": cid},
                },
            },
        )
        self.assertFalse(call_resp["result"].get("isError", False))
        sched_id = call_resp["result"]["structuredContent"]["schedule"]["id"]

        # Read UI resource
        res_resp = dispatch_request(
            self.store,
            {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "ui://auto-resume/dashboard.html"}},
        )
        self.assertIn("Auto Resume", res_resp["result"]["contents"][0]["text"])

        # Bridge snapshot (isolated from live host LS)
        from core.dispatcher import ConversationServiceClient

        offline_eng = SchedulerEngine(self.store, ls_client=ConversationServiceClient(ls_address="", csrf_token=""))
        snap = handle_bridge("snapshot", {"conversation_id": cid}, store=self.store, engine=offline_eng)
        self.assertEqual(snap["conversation_id"], cid)
        self.assertEqual(len(snap["schedules"]), 1)
        self.assertEqual(snap["schedules"][0]["id"], sched_id)

        # Verify auto_resume_ui uses ONLY global left-sidebar entrypoint (no duplicate aux_pane!)
        ui_tool = next(t for t in tools_resp["result"]["tools"] if t["name"] == "auto_resume_ui")
        eps = ui_tool["_meta"]["com.google.antigravity/ui"]["entrypoints"]
        self.assertEqual([e["type"] for e in eps], ["global"])

        # Verify app-only action routes manual triggers into pending_actions and Sidecar drains them
        trig_resp = dispatch_request(
            self.store,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "app_auto_resume_action",
                    "arguments": {"action": "schedule_trigger_now", "args": {"schedule_id": sched_id}},
                },
            },
        )
        self.assertFalse(trig_resp["result"].get("isError", False))
        self.assertTrue(trig_resp["result"]["structuredContent"]["action_result"]["queued_for_sidecar"])

        sent: list[tuple[str, str, str]] = []
        engine = SchedulerEngine(
            self.store,
            ls_client=ConversationServiceClient(ls_address="", csrf_token=""),
            send_fn=lambda c, p, m: (sent.append((c, p, m)) or {"ok": True, "exit_code": 0, "stdout": "", "stderr": "", "used_as_user": True}),
        )
        self.assertEqual(engine.process_pending_actions(), 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], cid)

    def test_archived_conversation_exclusion_end_to_end(self) -> None:
        cid_active = "conv-active-101"
        cid_arch = "conv-archived-102"
        self.store.upsert_session(cid_active, title="Active Chat")
        self.store.upsert_session(cid_arch, title="Old Archived Chat")
        self.store.enqueue_quota_resume(cid_arch, error_excerpt="HTTP 429", force=True)
        sch = self.store.create_schedule(
            conversation_id=cid_arch,
            prompt="Should auto-pause when archived",
            delay_minutes=10,
        )

        # Sync reconciliation sees only cid_active as unarchived -> cid_arch gets archived
        changed = self.store.reconcile_archived_sessions({cid_active})
        self.assertEqual(changed, 1)
        self.assertEqual(len(self.store.list_sessions(include_archived=False)), 1)
        self.assertEqual(self.store.list_sessions(include_archived=False)[0]["conversation_id"], cid_active)
        self.assertEqual(self.store.count_archived_sessions(), 1)

        # Pending quota resume is cancelled and schedule is paused
        self.assertEqual(len(self.store.list_quota_resumes(include_history=False)), 0)
        sch_after = self.store.get_schedule(sch["id"])
        self.assertFalse(sch_after["enabled"])
        self.assertEqual(sch_after["last_status"], "paused_archived")

        # Enqueue & schedule creation reject archived conversations
        res_enq = self.store.enqueue_quota_resume(cid_arch, error_excerpt="HTTP 429", force=True)
        self.assertFalse(res_enq["queued"])
        self.assertEqual(res_enq["reason"], "conversation_archived")
        with self.assertRaises(ValueError):
            self.store.create_schedule(conversation_id=cid_arch, prompt="nope", delay_minutes=5)

        # Clear history removes finished quota items
        self.assertEqual(self.store.clear_quota_history(), 1)
        self.assertEqual(len(self.store.list_quota_resumes(include_history=True)), 0)

    def test_quiet_hours_deferral(self) -> None:
        from core.store import compute_quiet_hours_exit_ts
        from core.cron_utils import get_local_tz

        tz = get_local_tz()
        # 02:00 local time inside 23:30 - 08:00 overnight quiet hours
        t_night = datetime(2026, 12, 29, 2, 0, 0, tzinfo=tz).timestamp()
        t_day = datetime(2026, 12, 29, 14, 0, 0, tzinfo=tz).timestamp()

        settings_off = {"quiet_hours_enabled": False, "quiet_start": "23:30", "quiet_end": "08:00"}
        self.assertIsNone(compute_quiet_hours_exit_ts(settings_off, now_ts=t_night))

        settings_on = {"quiet_hours_enabled": True, "quiet_start": "23:30", "quiet_end": "08:00"}
        exit_ts = compute_quiet_hours_exit_ts(settings_on, now_ts=t_night)
        self.assertIsNotNone(exit_ts)
        exit_dt = datetime.fromtimestamp(exit_ts or 0, tz=tz)
        self.assertEqual((exit_dt.hour, exit_dt.minute), (8, 0))
        self.assertIsNone(compute_quiet_hours_exit_ts(settings_on, now_ts=t_day))

    def test_resident_worker_ipc_roundtrip(self) -> None:
        import subprocess

        worker_py = PLUGIN_ROOT / "sidecars" / "daemon" / "worker_service.py"
        req = json.dumps({"id": 42, "action": "snapshot", "args": {"conversation_id": "__empty__"}}) + "\n"
        proc = subprocess.run(
            [sys.executable, str(worker_py), "--data-dir", str(self.data_dir), "--no-bg"],
            input=req,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        resp = json.loads(proc.stdout.strip().splitlines()[0])
        self.assertEqual(resp["id"], 42)
        self.assertTrue(resp["ok"])
        self.assertIn("settings", resp["data"])
        self.assertIn("archived_excluded_count", resp["data"])


if __name__ == "__main__":
    unittest.main()
