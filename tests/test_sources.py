"""Exercise preview separation, transport errors, Bilibili removal, and the sandboxed Ollama PDF adapter."""

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch

import pymupdf

from batch_translate import (
    DEFAULT_OLLAMA_MODEL,
    FREE_PRESETS,
    Provider,
    ProviderSession,
    TranslationIssue,
    eligible_providers,
    preset_provider,
    probe_pdf,
)
import test_translation as fixtures

from test_translation import FAKE_KEY, api, configure, fixture


class SourceIntegration(unittest.TestCase):
    execute = fixtures.Integration.execute

    def test_preview_cap_and_resuming_after_pause(self):
        with TemporaryDirectory() as temp, api() as (port, requests, replies):
            root = Path(temp)
            source = fixture(root, 6)
            configure(root, port, [("primary", "free", FAKE_KEY)], batch=2)

            events = self.execute(root, source, "both", "--preview", pause_after=1)
            self.assertEqual(events[-1]["event"], "paused")
            self.assertEqual(events[-1]["done"], 2)
            self.assertEqual(events[-1]["total"], 5)
            self.assertEqual(events[-1]["chapters_done"], 1)
            self.assertEqual(events[-1]["chapters_total"], 3)
            (root / "stop").unlink()
            replies.clear()
            requests.clear()
            events = self.execute(root, source, "both", "--preview")
            self.assertEqual([e["reused"] for e in events if e["event"] == "checkpoint"], [True, False, False])
            output = Path(events[-1]["path"])
            self.assertEqual(output.parent.name, "thu-5-trang")
            for name in events[-1]["merged_files"]:
                with pymupdf.open(output / name) as pdf:
                    self.assertEqual(len(pdf), 5)
            self.assertFalse(any("PAGE-001" in prompt or "PAGE-006" in prompt for _, prompt in requests))
            configure(root, port, [])
            full = self.execute(root, source, "both")[-1]
            self.assertEqual(full["event"], "error")
            self.assertIn("No eligible provider", full["message"])

    @unittest.skipUnless(sys.platform == "darwin", "PDF through Ollama uses the macOS sandbox")
    def test_ollama_adapter_process_and_actual_pdf(self):
        self.assertEqual(DEFAULT_OLLAMA_MODEL, "translategemma:12b")
        with TemporaryDirectory() as temp, api(ollama=True) as (port, requests, _):
            root = Path(temp)
            provider = Provider("Ollama giả lập", f"http://127.0.0.1:{port}/ollama/v1",
                                "translategemma:12b", 1, "ollama", "ollama", workers=1)
            translation = probe_pdf(root, provider)
            self.assertIn("bộ cân bằng tải", translation)
            self.assertTrue(requests)
            for _, prompt in requests:
                self.assertIn("English (en) to Vietnamese (vi)", prompt)
                self.assertNotIn("## Here is the input:", prompt)
            self.assertTrue(any("ZXQTERM" in prompt for _, prompt in requests))

    def test_transport_disconnect_and_no_paid_failover(self):
        with TemporaryDirectory() as temp, api() as (port, requests, replies):
            root = Path(temp)
            source = fixture(root, 1)
            configure(root, port, [("primary", "free", FAKE_KEY), ("paid", "paid", FAKE_KEY)], free=False)
            calls = Counter()

            def respond(_):
                calls.update(["primary"])
                return (0, "") if calls["primary"] == 1 else (429, "insufficient_quota")

            replies["primary"] = respond
            events = self.execute(root, source, "mono")
            self.assertTrue(any("Retrying in" in e.get("message", "") for e in events))
            self.assertIn("quota or credit exhausted", events[-1]["message"])
            self.assertEqual({name for name, _ in requests}, {"primary"})

    def test_bilibili_removed_and_unverified_presets_skipped_and_local_isolated(self):
        self.assertEqual(set(FREE_PRESETS), {"siliconflow-free"})
        silicon = preset_provider("siliconflow-free")
        self.assertEqual(silicon.workers, 4)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            entries = [
                {"id": "bilibili-free", "name": "Bilibili", "enabled": True, "qps": 1},
                {"id": "siliconflow-free", "name": silicon.name, "enabled": True, "qps": 4},
            ]
            with patch("batch_translate.emit"):
                self.assertFalse(list(eligible_providers(root, {"providers": entries}, {})))

            with patch("batch_translate.ollama_provider", side_effect=TranslationIssue("Ollama unavailable")), \
                    patch("batch_translate.eligible_providers") as cloud:
                session = ProviderSession(root, {}, {}, "ollama")
                with self.assertRaisesRegex(TranslationIssue, "Ollama unavailable"):
                    session.run(None, None, {}, "mono", [], {}, root / "stop")
                cloud.assert_not_called()


if __name__ == "__main__":
    unittest.main()
