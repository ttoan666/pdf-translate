"""Integration tests against the actual installed 2.10.2 CLI and a local HTTP server."""

from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Timer
import unittest

import pymupdf

from batch_translate import build_chapter_plan

ROOT = Path(__file__).resolve().parents[1]
FAKE_KEY = "test-secret-that-must-not-appear"
TEXT = "Technical reference PAGE-{page:03d}. The module computes a consistent value from the input data. "


@contextmanager
def api(ollama=False, content_override=None):
    requests = []
    replies = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            route = self.path.split("/")[1]
            prompt = data["messages"][-1]["content"]
            requests.append((route, prompt))
            status, code, *extra = replies.get(route, lambda _: (200, ""))(prompt)
            headers = extra[0] if extra else {}
            if status == 0:
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            if self.headers.get("Authorization") != ("Bearer ollama" if ollama else f"Bearer {FAKE_KEY}"):
                status, code = 401, "invalid_api_key"
            if status == 200:
                ids = re.findall(r'"id":\s*(\d+)', prompt)
                translated = "Bản dịch kiểm thử có nội dung kỹ thuật."
                content = (json.dumps([{"id": int(ident), "output": translated} for ident in dict.fromkeys(ids)])
                           if ids else translated)
                if ollama:
                    text = prompt.rpartition("\n\n\n")[-1]
                    content = (text.replace("When ", "Khi ").replace(" fails, the ", " ngừng hoạt động, ")
                               .replace(" routes requests to the backup server.", " chuyển yêu cầu tới máy chủ dự phòng.")
                               .replace("The test uses the equation ", "Thử nghiệm dùng phương trình "))
                    if text == "Hello":
                        content = "Xin chào"
                if content_override is not None:
                    content = content_override(data["messages"], content)
                result = {"id": "local", "object": "chat.completion", "created": 0,
                          "model": data["model"], "choices": [{"index": 0, "finish_reason": "stop",
                          "message": {"role": "assistant", "content": content}}]}
            else:
                result = {"error": {"message": f"{code} {FAKE_KEY}", "code": code}}
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            with suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(json.dumps(result).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, requests, replies
        finally:
            server.shutdown()
            thread.join()


def fixture(root, pages, toc=None):
    path = root / "Sách kỹ thuật mẫu.pdf"
    with pymupdf.open() as doc:
        for page in range(1, pages + 1):
            doc.new_page().insert_text((60, 110), TEXT.format(page=page) * 2, fontsize=9)
        if toc:
            doc.set_toc(toc)
        doc.save(path)
    (root / "glossary.csv").write_text("source,target,tgt_lng\nmodule,mô-đun,vi\n", encoding="utf-8")
    (root / "config.toml").write_text(
        '[translation]\nlang_in = "en"\nlang_out = "vi"\nignore_cache = true\n'
        'no_auto_extract_glossary = true\n[pdf]\nskip_scanned_detection = true\n',
        encoding="utf-8",
    )
    (root / ".app-state").mkdir(exist_ok=True)
    (root / "keys").mkdir(exist_ok=True)
    return path


def configure(root, port, names, batch=2, free=True, alternating=False):
    config_path = root / "config.toml"
    if alternating and "use_alternating_pages_dual" not in config_path.read_text(encoding="utf-8"):
        with config_path.open("a", encoding="utf-8") as file:
            file.write("use_alternating_pages_dual = true\n")
    providers = []
    for name, cost, key in names:
        providers.append(dict(id=name, name=name, url=f"http://127.0.0.1:{port}/{name}/v1",
                              model=f"local-{name}", enabled=True, cost=cost, qps=50))
        if key:
            target = root / "keys" / name
            target.write_text(json.dumps({"key": key, "url": providers[-1]["url"]}), encoding="utf-8")
            target.chmod(0o600)
    (root / ".app-state/settings.json").write_text(json.dumps(
        dict(providers=providers, freeOnly=free, workers=2, batchPages=batch, maxSwitches=2)
    ), encoding="utf-8")


class ChapterPlannerUnitTest(unittest.TestCase):
    def test_toc_level1_and_long_chapter_and_no_toc_fallback(self):
        with pymupdf.open() as doc_no_toc:
            for _ in range(120):
                doc_no_toc.new_page()
            chunks = build_chapter_plan(doc_no_toc, 120, chunk_size=50, max_chapter_pages=80)
            self.assertEqual([c["id"] for c in chunks],
                             ["Part_01_p1-50", "Part_02_p51-100", "Part_03_p101-120"])
            self.assertEqual([c["range"] for c in chunks], [[1, 50], [51, 100], [101, 120]])

        with pymupdf.open() as doc_toc:
            for _ in range(110):
                doc_toc.new_page()
            doc_toc.set_toc([
                [1, "Chapter 1", 1],
                [2, "Section 1.1", 5],
                [1, "Chapter 2", 16],
                [1, "Chapter 3", 108],
            ])
            plan = build_chapter_plan(doc_toc, 110, chunk_size=50, max_chapter_pages=80)
            # Chapter 1: 1..15 (15 pages <= 80), Chapter 2: 16..107 (92 pages > 80 -> split by 50), Chapter 3: 108..110
            self.assertEqual([c["range"] for c in plan], [[1, 15], [16, 65], [66, 107], [108, 110]])
            self.assertEqual(plan[0]["id"], "01_Chapter_1")
            self.assertIn("Part_01_p16-65", plan[1]["id"])
            self.assertIn("Part_02_p66-107", plan[2]["id"])
            self.assertEqual(plan[3]["id"], "04_Chapter_3")


class Integration(unittest.TestCase):
    def execute(self, root, path, mode, *extra, pause_after=None):
        cmd = [sys.executable, str(ROOT / "batch_translate.py"), "--root", str(root),
               "--file", str(path), "--output-mode", mode, "--stop", str(root / "stop"), *extra]
        if pause_after is None:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            output, error = done.stdout, done.stderr
        else:
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
                timer = Timer(180, child.kill)
                timer.start()
                lines = []
                try:
                    for line in child.stdout:
                        lines.append(line)
                        event = json.loads(line)
                        if event["event"] == "checkpoint" and event["chapters_done"] == pause_after:
                            (root / "stop").touch()
                    error = child.stderr.read()
                finally:
                    timer.cancel()
                output = "".join(lines)
        self.assertNotIn(FAKE_KEY, output + error)
        self.assertEqual(error, "")
        events = [json.loads(line) for line in output.splitlines()]
        self.assertTrue(events)
        return events

    def test_output_modes_chapters_toc_and_alternating_page_counts(self):
        with TemporaryDirectory() as temp, api() as (port, requests, _):
            root = Path(temp)
            toc = [[1, "Chapter 1", 1], [1, "Chapter 2", 2]]
            path = fixture(root, 2, toc=toc)
            configure(root, port, [("primary", "free", FAKE_KEY)], alternating=True)
            slug = "Sách kỹ thuật mẫu"
            expected_modes = {
                "dual": {f"{slug}-dual-full.pdf": 4},
                "mono": {f"{slug}-vi-full.pdf": 2},
                "both": {f"{slug}-vi-full.pdf": 2, f"{slug}-dual-full.pdf": 4},
            }
            earlier_dual = None
            for mode, expected in expected_modes.items():
                with self.subTest(mode=mode):
                    final = self.execute(root, path, mode)[-1]
                    self.assertEqual(final["event"], "done", final)
                    output = Path(final["path"])
                    got = {}
                    for filename in final["merged_files"]:
                        with pymupdf.open(output / filename) as doc:
                            got[filename] = len(doc)
                            self.assertTrue(doc.get_toc())
                    self.assertEqual(got, expected)
                    if mode == "dual":
                        earlier_dual = (output / f"{slug}-dual-full.pdf").read_bytes()
                    if mode == "mono":
                        self.assertEqual(final["merged_files"], [f"{slug}-vi-full.pdf"])
                        self.assertEqual(Path(final["primary_file"]).name, f"{slug}-vi-full.pdf")
                        self.assertEqual((output / f"{slug}-dual-full.pdf").read_bytes(), earlier_dual)
                    if mode in ("mono", "both"):
                        self.assertTrue((output / "chapters" / "01_Chapter_1.pdf").is_file())
                        self.assertTrue((output / "chapters" / "02_Chapter_2.pdf").is_file())
                    if mode in ("dual", "both"):
                        self.assertTrue((output / "chapters" / "01_Chapter_1-dual.pdf").is_file())
                        self.assertTrue((output / "chapters" / "02_Chapter_2-dual.pdf").is_file())
                    progress = json.loads((output / "progress.json").read_text(encoding="utf-8"))
                    self.assertEqual(progress["status"], "done")
                    self.assertEqual(progress["done_chapters"], 2)
                    self.assertTrue(all(c["status"] == "done" and c["duration_seconds"] is not None
                                        for c in progress["chapters"]))
                    before = len(requests)
                    self.assertTrue(self.execute(root, path, mode)[-1]["reused"])
                    self.assertEqual(len(requests), before)

    def test_quota_switch_pause_resume_progress_json_and_order(self):
        with TemporaryDirectory() as temp, api() as (port, requests, replies):
            root = Path(temp)
            path = fixture(root, 5)
            names = [("primary", "free", FAKE_KEY), ("backup", "free", FAKE_KEY),
                     ("paid", "paid", FAKE_KEY)]
            configure(root, port, names)
            replies["primary"] = lambda prompt: (429, "insufficient_quota") if "PAGE-003" in prompt else (200, "")
            replies["backup"] = lambda prompt: (402, "insufficient_balance") if "PAGE-005" in prompt else (200, "")
            first = self.execute(root, path, "both")
            self.assertEqual([(e["done"], e["provider"]) for e in first if e["event"] == "checkpoint"],
                             [(2, "primary"), (4, "backup")], first)
            self.assertIn("quota or credit exhausted", first[-1]["message"])
            self.assertNotIn("paid", [r for r, _ in requests])

            book_dir = root / "output" / "Sách kỹ thuật mẫu"
            progress_mid = json.loads((book_dir / "progress.json").read_text(encoding="utf-8"))
            self.assertEqual([c["status"] for c in progress_mid["chapters"]], ["done", "done", "failed"])
            self.assertTrue((book_dir / "chapters" / "Part_01_p1-2.pdf").is_file())
            self.assertTrue((book_dir / "chapters" / "Part_02_p3-4.pdf").is_file())

            configure(root, port, [("new", "free", FAKE_KEY), *names])
            requests.clear()
            final = self.execute(root, path, "both")
            checkpoints = [e for e in final if e["event"] == "checkpoint"]
            self.assertEqual([e["reused"] for e in checkpoints], [True, True, False])
            self.assertEqual({r for r, _ in requests}, {"new"})
            self.assertEqual(final[-1]["event"], "done", final)
            out = Path(final[-1]["path"])
            receipt = json.loads((out / "completed.json").read_text(encoding="utf-8"))
            self.assertEqual([b["range"] for b in receipt["batches"]], [[1, 2], [3, 4], [5, 5]])
            with pymupdf.open(out / "Sách kỹ thuật mẫu-dual-full.pdf") as pdf:
                self.assertEqual(len(pdf), 5)
                for i, page in enumerate(pdf, 1):
                    self.assertIn(f"PAGE-{i:03d}", page.get_text())

    def test_temporary_retry_and_context_error(self):
        with TemporaryDirectory() as temp, api() as (port, requests, replies):
            root = Path(temp)
            path = fixture(root, 1)
            configure(root, port, [("primary", "free", FAKE_KEY), ("backup", "free", FAKE_KEY)])

            def rate_limit_once(_):
                return (429, "rate_limit_exceeded") if len(requests) == 1 else (200, "")

            replies["primary"] = rate_limit_once
            events = self.execute(root, path, "mono")
            self.assertTrue(any("Retrying in" in event.get("message", "") for event in events))
            self.assertEqual(events[-1]["event"], "done")
            self.assertEqual({r for r, _ in requests}, {"primary"})

            requests.clear()
            replies["primary"] = lambda _: (400, "context_length_exceeded")
            events = self.execute(root, path, "dual")
            self.assertIn("exceeds the context limit", events[-1]["message"])
            self.assertEqual({r for r, _ in requests}, {"primary"})

    def test_wrong_and_missing_key(self):
        with TemporaryDirectory() as temp, api() as (port, requests, _):
            root = Path(temp)
            path = fixture(root, 1)
            names = [("missing", "free", ""), ("wrong", "free", "bad-key"), ("paid", "paid", FAKE_KEY)]
            configure(root, port, names)
            events = self.execute(root, path, "mono")
            self.assertTrue(any("No key saved" in event.get("message", "") for event in events))
            self.assertIn("API key rejected", events[-1]["message"])
            self.assertEqual({r for r, _ in requests}, {"wrong"})


if __name__ == "__main__":
    unittest.main()
