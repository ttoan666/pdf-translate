"""Exercise engine lifecycle and transport using the real workers and a local API."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

import pymupdf

from pdf2zh_worker import INPUT_MARKER, SINGLE_MARKER, translate_pdf_prompt
from batch_translate import Provider, ProviderSession, TranslationIssue
from test_epub import epub_fixture
from test_translation import FAKE_KEY, ROOT, api, configure, fixture


@contextmanager
def worker(root, source, *flags, mode="mono"):
    command = [
        sys.executable, str(ROOT / "batch_translate.py"), "--root", str(root),
        "--file", str(source), "--output-mode", mode, "--stop", str(root / "stop"),
        *flags,
    ]
    with subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                (root / "stop").write_text("cancel")
                try:
                    child.communicate(timeout=20)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    child.communicate(timeout=10)


def finish(child):
    output, error = child.communicate(timeout=100)
    assert not error, error
    return [json.loads(line) for line in output.splitlines()]


def wait_for(child, condition):
    for line in child.stdout:
        entry = json.loads(line)
        if condition(entry):
            return entry
    raise AssertionError(f"worker ended before expected event: {child.poll()}")


def settings(root, **values):
    target = root / ".app-state/settings.json"
    data = json.loads(target.read_text())
    target.write_text(json.dumps(data | values))


class EngineRuntimeTests(unittest.TestCase):
    def test_provider_retry_count_is_capped_per_task(self):
        provider = Provider("primary", "https://primary.invalid/v1", "a", 1, "test")
        attempts = []
        with TemporaryDirectory() as tmp, \
             patch("batch_translate.eligible_providers", return_value=[provider]), \
             patch("batch_translate.RETRY_DELAYS", (0, 0, 0)), \
             patch("batch_translate.random.uniform", return_value=0), \
             patch("batch_translate.time.sleep"), \
             patch("batch_translate.emit"):
            session = ProviderSession(Path(tmp), {"maxRetries": 99, "maxSwitches": 0}, {}, "cloud")
            with self.assertRaises(TranslationIssue):
                session.run_task(lambda _: attempts.append(1) or "temporary", {}, Path(tmp) / "stop")
        self.assertEqual(len(attempts), 4)

    def test_provider_failback_checks_only_at_next_task_after_600_seconds(self):
        primary = Provider("primary", "https://primary.invalid/v1", "a", 1, "test")
        middle = Provider("middle", "https://middle.invalid/v1", "b", 1, "test")
        spare = Provider("spare", "https://spare.invalid/v1", "c", 1, "test")
        now = [0]
        recovered = set()
        used = []

        def execute(provider):
            used.append(provider.name)
            return None if provider is spare or provider.name in recovered else "temporary"

        with TemporaryDirectory() as tmp, \
             patch("batch_translate.eligible_providers", return_value=iter([primary, middle, spare])), \
             patch("batch_translate.time.monotonic", side_effect=lambda: now[0]), \
             patch("batch_translate.probe_provider", side_effect=lambda provider: provider.name in recovered) as probe, \
             patch("batch_translate.emit") as emit:
            root = Path(tmp)
            stop = root / "stop"
            session = ProviderSession(root, {"maxSwitches": 2, "maxRetries": 0}, {}, "cloud")
            self.assertIs(session.run_task(execute, {}, stop), spare)
            self.assertEqual(used, ["primary", "middle", "spare"])
            self.assertEqual(session.active_index, 2)
            now[0] = 599
            self.assertIs(session.run_task(execute, {}, stop), spare)
            probe.assert_not_called()
            now[0] = 600
            self.assertIs(session.run_task(execute, {}, stop), spare)
            self.assertEqual([call.args[0] for call in probe.call_args_list], [primary, middle])
            self.assertEqual(session.switches, 2)
            recovered.add("middle")
            now[0] = 1200
            self.assertIs(session.run_task(execute, {}, stop), middle)
            self.assertEqual(session.active_index, 1)
            recovered.add("primary")
            now[0] = 1800
            stop.touch()
            self.assertIsNone(session.run_task(execute, {}, stop))
            self.assertEqual(probe.call_count, 4)
            stop.unlink()
            self.assertIs(session.run_task(execute, {}, stop), primary)
            self.assertIsNone(session.next_failback_check)
            self.assertEqual(session.switches, 2)
            self.assertTrue(any("Returning to the preferred provider" in call.kwargs.get("message", "")
                                for call in emit.call_args_list))

    def test_pdf_literal_filter_keeps_batch_ids_and_mixed_prose(self):
        inputs = [{"id": 2, "input": "E{v1}mc{v2}"},
                  {"id": 3, "input": "import NumPy"},
                  {"id": 9, "input": "Let x be {v1}"},
                  {"id": 11, "input": "The method estimates the output."}]
        prompt = "Translate" + INPUT_MARKER + "\n" + json.dumps(inputs)
        requested = []

        def reply(text):
            pending = json.loads(text.rpartition(INPUT_MARKER)[-1])
            requested.extend(pending)
            return json.dumps([{"id": item["id"], "output": "Đã dịch"} for item in pending])

        response = json.loads(translate_pdf_prompt(prompt, reply))
        self.assertEqual([item["id"] for item in requested], [9, 11])
        self.assertEqual(response, [
            {"id": 2, "output": "E{v1}mc{v2}"}, {"id": 3, "output": "import NumPy"},
            {"id": 9, "output": "Đã dịch"}, {"id": 11, "output": "Đã dịch"},
        ])

    def test_pdf_dual_preserves_formula_code_and_vector_chart(self):
        with TemporaryDirectory() as folder, api() as (port, calls, _):
            root = Path(folder)
            fixture(root, 1)
            source = root / "technical.pdf"
            with pymupdf.open() as doc:
                page = doc.new_page()
                page.insert_text((60, 90), "The following chart illustrates the measured trend.")
                page.insert_text((60, 130), "E=mc^2", fontname="tiit")
                page.insert_text((60, 160), "import NumPy", fontname="cour")
                page.draw_line((70, 350), (70, 220), color=(0, 0, 0))
                page.draw_line((70, 350), (250, 350), color=(0, 0, 0))
                page.draw_polyline([(90, 333), (145, 300), (217, 248)], color=(0, 0, 1), width=2)
                doc.save(source)
            configure(root, port, [("primary", "free", FAKE_KEY)], alternating=True)
            with worker(root, source, mode="dual") as child:
                events = finish(child)
                self.assertEqual(events[-1]["event"], "done", events)
            with pymupdf.open(events[-1]["primary_file"]) as result:
                self.assertEqual(len(result), 2)
                self.assertIn("E=mc^2", result[0].get_text())
                self.assertIn("import NumPy", result[0].get_text())
                self.assertIn("Bản dịch", result[1].get_text())
                self.assertIn("import NumPy", result[1].get_text())
                self.assertIn("E=mc^2", "".join(result[1].get_text().split()))
                self.assertTrue(any(d.get("color") == (0.0, 0.0, 1.0) for d in result[1].get_drawings()))
            for _, prompt in calls:
                for marker in (INPUT_MARKER, SINGLE_MARKER):
                    if marker in prompt:
                        text_to_translate = prompt.rpartition(marker)[-1]
                        self.assertNotIn("import NumPy", text_to_translate)
                        self.assertNotIn("E{v1}mc{v2}", text_to_translate)

    def test_pdf_pause_during_layout_then_resume(self):
        with TemporaryDirectory() as folder, api() as (port, calls, _):
            root = Path(folder)
            source = fixture(root, 2)
            configure(root, port, [("primary", "free", FAKE_KEY)])
            with worker(root, source) as child:
                wait_for(child, lambda e: e.get("stage") == "analyzing_layout" and e["event"] == "stage")
                start = time.monotonic()
                (root / "stop").touch()
                events = finish(child)
                self.assertEqual(events[-1]["event"], "paused", events)
                print(f"PDF layout pause to worker exit: {time.monotonic() - start:.3f}s")
            count_at_pause = len(calls)
            time.sleep(0.35)
            self.assertEqual(count_at_pause, len(calls))
            (root / "stop").unlink()
            with worker(root, source) as child:
                events = finish(child)
                self.assertEqual(events[-1]["event"], "done", events)
                self.assertTrue(Path(events[-1]["primary_file"]).is_file())

    def test_pdf_pause_during_api_retains_completed_pdf_chapter(self):
        with TemporaryDirectory() as folder, api() as (port, calls, replies):
            root = Path(folder)
            source = fixture(root, 2)
            configure(root, port, [("primary", "free", FAKE_KEY)], batch=1)
            entered = Event()
            release = Event()

            def delay_second_chapter(prompt):
                if "PAGE-002" in prompt:
                    entered.set()
                    release.wait(16)
                return 200, ""

            replies["primary"] = delay_second_chapter
            try:
                with worker(root, source) as child:
                    wait_for(child, lambda e: e["event"] == "checkpoint" and e["done"] == 1)
                    self.assertTrue(entered.wait(30))
                    start = time.monotonic()
                    (root / "stop").touch()
                    events = finish(child)
                    self.assertEqual(events[-1]["event"], "paused", events)
                    self.assertEqual(events[-1]["chapters_done"], 1)
                    print(f"PDF in-flight pause to worker exit: {time.monotonic() - start:.3f}s")
            finally:
                release.set()

            n = len(calls)
            time.sleep(0.35)
            self.assertEqual(n, len(calls))
            (root / "stop").unlink()
            calls.clear()
            replies.clear()
            with worker(root, source) as child:
                events = finish(child)
                self.assertEqual(events[-1]["event"], "done", events)
                self.assertEqual([e["reused"] for e in events if e["event"] == "checkpoint"], [True, False])
                self.assertFalse(any("PAGE-001" in prompt for _, prompt in calls))

    def test_epub_pause_cancel_while_waiting_and_checkpoint_resume(self):
        with TemporaryDirectory() as folder, api() as (port, calls, replies):
            root = Path(folder)
            source = epub_fixture(root)
            configure(root, port, [("primary", "free", FAKE_KEY)])
            entered = Event()
            release = Event()

            def wait_api(prompt):
                if "PAGE-002" in prompt:
                    entered.set()
                    release.wait(12)
                return 200, ""

            replies["primary"] = wait_api
            try:
                with worker(root, source) as child:
                    wait_for(child, lambda e: e["event"] == "checkpoint" and e["done"] == 1)
                    self.assertTrue(entered.wait(15))
                    start = time.monotonic()
                    (root / "stop").touch()
                    events = finish(child)
                    self.assertEqual(events[-1]["event"], "paused", events)
                    print(f"EPUB in-flight pause to worker exit: {time.monotonic() - start:.3f}s")
                n = len(calls)
                time.sleep(0.35)
                self.assertEqual(len(calls), n)

                entered.clear()
                (root / "stop").unlink()
                with worker(root, source) as child:
                    self.assertTrue(entered.wait(15))
                    start = time.monotonic()
                    (root / "stop").write_text("cancel")
                    events = finish(child)
                    self.assertEqual(events[-1]["event"], "cancelled", events)
                    self.assertEqual(events[-1]["chapters_done"], 1)
                    print(f"EPUB in-flight cancel to worker exit: {time.monotonic() - start:.3f}s")
            finally:
                release.set()

            (root / "stop").unlink()
            calls.clear()
            replies.clear()
            with worker(root, source) as child:
                events = finish(child)
                self.assertEqual(events[-1]["event"], "done", events)
                checkpoints = [e for e in events if e["event"] == "checkpoint"]
                self.assertEqual([e["reused"] for e in checkpoints], [True, False])
                self.assertFalse(any("PAGE-001" in prompt for _, prompt in calls))

    def test_epub_checkpoint_after_worker_crash_and_provider_change(self):
        with TemporaryDirectory() as folder, api() as (port, calls, replies):
            root = Path(folder)
            source = epub_fixture(root)
            configure(root, port, [("primary", "free", FAKE_KEY)])
            unblock = Event()

            def wait_after_checkpoint(prompt):
                if "PAGE-002" in prompt:
                    unblock.wait(8)
                return 200, ""

            replies["primary"] = wait_after_checkpoint
            with worker(root, source) as child:
                wait_for(child, lambda e: e["event"] == "checkpoint" and e["done"] == 1)
                child.kill()
                child.communicate(timeout=10)
            unblock.set()
            calls.clear()
            configure(root, port, [("replacement", "free", FAKE_KEY)])
            with worker(root, source) as child:
                events = finish(child)
                self.assertEqual(events[-1]["event"], "done", events)
                checkpoints = [e for e in events if e["event"] == "checkpoint"]
                self.assertEqual([e["provider"] for e in checkpoints], ["primary", "replacement"])
                self.assertTrue(checkpoints[0]["reused"])
                self.assertFalse(any("PAGE-001" in prompt for _, prompt in calls))

    def test_429_retry_after_502_disconnect_and_recovery(self):
        for fault, expected in ((429, "HTTP 429"), (502, "HTTP 502"), (0, "Connection, TLS or DNS error")):
            with self.subTest(fault=fault), TemporaryDirectory() as folder, api() as (port, calls, replies):
                root = Path(folder)
                source = epub_fixture(root)
                configure(root, port, [("primary", "free", FAKE_KEY)])
                starts = []

                def fail_once(_):
                    starts.append(time.monotonic())
                    if len(starts) == 1:
                        return fault, "temporary", {"Retry-After": "5"}
                    return 200, ""

                replies["primary"] = fail_once
                with worker(root, source) as child:
                    events = finish(child)
                self.assertEqual(events[-1]["event"], "done", events)
                notices = [e["message"] for e in events if e["event"] == "notice"]
                self.assertTrue(any(expected in notice for notice in notices))
                if fault == 429:
                    self.assertGreaterEqual(starts[1] - starts[0], 5)
                logs = (root / "logs/translation.jsonl").read_text()
                self.assertNotIn(FAKE_KEY, logs)
                self.assertNotIn("PAGE-001", logs)
                self.assertNotIn("Authorization", logs)

    def test_paid_to_paid_failover_ignores_allow_paid_fallback_flag(self):
        paid1 = Provider("paid1", "https://p1.invalid/v1", "m1", 2, "k1", is_free=False)
        paid2 = Provider("paid2", "https://p2.invalid/v1", "m2", 2, "k2", is_free=False)
        used = []

        def execute(provider):
            used.append(provider.name)
            return "quota" if provider is paid1 else None

        with TemporaryDirectory() as tmp, \
             patch("batch_translate.eligible_providers", return_value=[paid1, paid2]), \
             patch("batch_translate.emit"):
            session = ProviderSession(Path(tmp), {"allowPaidFallback": False, "maxSwitches": 2}, {}, "cloud")
            chosen = session.run_task(execute, {}, Path(tmp) / "stop")
        self.assertIs(chosen, paid2)
        self.assertEqual(used, ["paid1", "paid2"])

    def test_fast_failover_caps_retries_and_skips_long_retry_after_when_backup_exists(self):
        primary = Provider("primary", "https://p1.invalid/v1", "m1", 2, "k1", is_free=False)
        backup = Provider("backup", "https://p2.invalid/v1", "m2", 2, "k2", is_free=False)
        attempts = []
        sleeps = []

        def execute(provider):
            attempts.append(provider.name)
            if provider is primary:
                from engine_runtime import ApiFailure
                return ApiFailure("temporary", retry_after=30)
            return None

        with TemporaryDirectory() as tmp, \
             patch("batch_translate.eligible_providers", return_value=[primary, backup]), \
             patch("batch_translate.time.sleep", side_effect=sleeps.append), \
             patch("batch_translate.emit"):
            session = ProviderSession(Path(tmp), {"maxRetries": 3, "maxSwitches": 2}, {}, "cloud")
            chosen = session.run_task(execute, {}, Path(tmp) / "stop")
        self.assertIs(chosen, backup)
        self.assertEqual(attempts, ["primary", "backup"])
        self.assertEqual(sleeps, [])

    def test_openai_compatible_auth_and_content_errors_switch_to_backup(self):
        for kind in ("auth", "content"):
            with self.subTest(kind=kind):
                p1 = Provider("p1", "https://p1.invalid/v1", "m1", 2, "k1", engine="openai", is_free=True)
                p2 = Provider("p2", "https://p2.invalid/v1", "m2", 2, "k2", engine="openai", is_free=True)
                with TemporaryDirectory() as tmp, \
                     patch("batch_translate.eligible_providers", return_value=[p1, p2]), \
                     patch("batch_translate.emit"):
                    session = ProviderSession(Path(tmp), {"maxSwitches": 2, "maxRetries": 0}, {}, "cloud")
                    chosen = session.run_task(lambda p: kind if p is p1 else None, {}, Path(tmp) / "stop")
                self.assertIs(chosen, p2)

    def test_probe_provider_accepts_ok_with_punctuation(self):
        from batch_translate import probe_provider

        class FakeResponse:
            is_success = True

            @staticmethod
            def json():
                return {"choices": [{"message": {"content": " OK. \n"}}]}

        class FakeClient:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, *args, **kwargs):
                return FakeResponse()

        provider = Provider("p1", "https://p1.invalid/v1", "m1", 2, "k1", engine="openai", is_free=False)
        with patch("batch_translate.httpx.Client", return_value=FakeClient()):
            self.assertTrue(probe_provider(provider))

    def test_unattended_mode_recovers_after_temporary_cooldown(self):
        primary = Provider("primary", "https://p1.invalid/v1", "m1", 2, "k1", is_free=False)
        backup = Provider("backup", "https://p2.invalid/v1", "m2", 2, "k2", is_free=False)
        calls = []
        sleeps = []
        now = [0.0]

        def execute(provider):
            calls.append(provider.name)
            if len(calls) <= 2:
                return "temporary"
            return None

        def fake_sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        with TemporaryDirectory() as tmp, \
             patch("batch_translate.eligible_providers", return_value=[primary, backup]), \
             patch("batch_translate.time.monotonic", side_effect=lambda: now[0]), \
             patch("batch_translate.time.sleep", side_effect=fake_sleep), \
             patch("batch_translate.random.uniform", return_value=0.0), \
             patch("batch_translate.emit"):
            session = ProviderSession(
                Path(tmp),
                {"unattendedMode": True, "maxRetries": 0, "maxSwitches": 1},
                {},
                "cloud",
            )
            chosen = session.run_task(execute, {}, Path(tmp) / "stop")
        self.assertIs(chosen, primary)
        self.assertEqual(calls, ["primary", "backup", "primary"])
        self.assertGreaterEqual(sum(sleeps), 30.0)
        self.assertEqual(session.active_index, 0)
        self.assertEqual(session.switches, 0)

    def test_unattended_mode_caps_total_wait_time(self):
        primary = Provider("primary", "https://p1.invalid/v1", "m1", 2, "k1", is_free=False)
        now = [0.0]

        def fake_sleep(seconds):
            now[0] += seconds

        with TemporaryDirectory() as tmp, \
             patch("batch_translate.eligible_providers", return_value=[primary]), \
             patch("batch_translate.time.monotonic", side_effect=lambda: now[0]), \
             patch("batch_translate.time.sleep", side_effect=fake_sleep), \
             patch("batch_translate.random.uniform", return_value=0.0), \
             patch("batch_translate.emit"):
            session = ProviderSession(
                Path(tmp),
                {"unattendedMode": True, "unattendedMaxWaitSeconds": 65, "maxRetries": 0, "maxSwitches": 0},
                {},
                "cloud",
            )
            with self.assertRaises(TranslationIssue):
                session.run_task(lambda _: "temporary", {}, Path(tmp) / "stop")
        self.assertGreaterEqual(now[0], 65.0)

    def test_unattended_mode_does_not_loop_on_auth_or_quota(self):
        primary = Provider("primary", "https://p1.invalid/v1", "m1", 2, "k1", is_free=False)
        for kind in ("auth", "quota"):
            with self.subTest(kind=kind):
                attempts = []
                with TemporaryDirectory() as tmp, \
                     patch("batch_translate.eligible_providers", return_value=[primary]), \
                     patch("batch_translate.time.sleep") as mock_sleep, \
                     patch("batch_translate.emit"):
                    session = ProviderSession(
                        Path(tmp),
                        {"unattendedMode": True, "maxRetries": 0, "maxSwitches": 0},
                        {},
                        "cloud",
                    )
                    with self.assertRaises(TranslationIssue):
                        session.run_task(lambda _: attempts.append(1) or kind, {}, Path(tmp) / "stop")
                self.assertEqual(len(attempts), 1)
                mock_sleep.assert_not_called()

    def test_unattended_mode_aborts_immediately_on_stop_during_cooldown(self):
        primary = Provider("primary", "https://p1.invalid/v1", "m1", 2, "k1", is_free=False)
        with TemporaryDirectory() as tmp:
            stop = Path(tmp) / "stop"

            def fake_sleep(_):
                stop.touch()

            with patch("batch_translate.eligible_providers", return_value=[primary]), \
                 patch("batch_translate.time.sleep", side_effect=fake_sleep), \
                 patch("batch_translate.random.uniform", return_value=0.0), \
                 patch("batch_translate.emit"):
                session = ProviderSession(
                    Path(tmp),
                    {"unattendedMode": True, "maxRetries": 0, "maxSwitches": 0},
                    {},
                    "cloud",
                )
                result = session.run_task(lambda _: "temporary", {}, stop)
        self.assertIsNone(result)
