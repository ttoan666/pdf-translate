"""Deep PDF integration against local OpenAI-compatible chat completions."""

from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Timer
import time
import unittest
from unittest.mock import patch

import pymupdf

from engine_runtime import WorkStopped
from pdf_deep_render import ChromiumRenderer, markdown_html, normalize_math_delimiters
from pdf_deep_worker import RENDER_VERSION, ProtectedMarkdown, fingerprint, has_marker_math_table, layer_one
from pdf_deep_worker import Endpoint, RequestFailed, missing_marker_equations, parser_choice
from pdf_quality import MATH_RENDER_FAILURE, columns, inspect_reflow, reflow_body_metrics, rendered_math_issues, visible_lines
from test_translation import FAKE_KEY, ROOT, configure, fixture


EN = "The API computes a value from the training data as described in [1]."
VI = "API tính giá trị từ dữ liệu huấn luyện theo mô tả trong [1]."
MATH = r"$x_1=2$" + "\n\n" + r"$$\frac{a}{b}=c$$"
FIGURE = "[[FIGURE_001]]"


@contextmanager
def mock_api(respond):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            content = data["messages"][1]["content"]
            images = [part["image_url"]["url"] for part in content[1:]] if isinstance(content, list) else []
            text = content[0]["text"] if isinstance(content, list) else content
            system = data["messages"][0]["content"]
            kind = "parse" if system.startswith("Transcribe") else ("qa" if images else "translate")
            calls.append((kind, self.path, text, images))
            reply = respond(kind, text, calls)
            status, response = reply[:2]
            headers = reply[2] if len(reply) == 3 else {}
            if self.headers["Authorization"] != f"Bearer {FAKE_KEY}":
                status, response = 401, "invalid_api_key"
            if status == 200:
                if kind != "parse":
                    response = ProtectedMarkdown(response).markdown
                body = {"id": "mock", "object": "chat.completion", "created": 0, "model": data["model"],
                        "choices": [{"index": 0, "finish_reason": "stop",
                                     "message": {"role": "assistant", "content": response}}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 7, "total_tokens": 17}}
            else:
                body = {"error": {"message": response, "code": response}}
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, calls
        finally:
            server.shutdown()
            thread.join()


def create_book(root, port, *, options="", separate_vision=False, batch=2, parser="vision"):
    source = fixture(root, 2)
    config = root / "config.toml"
    config.write_text(config.read_text() + f'[pdf_deep]\ndefault_engine = "fast"\nparser = "{parser}"\nrender_dpi = 100\n' + options)
    (root / "glossary.csv").write_text("source,target\ntraining data,dữ liệu huấn luyện\n")
    providers = [("translation", "free", FAKE_KEY)]
    if separate_vision:
        providers.append(("vision", "free", FAKE_KEY))
    configure(root, port, providers, batch=batch)
    with pymupdf.open() as doc:
        for width in (440, 480):
            page = doc.new_page(width=width, height=550)
            page.insert_text((38, 65), EN)
            page.draw_rect(pymupdf.Rect(100, 110, 220, 170), color=(0, 0, 1), fill=(.8, .9, 1))
        doc.save(source)
    return source


def run_batch(root, source, mode="both", options=(), *, env=None):
    command = [sys.executable, str(ROOT / "batch_translate.py"), "--root", str(root), "--file", str(source),
               "--output-mode", mode, "--stop", str(root / "stop"), *options]
    process = subprocess.run(command, text=True, capture_output=True, timeout=90, env=env)
    events = [json.loads(line) for line in process.stdout.splitlines() if line.startswith("{")]
    return process, events


class DeepRequestTests(unittest.TestCase):
    def request(self, port, stack, stop=None, qps=50):
        return Endpoint({"url": f"http://127.0.0.1:{port}/v1", "model": "local", "qps": qps},
                        FAKE_KEY, stop, 5, stack)

    def test_retries_transient_statuses_and_counts_every_attempt(self):
        for status in (429, 502, 503, 504):
            with self.subTest(status=status):
                def respond(kind, text, calls):
                    return (status, "temporary", {"Retry-After": "0.08"}) if len(calls) == 1 else (200, VI)

                with mock_api(respond) as (port, calls), ExitStack() as stack, \
                        patch("pdf_deep_worker.worker_event") as emit, \
                        patch("pdf_deep_worker.HTTP_RETRY_DELAYS", (0.01, 0.02)):
                    endpoint = self.request(port, stack)
                    started = time.monotonic()
                    self.assertEqual(endpoint.request("Translate", EN), VI)
                    self.assertGreaterEqual(time.monotonic() - started, 0.08)
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(calls[0], calls[1])
                    self.assertIsNone(endpoint.gate.failure)
                    self.assertEqual(endpoint.gate.active, 0)
                    ends = [event.kwargs for event in emit.call_args_list if event.args == ("request_end",)]
                    self.assertEqual([(e["http_status"], e["ok"]) for e in ends], [(status, False), (200, True)])
                    self.assertEqual(ends[-1]["output_tokens"], 7)

    def test_terminal_statuses_and_retry_budget(self):
        for status, code, headers, expected in (
                (503, "unavailable", {}, 3),
                (429, "rate_limit", {"Retry-After": "60"}, 1),
                (429, "insufficient_quota", {}, 1),
                (400, "invalid_request", {}, 1),
                (401, "invalid_api_key", {}, 1)):
            with self.subTest(status=status, code=code), \
                    mock_api(lambda *args: (status, code, headers)) as (port, calls), ExitStack() as stack, \
                    patch("pdf_deep_worker.worker_event"), patch("pdf_deep_worker.HTTP_RETRY_DELAYS", (0, 0)):
                endpoint = self.request(port, stack)
                with self.assertRaises(RequestFailed) as error:
                    endpoint.request("Translate", EN)
                self.assertEqual(error.exception.failure.status, status)
                self.assertEqual(endpoint.gate.failure, error.exception.failure)
                self.assertEqual(len(calls), expected)

    def test_retry_remains_rate_limited_and_cancellable(self):
        received = []

        def respond(kind, text, calls):
            received.append(time.monotonic())
            return (502, "upstream") if len(calls) == 1 else (200, VI)

        with mock_api(respond) as (port, _), ExitStack() as stack, \
                patch("pdf_deep_worker.worker_event"), patch("pdf_deep_worker.HTTP_RETRY_DELAYS", (0, 0)):
            self.assertEqual(self.request(port, stack, qps=4).request("Translate", EN), VI)
            self.assertGreaterEqual(received[1] - received[0], 0.24)

        with TemporaryDirectory() as temp, ExitStack() as stack, patch("pdf_deep_worker.worker_event"):
            stop = Path(temp) / "stop"

            def cancelled(*args):
                stop_timer = Timer(0.05, stop.touch)
                stop_timer.start()
                return 503, "unavailable", {"Retry-After": "2"}

            with mock_api(cancelled) as (port, calls), self.assertRaises(WorkStopped):
                self.request(port, stack, stop).request("Translate", EN)
            self.assertEqual(len(calls), 1)


class DeepPDFTests(unittest.TestCase):
    def test_normalizes_delimiters_without_touching_code_or_creating_lists(self):
        tick = chr(96)
        inline_code = f"{tick * 2}literal {tick} tick " + r"\(x\)" + tick * 2
        fence = tick * 3
        code = f"{inline_code}\n\n{fence}tex\n" + r"\[not math here\]" + f"\n{fence}\n"
        raw = r"Dùng \(x\) và $y$." + "\n\n" + r"\[" + "\nx=y\n+z\n-w\n" + r"\]" + "\n\n" + code
        expected = "Dùng $x$ và $y$.\n\n$$\nx=y\n+z\n-w\n$$\n\n" + code
        self.assertEqual(normalize_math_delimiters(raw), expected)
        self.assertEqual(normalize_math_delimiters(expected), expected)
        self.assertEqual(normalize_math_delimiters(r"literal \\(x\\) and \\[y\\]"), r"literal \\(x\\) and \\[y\\]")
        protected = ProtectedMarkdown(raw)
        self.assertNotIn("\n+z", protected.markdown)
        self.assertEqual(protected.restore(protected.markdown.replace("$x$", r"\(x\)")), expected)
        self.assertIsNone(protected.restore(protected.markdown + "\n" + r"\[new\]"))
        html = markdown_html(raw, {})
        self.assertIn('<div class="math-source display-math">$$\nx=y\n+z\n-w\n$$</div>', html)
        self.assertNotIn("<ul>", html)
        self.assertNotIn("<li>", html)
        self.assertIn("<code>literal " + tick + r" tick \(x\)</code>", html)
        with ExitStack() as stack:
            renderer = ChromiumRenderer(stack, Path.home() / ".cache/babeldoc/fonts")
            data, errors = renderer.render(raw[:raw.index(code)], {}, pymupdf.Rect(0, 0, 440, 550))
            self.assertEqual(errors, 0)
            with pymupdf.open(stream=data, filetype="pdf") as rendered:
                self.assertEqual(rendered_math_issues(rendered[0]), [])
                self.assertNotIn("•", rendered[0].get_text())

    def test_detects_missing_equations_corrupt_table_and_raw_macros(self):
        self.assertEqual(parser_choice({}), ("vision", None))
        with patch("pdf_deep_worker.protected_equations", return_value=[("(7)", None), ("(15)", None)]):
            self.assertEqual(missing_marker_equations(None, r"$$x\tag{7}$$"), {"15"})
        self.assertFalse(has_marker_math_table("| Tên | Giá trị |\n| --- | --- |\n| A | 42 |"))
        self.assertFalse(has_marker_math_table(r"| Biến | Giá trị |" + "\n| --- | --- |\n" + r"| $\mu$ | 42 |"
                                               + "\n" + r"| $\eta$ | 36 |"))
        self.assertTrue(has_marker_math_table("| where | | |\n| --- | --- | --- |\n| F | 0 | I_m |\n| | I_m | 0 |"))
        with pymupdf.open() as document:
            for fragment in (r"\tilde{x}", r"\dot{x}", r"\mathbb{R}", r"\left(", r"\right)",
                             r"\varepsilon", r"\Delta_1"):
                with self.subTest(fragment=fragment):
                    page = document.new_page()
                    page.insert_text((20, 30), fragment)
                    self.assertEqual([item["code"] for item in rendered_math_issues(page)], ["raw_latex_leak"])

    def test_uses_configured_vision_only_for_bad_marker_page(self):
        def respond(kind, text, calls):
            if kind == "parse":
                return 200, f"{EN}\n\n" + r"\[\dot{x}=A x\tag{7}\]" + f"\n\n{FIGURE}"
            target = f"{VI}\n\n[[MATH_BLOCK_001]]"
            if "[[FIGURE_BLOCK_002]]" in text:
                target += "\n\n[[FIGURE_BLOCK_002]]"
            return 200, target

        with TemporaryDirectory() as temporary, mock_api(respond) as (port, calls):
            root = Path(temporary)
            source = create_book(root, port, parser="marker", separate_vision=True,
                                 options='parse_provider = "vision"\n')
            marker = root / "marker_single"
            marker.write_text(f"#!{sys.executable}\n" + r'''
from pathlib import Path
import sys
args = sys.argv[1:]
directory = Path(args[args.index("--output_dir") + 1]) / Path(args[0]).stem
directory.mkdir()
(directory / (Path(args[0]).stem + ".md")).write_text(
    "{0}" + "-" * 48 + "\n\nThe API computes a value from the training data as described in [1].\n\n"
    + r"$$x=2\tag{4}$$" + "\n\n{1}" + "-" * 48 +
    "\n\nBAD_MARKER_PAGE\n\n| where | | |\n| --- | --- | --- |\n| F | 0 | I_m |\n| | I_m | 0 |\n")
''')
            marker.chmod(0o700)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}")
            process, events = run_batch(root, source, "mono", ("--pdf-engine", "deep"), env=env)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            self.assertEqual([(kind, path) for kind, path, *_ in calls], [
                ("translate", "/translation/v1/chat/completions"),
                ("parse", "/vision/v1/chat/completions"),
                ("translate", "/translation/v1/chat/completions"),
            ])
            self.assertNotIn("BAD_MARKER_PAGE", calls[-1][2])
            self.assertNotIn(r"\dot{x}", calls[-1][2])
            output = Path(next(event["path"] for event in events if event["event"] == "done"))
            qa = [page["deep_qa"] for page in json.loads((output / ".work" / "quality-mono.json").read_text())["pages"]]
            self.assertEqual([page["parser"] for page in qa], ["marker", "vision"])
            self.assertEqual(qa[1]["fallback_reason"], "marker_math_table")
            self.assertEqual(qa[1]["katex_errors"], 0)
            self.assertEqual(qa[1]["issues"], [])

    def test_marker_batches_cache_png_and_never_sends_display_math_to_the_model(self):
        def respond(kind, text, calls):
            self.assertEqual(kind, "translate")
            self.assertNotIn(r"\tag{", text)
            self.assertIn("[[MATH_BLOCK_001]]", text)
            self.assertIn("[[FIGURE_BLOCK_002]]", text)
            return 200, f"{VI}\n\n[[MATH_BLOCK_001]]\n\n[[FIGURE_BLOCK_002]]"

        with TemporaryDirectory() as temporary, mock_api(respond) as (port, calls):
            root = Path(temporary)
            source = create_book(root, port, parser="marker")
            marker = root / "marker_single"
            marker.write_text(f"#!{sys.executable}\n" + r'''
from pathlib import Path
import sys
import pymupdf
args = sys.argv[1:]
assert args[args.index("--output_format") + 1] == "markdown"
assert "--paginate_output" in args
directory = Path(args[args.index("--output_dir") + 1]) / Path(args[0]).stem
directory.mkdir()
pages = args[args.index("--page_range") + 1].split(",")
with pymupdf.open(args[0]) as original:
    original[int(pages[0])].get_pixmap(clip=pymupdf.Rect(100, 110, 220, 170)).save(directory / "figure.png")
with (directory / (Path(args[0]).stem + ".md")).open("w") as output:
    for page in pages:
        output.write("{" + page + "}" + "-" * 48 + "\n\n"
                     "The API computes a value from the training data as described in [1].\n\n"
                     + r"$$x=2\tag{7}$$" + "\n\n![figure](figure.png)\n\n")
''')
            marker.chmod(0o700)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}")
            process, events = run_batch(root, source, "mono", ("--pdf-engine", "deep"), env=env)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            self.assertEqual([entry[0] for entry in calls], ["translate", "translate"])
            output = Path(next(event["path"] for event in events if event["event"] == "done"))
            self.assertEqual(len(list(output.rglob("page_*.src.md"))), 2)
            self.assertEqual(len(list(output.glob(".work/**/marker-*/FIGURE_001.png"))), 2)
            qa = json.loads((output / ".work" / "quality-mono.json").read_text())["pages"]
            self.assertTrue(all(page["deep_qa"]["parser"] == "marker" for page in qa))
            self.assertTrue(all(page["deep_qa"]["katex_errors"] == 0 for page in qa))

    def test_academic_math_renders_with_katex_and_is_protected_in_markdown(self):
        equations = (
            r"\begin{aligned} x&=\operatorname*{argmin}_{t} f(t)\\ &\hspace{2em}\Longrightarrow y \end{aligned}",
            r"\begin{bmatrix} a & b \\ c & d \end{bmatrix}\qquad\begin{pmatrix} e \\ f \end{pmatrix}",
            r"\begin{cases} x,&\text{if } x>0\\ y,&\text{otherwise}\end{cases}",
        )
        math = "\n\n".join("$$\n" + eq + rf"\tag{{{i}}}" + "\n$$" for i, eq in enumerate(equations, 21))
        doc_text = f"{VI} với $x_1$.\n\n{math}\n\n" + chr(96)*3 + "python\nprint(1)\n" + chr(96)*4
        doc_text += f"\n\n{FIGURE}"
        protected = ProtectedMarkdown(doc_text)
        self.assertNotIn(r"\begin{", protected.markdown)
        self.assertNotIn("print(1)", protected.markdown)
        self.assertNotIn(FIGURE, protected.markdown)
        self.assertNotIn("$x_1$", protected.markdown)
        self.assertIn("[[MATH_BLOCK_001]]", protected.markdown)
        self.assertEqual(protected.restore(protected.markdown), doc_text)
        self.assertIsNone(protected.restore(protected.markdown.replace("[[MATH_BLOCK_002]]", "[[MATH_BLOCK_001]]")))
        with ExitStack() as stack:
            render = ChromiumRenderer(stack, Path.home() / ".cache/babeldoc/fonts")
            rect = pymupdf.Rect(0, 0, 612, 792)
            data, errors = render.render(doc_text, {}, rect)
            self.assertEqual(errors, 0)
            with pymupdf.open(stream=data, filetype="pdf") as result:
                self.assertTrue(any("KaTeX" in font[3] for font in result[0].get_fonts()))
                for number in ("(21)", "(22)", "(23)"):
                    self.assertIn(number, result[0].get_text())
                self.assertNotIn(r"\begin{", result[0].get_text())
            data, errors = render.render(r"$$\invalidLatex{x}$$", {}, rect)
            self.assertEqual(errors, 1)
            with pymupdf.open(stream=data, filetype="pdf") as result:
                self.assertIn(MATH_RENDER_FAILURE, result[0].get_text())
                self.assertIn("math_render_failed", layer_one("", "", {}, result[0], "en", "vi", katex_errors=errors))

    def test_two_column_page_keeps_full_width_and_readable_prose(self):
        paragraphs = "\n\n---\n\n".join(
            f"{VI} Giá trị của hàm được kiểm chứng trên nhiều thí nghiệm."
            + (" Kết quả cuối cùng đã được xác nhận." if i == 16 else "") + "\n\n"
            + rf"$$\begin{{aligned}}x_{i}&=\frac{{a}}{{b}}\\ y_{i}&=2x_{i}\end{{aligned}}\tag{{{i}}}$$"
            for i in range(1, 17)
        )

        def respond(kind, text, calls):
            if kind == "parse":
                english = paragraphs.replace(VI, EN).replace(
                    "Giá trị của hàm được kiểm chứng trên nhiều thí nghiệm.",
                    "The value of the function is verified across many experiments.",
                ).replace("Kết quả cuối cùng đã được xác nhận.", "The final result was confirmed.")
                return 200, english
            return 200, paragraphs

        with TemporaryDirectory() as temporary, mock_api(respond) as (port, calls):
            root = Path(temporary)
            source = create_book(root, port)
            with pymupdf.open() as original:
                page = original.new_page(width=612, height=792)
                for x in (38, 330):
                    for y in range(54, 480, 13):
                        page.insert_text((x, y), "The API computes the result for each data set.", fontsize=10)
                self.assertIsNotNone(columns(page))
                original.save(source)
            process, events = run_batch(root, source, "mono", ("--pdf-engine", "deep"))
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            self.assertEqual([call[0] for call in calls], ["parse", "translate"], process.stdout + process.stderr)
            done = next(event for event in events if event["event"] == "done")
            with pymupdf.open(done["primary_file"]) as rendered, pymupdf.open(source) as original:
                page = rendered[0]
                self.assertEqual(len(rendered), 1)
                self.assertEqual(page.rect, original[0].rect)
                self.assertIsNotNone(columns(page))
                size, width, _ = reflow_body_metrics(visible_lines(page))
                self.assertGreaterEqual(size, 8)
                self.assertGreater(width, .80 * page.rect.width)
                self.assertFalse(inspect_reflow(original[0], page))
                self.assertTrue(any("KaTeX" in font[3] for font in page.get_fonts()))
                self.assertIn("(16)", page.get_text())

    def test_layer_one_flags_render_failure_and_accepts_equivalent_math_and_headings(self):
        source_text = "## II. BACKGROUND\n\n## REINFORCEMENT LEARNING FOR CLF-QP CONTROLLERS\n\n" + EN
        source_text += r" $\forall x > 0,$ and $\exists y \geq x.$"
        target = "## II. KIẾN THỨC NỀN\n\n## HỌC TĂNG CƯỜNG CHO BỘ ĐIỀU KHIỂN CLF-QP\n\n" + VI
        target += r" Với mọi $x>0$, tồn tại $y\geq x$."
        with pymupdf.open() as original, pymupdf.open() as result:
            source = original.new_page()
            page = result.new_page()
            source.insert_text((35, 55), EN, fontsize=10)
            page.insert_text((240, 55), "Readable text provides evidence of render quality", fontsize=5)
            page.insert_text((240, 65), r'$$\begin{aligned}x&=y\tag{2}$$', fontsize=5)
            issues = layer_one(source_text, target, {}, page, "en", "vi", source_page=source)
            self.assertIn("raw_latex_leak", issues)
            self.assertIn("small_font", issues)
            self.assertNotIn("changed_math", issues)
            self.assertNotIn("changed_acronym", issues)
            for altered in (target.replace("$x>0$", "$x>1$"), target.replace("tồn tại", "với mọi"),
                            target.replace("Với mọi $x", "Với mọi biến ta có $x")):
                self.assertIn("changed_math", layer_one(source_text, altered, {}, page, "en", "vi"))
            for changed in ("phương pháp", "QP-CLF", "CLF, QP"):
                self.assertIn("changed_acronym", layer_one(
                    source_text, target.replace("CLF-QP", changed), {}, page, "en", "vi"))

    def test_cli_resumes_both_page_stages_and_preserves_figures_and_math(self):
        failed = False

        def respond(kind, text, calls):
            nonlocal failed
            if kind == "parse":
                self.assertIn(FIGURE, text)
                heading = "Second" if "480 ×" in text else "First"
                return 200, f"# {heading}\n\n{EN}\n\n{MATH}\n\n{FIGURE}"
            self.assertEqual(kind, "translate")
            self.assertIn("training data,dữ liệu huấn luyện", text)
            if "Second" in text and not failed:
                failed = True
                return 400, "invalid_request"
            return 200, f"# Kết quả\n\n{VI}\n\n{MATH}\n\n{FIGURE}"

        with TemporaryDirectory() as temporary, mock_api(respond) as (port, calls):
            root = Path(temporary)
            source = create_book(root, port, options='parse_provider = "vision"\n', separate_vision=True)
            settings_path = root / ".app-state/settings.json"
            settings = json.loads(settings_path.read_text())
            settings_path.write_text(json.dumps(dict(settings, maxSwitches=0)))
            deep = ("--pdf-engine", "deep")
            first, _ = run_batch(root, source, options=deep)
            self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
            self.assertEqual([call[0] for call in calls], ["parse", "translate", "parse", "translate"],
                             first.stdout + first.stderr)
            second, events = run_batch(root, source, options=deep)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertEqual([call[0] for call in calls], ["parse", "translate", "parse", "translate", "translate"])
            self.assertTrue(all(call[1] == ("/vision/v1/chat/completions" if call[0] == "parse"
                                            else "/translation/v1/chat/completions") for call in calls))
            self.assertTrue(all(call[3][0].startswith("data:image/png;base64,")
                                for call in calls if call[0] == "parse"))
            done = next(event for event in events if event["event"] == "done")
            edition = Path(done["path"])
            self.assertIn("[deep-", edition.name)
            self.assertNotIn("quality_review", done)
            self.assertFalse((edition / "quality-both.json").exists())
            metrics = [event for event in events if event["event"] == "metrics"][-1]
            self.assertEqual((metrics["request_ok"], metrics["input_tokens"], metrics["output_tokens"]),
                             (1, 10, 7))
            self.assertEqual(len(list(edition.rglob("page_*.src.md"))), 2)
            translations = list(edition.rglob("page_*.vi.md"))
            self.assertEqual(len(translations), 2)
            for path in translations:
                self.assertIn(MATH, path.read_text())
                self.assertIn(FIGURE, path.read_text())
            for extension, width in (("-vi-full.pdf", 440), ("-dual-full.pdf", 880)):
                path = next(edition.glob(f"*{extension}"))
                with pymupdf.open(path) as doc:
                    self.assertEqual(len(doc), 2)
                    self.assertAlmostEqual(doc[0].rect.width, width, delta=.8)
                    self.assertTrue(all(VI in page.get_text() for page in doc))
                    self.assertTrue(all(page.get_image_info() and any("KaTeX" in font[3] for font in page.get_fonts()) for page in doc))
                    self.assertFalse(any(FIGURE in page.get_text() for page in doc))
            public_report = edition / "quality-both.json"
            private_report = edition / ".work" / public_report.name
            private_report.replace(public_report)
            third, events = run_batch(root, source, options=deep)
            self.assertEqual(third.returncode, 0, third.stdout + third.stderr)
            self.assertTrue(next(event for event in events if event["event"] == "done")["reused"])
            self.assertEqual(len(calls), 5)
            self.assertFalse(public_report.exists())
            self.assertTrue(private_report.is_file())
            # Simulate output from the old renderer while keeping the cached OCR and final translations.
            for manifest in edition.rglob("completed.json"):
                payload = json.loads(manifest.read_text())
                payload.pop("render_version", None)
                for record in payload.get("modes", {}).values():
                    record.pop("render_version", None)
                manifest.write_text(json.dumps(payload))
            for path in translations:
                old_render = path.parent / (fingerprint(path.read_text())[:24] + ".pdf")
                for rendered in path.parent.glob("*.pdf"):
                    rendered.unlink()
                with pymupdf.open() as legacy:
                    legacy.new_page().insert_text((20, 20), r"$$\begin{aligned}$$")
                    legacy.save(old_render)
            fourth, events = run_batch(root, source, options=deep)
            self.assertEqual(fourth.returncode, 0, fourth.stdout + fourth.stderr)
            self.assertFalse(next(event for event in events if event["event"] == "done").get("reused", False))
            self.assertEqual(len(calls), 5)
            self.assertEqual(json.loads((edition / "completed.json").read_text())["render_version"], RENDER_VERSION)
            with pymupdf.open(next(edition.glob("*-vi-full.pdf"))) as rerendered:
                self.assertTrue(all(VI in page.get_text() and any("KaTeX" in f[3] for f in page.get_fonts()) for page in rerendered))

    def test_selective_qa_repairs_one_page_and_caps_retries(self):
        for repair, limit in ((True, 2), (False, 2), (False, 0)):
            with self.subTest(repair=repair, limit=limit):
                def respond(kind, text, calls):
                    valid = f"{VI}\n\n{MATH}\n\n{FIGURE}"
                    if kind == "parse":
                        heading = "bad" if "480 ×" in text else "good"
                        return 200, f"# {heading}\n\n{EN}\n\n{MATH}\n\n{FIGURE}"
                    if kind == "qa":
                        return 200, valid if repair else f"{VI}\n\n$x\n\n{MATH}\n\n{FIGURE}"
                    return 200, f"{EN}\n\n$x\n\n{MATH}\n\n{FIGURE}" if "# bad" in text else valid

                with TemporaryDirectory() as temporary, mock_api(respond) as (port, calls):
                    root = Path(temporary)
                    source = create_book(root, port, options=f"max_qa_retries = {limit}\n", batch=1)
                    proc, events = run_batch(root, source, "mono", ("--pdf-engine", "deep"))
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    done = next(event for event in events if event["event"] == "done")
                    report = json.loads((Path(done["path"]) / ".work" / "quality-mono.json").read_text())
                    expected = 1 if repair else limit
                    qa_calls = [call for call in calls if call[0] == "qa"]
                    self.assertEqual(len(qa_calls), expected)
                    self.assertTrue(all("# bad" in call[2] and len(call[3]) == 2 for call in qa_calls))
                    if qa_calls:
                        self.assertRegex(qa_calls[0][2], "unchanged_prose|untranslated_prose|source_prose_rendered")
                        self.assertIn("unbalanced_latex", qa_calls[0][2])
                    self.assertEqual([p["deep_qa"]["vision_attempts"] for p in report["pages"]], [0, expected])
                    self.assertEqual(report["pages_to_review"], [] if repair else [2])
                    self.assertEqual(done["pages_to_review"], [] if repair else [2])
                    self.assertEqual(done["source_retained_pages"], [] if repair else [2])
                    self.assertNotIn("quality_review", done)

    def test_broken_tokens_retain_just_one_page_and_warn_on_reopen(self):
        def respond(kind, text, calls):
            if kind == "parse":
                heading = "second" if "480 ×" in text else "first"
                return 200, f"# {heading}\n\n{EN}\n\n{MATH}\n\n{FIGURE}"
            if "# second" in text:
                return 200, f"{VI}\n\n{FIGURE}"
            return 200, f"{VI}\n\n{MATH}\n\n{FIGURE}"

        with TemporaryDirectory() as temporary, mock_api(respond) as (port, calls):
            root = Path(temporary)
            source = create_book(root, port)
            for cached in (False, True):
                proc, events = run_batch(root, source, "mono", ("--pdf-engine", "deep"))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                done = next(e for e in events if e["event"] == "done")
                self.assertEqual(done["reused"], cached)
                self.assertEqual(done["pages_to_review"], [2])
                self.assertEqual(done["source_retained_pages"], [2])
                self.assertEqual(sum(call[0] == "translate" for call in calls), 3)
                with pymupdf.open(done["primary_file"]) as pdf:
                    self.assertIn(VI, pdf[0].get_text())
                    self.assertIn(EN, pdf[1].get_text())
                    self.assertNotIn("_BLOCK_", pdf[1].get_text())

    def test_unrepaired_numbers_and_citations_do_not_reach_reader(self):
        def respond(kind, text, calls):
            if kind == "parse":
                heading = "first" if "440 ×" in text else "second"
                return 200, f"# {heading}\n\n{EN} Use 42 samples.\n\n{MATH}\n\n{FIGURE}"
            wrong = VI + " Dùng 24 mẫu." if "# first" in text else VI.replace("[1]", "[9]") + " Dùng 42 mẫu."
            return 200, f"{wrong}\n\n{MATH}\n\n{FIGURE}"

        with TemporaryDirectory() as temporary, mock_api(respond) as (port, calls):
            root = Path(temporary)
            source = create_book(root, port, options="max_qa_retries = 1\n")
            proc, events = run_batch(root, source, "mono", ("--pdf-engine", "deep"))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            done = next(e for e in events if e["event"] == "done")
            self.assertEqual(done["source_retained_pages"], [1, 2])
            self.assertEqual(sum(call[0] == "qa" for call in calls), 2)
            report = json.loads((Path(done["path"]) / ".work" / "quality-mono.json").read_text())
            with pymupdf.open(done["primary_file"]) as pdf:
                for i, reason in enumerate(["changed_number", "changed_citation"]):
                    self.assertIn(reason, report["pages"][i]["deep_qa"]["issues"])
                    self.assertEqual(pdf[i].get_text().strip(), EN)

    def test_provider_switch_does_not_reset_page_qa_budget(self):
        def respond(kind, text, calls):
            if kind == "parse":
                return 200, f"{EN}\n\n{MATH}\n\n{FIGURE}"
            if kind == "translate":
                return 200, f"{EN}\n\n{MATH}\n\n{FIGURE}"
            if sum(call[0] == "qa" for call in calls) == 1:
                return 402, "insufficient_quota"
            return 200, f"{EN}\n\n{MATH}\n\n{FIGURE}"

        with TemporaryDirectory() as temporary, mock_api(respond) as (port, calls):
            root = Path(temporary)
            source = create_book(root, port, options="max_qa_retries = 1\n", separate_vision=True)
            proc, events = run_batch(root, source, "mono", ("--pdf-engine", "deep"))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            done = next(event for event in events if event["event"] == "done")
            report = json.loads((Path(done["path"]) / ".work" / "quality-mono.json").read_text())
            qa_calls = [call for call in calls if call[0] == "qa"]
            self.assertEqual([call[1] for call in qa_calls],
                             ["/translation/v1/chat/completions", "/vision/v1/chat/completions"])
            self.assertEqual([p["deep_qa"]["vision_attempts"] for p in report["pages"]], [1, 1])
            self.assertNotIn("quality_review", done)

    def test_fast_default_and_explicit_fast_share_legacy_profile(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = fixture(root, 1)
            config = root / "config.toml"
            first, events = run_batch(root, source, "mono")
            self.assertEqual(first.returncode, 1)
            original_path = Path(next(event for event in events if event["event"] == "plan")["book_dir"])
            original_progress = json.loads((original_path / "progress.json").read_text())
            with config.open("a") as file:
                file.write('\n[pdf_deep]\ndefault_engine = "fast"\nparse_provider = "missing"\nrender_dpi = 160\n')
            second, events = run_batch(root, source, "mono", ("--pdf-engine", "fast"))
            self.assertEqual(second.returncode, 1)
            self.assertEqual(Path(next(event for event in events if event["event"] == "plan")["book_dir"]),
                             original_path)
            progress = json.loads((original_path / "progress.json").read_text())
            self.assertEqual(progress["profile"], original_progress["profile"])
            self.assertNotIn("pdf_engine", progress)


if __name__ == "__main__":
    unittest.main()
