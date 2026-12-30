"""Integration and unit tests for EPUB translation, technical tag protection, progressive output, and resume."""

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile

from bs4 import BeautifulSoup
from ebooklib import epub
from lxml import etree
from PIL import Image

import test_translation as fixtures
from test_translation import FAKE_KEY, api, configure


UNTAGGED_CODE = {
    "py-import": "import  sklearn",
    "py-from": "from sklearn import svm",
    "py-def": "def Compute(Value):",
    "py-class": "class Compute(Base):",
    "py-return": "return Value",
    "py-print": "print(Sklearn.__version__)",
    "py-format": '"Version: {}".format(Value)',
    "py-call": "getVersion()",
    "py-comparison": "Value != Other",
    "py-arrow": "Value => Other",
    "terminal": "$ python3 --version",
    "repl": ">>> print(Version)",
    "version": "scikit_learn: 0.17.0",
    "compiler": "[GCC 4.8.2] on linux",
}


def epub_fixture(root: Path) -> Path:
    path = root / "Systems_AI_Guide.epub"
    book = epub.EpubBook()
    book.set_identifier("test-epub-001")
    book.set_title("Systems and AI Guide")
    book.set_language("en")

    c1 = epub.EpubHtml(title="Chapter 1: Foundations", file_name="chap1.xhtml", lang="en")
    c1.content = b"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Chapter 1</title></head>
<body>
  <style type="text/css">body { font-family: serif; }</style>
  <script type="text/javascript">const DO_NOT_TRANSLATE_JS = "keep_exact";</script>
  <h1 id="c1">Technical reference PAGE-001</h1>
  <p>The module calls <code>engine.run_step(x &lt; 5)</code> and links to <a href="chap2.xhtml#tbl">Chapter 2 Table</a>.</p>
  <pre><code class="language-python">def compute_attention(q, k):
    # English comment inside pre/code must stay untouched
    return q @ k.T
</code></pre>
  <p id="native-only"><kbd>TerminalKEY</kbd><samp>NativeOutput</samp></p>
  <p id="cleanup">Clean this paragraph.</p>
  <p id="unchanged">Unchanged brand name.</p>
  <p id="prose">Import this dataset before training.</p>
  <svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><text>SVG_RAW_LABEL</text></svg>
  <math xmlns="http://www.w3.org/1998/Math/MathML"><mi>E</mi><mo>=</mo><mi>m</mi><msup><mi>c</mi><mn>2</mn></msup></math>
</body>
</html>"""
    code_blocks = "".join(
        f'<p id="{key}" class="listing"><i>{line}</i></p>' for key, line in UNTAGGED_CODE.items()
    )
    code_blocks += '<div id="div-listing"><i>conda install NumPy<br/>$ python3 --version</i></div>'
    c1.content = c1.content.replace(b"</body>", code_blocks.encode() + b"</body>")

    c2 = epub.EpubHtml(title="Chapter 2: Tables", file_name="chap2.xhtml", lang="en")
    c2.content = b"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Chapter 2</title></head>
<body>
  <h1 id="c2">Technical reference PAGE-002</h1>
  <table id="tbl">
    <tr><th>Name</th><th>Description</th></tr>
    <tr><td><code>DataLoader</code></td><td>Loads tensors from disk</td></tr>
  </table>
</body>
</html>"""

    pixels = BytesIO()
    Image.new("RGB", (8, 8), color="navy").save(pixels, format="PNG")
    image = epub.EpubItem(uid="diagram", file_name="diagram.png", media_type="image/png",
                          content=pixels.getvalue())
    book.add_item(image)
    c1.content = c1.content.replace(b"</body>", b"""
  <p>See the example <a id="cite-note" role="doc-noteref" href="#note1">1</a>.</p>
  <aside id="note1" role="doc-footnote"><p>Details are in the following chapter.
  <a href="#cite-note">Back to the text</a>.</p></aside>
  <figure><img src="diagram.png" alt="Diagram"/><figcaption>Example diagram</figcaption></figure>
</body>""")
    book.add_item(c1)
    book.add_item(c2)
    book.toc = (
        epub.Link("chap1.xhtml", "Chapter 1: Foundations", "c1"),
        epub.Link("chap2.xhtml", "Chapter 2: Tables", "c2"),
    )
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", c1, c2]
    epub.write_epub(str(path), book)

    (root / "glossary.csv").write_text("source,target,tgt_lng\nmodule,mô-đun,vi\n", encoding="utf-8")
    (root / "config.toml").write_text(
        '[translation]\nlang_in = "en"\nlang_out = "vi"\n[pdf]\nskip_scanned_detection = true\n',
        encoding="utf-8",
    )
    (root / ".app-state").mkdir(exist_ok=True)
    (root / "keys").mkdir(exist_ok=True)
    return path


class EpubIntegrationTest(unittest.TestCase):
    execute = fixtures.Integration.execute

    def test_untagged_code_and_reply_cleanup(self):
        prompts = []

        def mock_translation(messages, default):
            prompts.append(messages)
            prompt = messages[-1]["content"]
            opening = "XML template:\n```XML\n"
            if opening in prompt:
                template = etree.fromstring(prompt.split(opening, 1)[1].split("\n```", 1)[0].encode())
                for elem in template.iter():
                    if (elem.text or "").strip() == "Clean this paragraph.":
                        elem.text = "```text\n**Dịch:** Đoạn văn đã dịch.\n```"
                    if (elem.text or "").strip() == "Import this dataset before training.":
                        elem.text = "Nhập tập dữ liệu trước khi huấn luyện."
                return "```xml\n" + etree.tostring(template, encoding="unicode") + "\n```"
            source = prompt.split("Translate the following text:\n\n", 1)[-1]
            if "Clean this paragraph." in source:
                return "```ViEtNaMeSe\n**Dịch:** Đoạn văn đã dịch.\n```"
            if source == "Unchanged brand name.":
                return "```python\n**Dịch:** Unchanged   brand name.\n```"
            if source == "Import this dataset before training.":
                return "Nhập tập dữ liệu trước khi huấn luyện."
            return default

        for model in ("local-primary", "chat-primary"):
            with self.subTest(model=model), TemporaryDirectory() as temp, api(
                content_override=mock_translation
            ) as (port, requests, _):
                prompts.clear()
                root = Path(temp)
                source = epub_fixture(root)
                configure(root, port, [("primary", "free", FAKE_KEY)])
                path = root / ".app-state/settings.json"
                settings = json.loads(path.read_text())
                settings["providers"][0]["model"] = model
                path.write_text(json.dumps(settings))

                def chapter_document(book):
                    with zipfile.ZipFile(book) as zf:
                        raw = zf.read(next(n for n in zf.namelist() if n.endswith("chap1.xhtml")))
                    etree.fromstring(raw)
                    return BeautifulSoup(raw, "xml")

                original = chapter_document(source)
                for mode, suffix in (("dual", "dual"), ("mono", "vi")):
                    events = self.execute(root, source, mode)
                    self.assertEqual(events[-1]["event"], "done", events)
                    translated = chapter_document(
                        root / "output" / "Systems_AI_Guide" / f"Systems_AI_Guide-{suffix}.epub"
                    )
                    for ident in (*UNTAGGED_CODE, "div-listing", "native-only"):
                        original_block = original.find(id=ident)
                        block = translated.find(id=ident)
                        self.assertEqual(block, original_block)
                        matches = [el for el in translated.find_all(block.name)
                                   if el.get_text() == block.get_text()]
                        self.assertEqual(len(matches), 1, ident)
                        self.assertFalse(any(block.get_text() in prompt for _, prompt in requests), ident)
                    for source_literal in ("engine.run_step(x < 5)", "SVG_RAW_LABEL", "keep_exact"):
                        self.assertFalse(any(source_literal in prompt for _, prompt in requests))
                    rendered = translated.get_text()
                    self.assertIn("Đoạn văn đã dịch.", rendered)
                    self.assertIn("Nhập tập dữ liệu trước khi huấn luyện.", rendered)
                    self.assertNotIn("```", rendered)
                    self.assertNotIn("Dịch:", rendered)
                    self.assertEqual(" ".join(rendered.split()).count("Unchanged brand name."), 1)
                self.assertTrue(any(
                    m["role"] == "system" and "triple-backtick" in m["content"]
                    for messages in prompts for m in messages
                ))

    def test_epub_bilingual_monolingual_code_protection_and_pause_resume(self):
        with TemporaryDirectory() as temp, api() as (port, requests, replies):
            root = Path(temp)
            source = epub_fixture(root)
            configure(root, port, [("primary", "free", FAKE_KEY)])

            def pause_after_chapter_1(prompt):
                if "PAGE-002" in prompt:
                    (root / "stop").touch()
                return 200, ""

            replies["primary"] = pause_after_chapter_1
            first_events = self.execute(root, source, "dual")
            self.assertEqual(first_events[-1]["event"], "paused")
            self.assertEqual(first_events[-1]["chapters_done"], 1)
            self.assertEqual(first_events[-1]["chapters_total"], 2)

            book_dir = root / "output" / "Systems_AI_Guide"
            dual_epub = book_dir / "Systems_AI_Guide-dual.epub"
            # Progressive EPUB must already exist on disk after Chapter 1 so Apple Books can open it!
            self.assertTrue(dual_epub.is_file())
            prog_mid = json.loads((book_dir / "progress.json").read_text(encoding="utf-8"))
            self.assertEqual([c["status"] for c in prog_mid["chapters"]], ["done", "pending"])

            (root / "stop").unlink()
            replies.clear()
            requests.clear()

            # ResumeChapter 2 without re-translating Chapter 1
            resumed_events = self.execute(root, source, "dual")
            self.assertEqual(resumed_events[-1]["event"], "done", resumed_events)
            checkpoints = [e for e in resumed_events if e["event"] == "checkpoint"]
            self.assertEqual([e["reused"] for e in checkpoints], [True, False])
            self.assertFalse(any("PAGE-001" in prompt for _, prompt in requests))

            # Validate OCF mimetype first & strict XML on every XHTML inside -dual.epub
            with zipfile.ZipFile(dual_epub, "r") as zf:
                self.assertEqual(zf.infolist()[0].filename, "mimetype")
                self.assertEqual(zf.infolist()[0].compress_type, zipfile.ZIP_STORED)
                ch1_name = next(n for n in zf.namelist() if n.endswith("chap1.xhtml"))
                ch2_name = next(n for n in zf.namelist() if n.endswith("chap2.xhtml"))
                ch1_raw = zf.read(ch1_name)
                ch2_raw = zf.read(ch2_name)
                etree.fromstring(ch1_raw)
                etree.fromstring(ch2_raw)
                image_path = str(Path(ch1_name).parent / "diagram.png")
                with zipfile.ZipFile(source) as original:
                    self.assertEqual(zf.read(image_path), original.read(image_path))
                nav = BeautifulSoup(zf.read(next(n for n in zf.namelist() if n.endswith("nav.xhtml"))), "xml")
                self.assertTrue({"chap1.xhtml", "chap2.xhtml"} <= {link.get("href") for link in nav.find_all("a")})

            self.assertNotIn("quality_review", resumed_events[-1])
            self.assertFalse((book_dir / "quality-dual.json").exists())
            self.assertTrue((book_dir / ".work" / "quality-dual.json").is_file())
            self.assertEqual(json.loads((book_dir / "progress.json").read_text())["status"], "done")
            ch1_text = ch1_raw.decode("utf-8")
            self.assertIn("# English comment inside pre/code must stay untouched", ch1_text)
            self.assertIn("def compute_attention(q, k):", ch1_text)
            self.assertIn("engine.run_step(x &lt; 5)", ch1_text)
            self.assertIn('const DO_NOT_TRANSLATE_JS = "keep_exact";', ch1_text)
            self.assertIn("SVG_RAW_LABEL", ch1_text)
            self.assertIn('href="chap2.xhtml#tbl"', ch1_text)
            self.assertIn('class="dich-vi"', ch1_text)
            # Original English text remains present in bilingual mode
            self.assertIn("Technical reference PAGE-001", ch1_text)

            ch1_soup = BeautifulSoup(ch1_raw, "xml")
            self.assertIsNotNone(ch1_soup.find("img", src="diagram.png"))
            self.assertEqual(ch1_soup.find(id="cite-note").get("href"), "#note1")
            note = ch1_soup.find(id="note1")
            self.assertEqual(note.get("role"), "doc-footnote")
            self.assertIsNotNone(note.find("a", href="#cite-note"))
            vi_p = ch1_soup.find("p", attrs={"class": "dich-vi"})
            self.assertIsNotNone(vi_p)
            vi_p_code = vi_p.find("code")
            self.assertIsNotNone(vi_p_code)
            self.assertEqual(vi_p_code.get_text(), "engine.run_step(x < 5)")
            vi_p_link = vi_p.find("a", attrs={"href": "chap2.xhtml#tbl"})
            self.assertIsNotNone(vi_p_link)

            ch2_soup = BeautifulSoup(ch2_raw, "xml")
            self.assertIsNotNone(ch2_soup.find("table", attrs={"id": "tbl"}))
            self.assertEqual(ch2_soup.find("code").get_text(), "DataLoader")
            self.assertTrue(ch2_soup.find_all("div", attrs={"class": "dich-vi"}))

            # Now test monolingual (-vi.epub) mode
            mono_events = self.execute(root, source, "mono")
            self.assertEqual(mono_events[-1]["event"], "done", mono_events)
            mono_epub = book_dir / "Systems_AI_Guide-vi.epub"
            self.assertTrue(mono_epub.is_file())
            with zipfile.ZipFile(mono_epub, "r") as zf:
                mono_ch1 = zf.read(next(n for n in zf.namelist() if n.endswith("chap1.xhtml"))).decode("utf-8")
            self.assertNotIn('class="dich-vi"', mono_ch1)
            self.assertNotIn("Technical reference PAGE-001", mono_ch1)
            self.assertIn("Bản dịch kiểm thử", mono_ch1)
            self.assertIn("# English comment inside pre/code must stay untouched", mono_ch1)

            mono_soup = BeautifulSoup(mono_ch1, "xml")
            mono_p = next((p for p in mono_soup.find_all("p") if "dich-vi" not in (p.get("class") or [])), None)
            self.assertIsNotNone(mono_p)
            mono_p_code = mono_p.find("code")
            self.assertIsNotNone(mono_p_code)
            self.assertEqual(mono_p_code.get_text(), "engine.run_step(x < 5)")
            mono_p_link = mono_p.find("a", attrs={"href": "chap2.xhtml#tbl"})
            self.assertIsNotNone(mono_p_link)

    def test_single_html_monolithic_epub_preview_and_progressive_chapter_export(self):
        with TemporaryDirectory() as temp, api() as (port, requests, replies):
            root = Path(temp)
            (root / "glossary.csv").write_text("source,target,tgt_lng\nmodule,mô-đun,vi\n", encoding="utf-8")
            (root / "config.toml").write_text(
                '[translation]\nlang_in = "en"\nlang_out = "vi"\n[pdf]\nskip_scanned_detection = true\n',
                encoding="utf-8",
            )
            (root / ".app-state").mkdir(exist_ok=True)
            (root / "keys").mkdir(exist_ok=True)

            source = root / "Monolithic_Book.epub"
            book = epub.EpubBook()
            book.set_identifier("mono-html-book-001")
            book.set_title("Monolithic Book")
            book.set_language("en")
            merged = epub.EpubHtml(title="Full Text", file_name="text00000.xhtml", lang="en")
            merged.content = b"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Monolithic Book</title></head>
<body>
  <div class="book-body">
    <p>Frontmatter intro paragraph before anchor.</p>
    <h1><a id="_Toc1">INTRODUCTION</a></h1>
    <p>First section content with SEC1_ONLY_MARKER for preview verification.</p>
    <h1><a id="_Toc2">CHAPTER 1: BASICS</a></h1>
    <p>Second section content with SEC2_MID_MARKER that must NOT run during preview.</p>
    <h1><a id="_Toc3">CHAPTER 2: ADVANCED</a></h1>
    <p>Third section content with SEC3_END_MARKER at the end of the book.</p>
  </div>
</body>
</html>"""
            book.add_item(merged)
            book.toc = (
                epub.Link("text00000.xhtml#_Toc1", "INTRODUCTION", "toc1"),
                epub.Link("text00000.xhtml#_Toc2", "CHAPTER 1: BASICS", "toc2"),
                epub.Link("text00000.xhtml#_Toc3", "CHAPTER 2: ADVANCED", "toc3"),
            )
            book.add_item(epub.EpubNcx())
            book.add_item(epub.EpubNav())
            book.spine = ["nav", merged]
            epub.write_epub(str(source), book)

            configure(root, port, [("primary", "free", FAKE_KEY)])

            # 1) Chế độ Thử trước (--preview): CHỈ dịch đúng 1 chương đầu (INTRODUCTION), KHÔNG dịch qua chương 2/3!
            preview_events = self.execute(root, source, "dual", "--preview")
            self.assertEqual(preview_events[-1]["event"], "done", preview_events)
            self.assertEqual(next(e for e in preview_events if e["event"] == "plan")["chapters_total"], 1)
            self.assertEqual(preview_events[-1]["chapters_done"], 1)
            self.assertTrue(any("SEC1_ONLY_MARKER" in prompt for _, prompt in requests))
            self.assertFalse(any("SEC2_MID_MARKER" in prompt for _, prompt in requests))
            self.assertFalse(any("SEC3_END_MARKER" in prompt for _, prompt in requests))

            preview_dir = root / "output" / "thu-5-trang" / "Monolithic_Book"
            preview_epub = preview_dir / "Monolithic_Book-dual.epub"
            preview_ch1 = preview_dir / "chapters" / "01_INTRODUCTION-dual.epub"
            self.assertTrue(preview_epub.is_file())
            self.assertTrue(preview_ch1.is_file())
            with zipfile.ZipFile(preview_ch1, "r") as zf:
                ch1_only_html = zf.read(next(n for n in zf.namelist() if n.endswith("text00000.xhtml"))).decode("utf-8")
            self.assertIn("SEC1_ONLY_MARKER", ch1_only_html)
            self.assertNotIn("SEC2_MID_MARKER", ch1_only_html)

            # 2) Chế độ Dịch toàn bộ: tái sử dụng ngay cache chương 1 từ lần Thử trước, tạm dừng ngay sau chương 2,
            #    và xác nhận cả chapters/01_..., chapters/02_... lẫn bản luỹ tiến Monolithic_Book-dual.epub đã xuất ra ổ đĩa!
            requests.clear()

            mid_events = self.execute(root, source, "dual", pause_after=2)
            self.assertEqual(mid_events[-1]["event"], "paused", mid_events)
            self.assertEqual(mid_events[-1]["chapters_done"], 2)
            self.assertEqual(mid_events[-1]["chapters_total"], 3)
            # Chương 1 lấy thẳng từ shared cache nên không gọi lại API cho SEC1_ONLY_MARKER!
            self.assertFalse(any("SEC1_ONLY_MARKER" in prompt for _, prompt in requests))
            self.assertFalse(any("SEC3_END_MARKER" in prompt for _, prompt in requests))

            full_dir = root / "output" / "Monolithic_Book"
            self.assertTrue((full_dir / "Monolithic_Book-dual.epub").is_file())
            self.assertTrue((full_dir / "chapters" / "01_INTRODUCTION-dual.epub").is_file())
            self.assertTrue((full_dir / "chapters" / "02_CHAPTER_1_BASICS-dual.epub").is_file())

            # 3) Tiếp tục dịch nốt chương 3
            (root / "stop").unlink()
            replies.clear()
            requests.clear()
            final_events = self.execute(root, source, "dual")
            self.assertEqual(final_events[-1]["event"], "done", final_events)
            self.assertTrue((full_dir / "chapters" / "03_CHAPTER_2_ADVANCED-dual.epub").is_file())
            self.assertFalse(any("SEC2_MID_MARKER" in prompt for _, prompt in requests))

    def test_epub_chapter_selection_and_language_options(self):
        captured_messages = []

        def record_and_reply(messages, default):
            captured_messages.append(messages)
            return default

        with TemporaryDirectory() as temp, api(content_override=record_and_reply) as (port, requests, _):
            root = Path(temp)
            source = epub_fixture(root)
            configure(root, port, [("primary", "free", FAKE_KEY)])

            events = self.execute(
                root, source, "mono",
                "--chapters", "2", "--lang-in", "fr", "--lang-out", "en",
            )
            self.assertEqual(events[-1]["event"], "done", events)
            self.assertEqual(next(e for e in events if e["event"] == "plan")["chapters_total"], 1)
            self.assertEqual(events[-1]["chapters_done"], 1)
            self.assertFalse(any("PAGE-001" in prompt for _, prompt in requests))
            self.assertTrue(any("PAGE-002" in prompt for _, prompt in requests))
            self.assertTrue(any(
                "French" in m["content"] and "English" in m["content"]
                for msgs in captured_messages for m in msgs
            ))
            book_dir = root / "output" / "Systems_AI_Guide [fr-en]"
            self.assertTrue((book_dir / "Systems_AI_Guide-en.epub").is_file())
            self.assertFalse(list(book_dir.glob("*-vi.epub")))
            self.assertEqual(list((book_dir / "chapters").glob("01_*")), [])
            ch2_files = list((book_dir / "chapters").glob("02_*chap2*-en.epub"))
            self.assertEqual(len(ch2_files), 1)
            prog = json.loads((book_dir / "progress.json").read_text(encoding="utf-8"))
            self.assertEqual([(c["index"], c["status"]) for c in prog["chapters"]], [(2, "done")])


if __name__ == "__main__":
    unittest.main()
