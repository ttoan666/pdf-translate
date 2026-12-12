"""Tests for offline Chromium typography and Vision page checkpoints."""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image
import pymupdf

from batch_translate import TranslationIssue, parse_page_ranges
from pdf2zh_worker import check_segment
from pdf_layout import prepare_pdf, protected_regions, restore_page_regions

from pdf_deep_render import ChromiumRenderer, layout_presets, localize_math_connectives, normalize_math_delimiters
from pdf_deep_worker import RequestFailed, read_vision_page


class DeepLayoutTests(unittest.TestCase):
    def test_shared_page_selection(self):
        self.assertEqual(parse_page_ranges("2-4", 7), [(2, 4)])
        self.assertEqual(parse_page_ranges("4, 2-3, 3", 7), [(2, 4)])
        for invalid in ("0-4", "4-2", "2-8", "2:4"):
            with self.subTest(invalid=invalid), self.assertRaises(TranslationIssue):
                parse_page_ranges(invalid, 7)

    def test_fast_preserves_citations_and_compound_acronyms(self):
        source = "This is the CLF-CBF method in [1, 3–5]."
        valid = "Đây là phương pháp CLF-CBF trong [1,3–5]."
        self.assertIsNone(check_segment(source, valid, "en", "vi")[1])
        self.assertEqual(check_segment(source, valid.replace("3–5", "3–6"))[1], "changed_citation")
        self.assertEqual(check_segment(source, valid.replace("CLF-CBF", "CLF và CBF"))[1], "changed_acronym")

    def test_fast_keeps_wide_figure_labels_out_of_caption_translation(self):
        with TemporaryDirectory() as temporary, pymupdf.open() as original:
            page = original.new_page(width=612, height=792)
            box = pymupdf.Rect(65, 90, 547, 245)
            page.draw_rect(box, color=(0, 0, 1))
            page.insert_text((85, 120), "Original plot label")
            page.insert_text((65, 264), "Fig. 1. Policy performance.")
            for x in (55, 326):
                for y in range(300, 530, 14):
                    page.insert_text((x, y), "The control input is computed at each step.")
            self.assertEqual(protected_regions(page), [("figure", box)])
            src, prepared = (Path(temporary) / name for name in ("src.pdf", "prepared.pdf"))
            original.save(src)
            changed, regions = prepare_pdf(src, prepared)
            self.assertTrue(changed)
            with pymupdf.open(prepared) as target:
                self.assertNotIn("Original plot label", target[0].get_text())
                self.assertIn("Fig. 1. Policy performance.", target[0].get_text())
                restore_page_regions(original, target[0], 0, regions[0], False)
                self.assertIn("Original plot label", target[0].get_text())
                self.assertEqual(target[0].get_text().count("Fig. 1."), 1)

    def test_wide_figure_and_translated_caption_share_a_column_span(self):
        with TemporaryDirectory() as temporary, ExitStack() as stack:
            figure = Path(temporary) / "plot.png"
            Image.new("RGB", (402, 129), "#356cb5").save(figure, dpi=(60, 60))
            renderer = ChromiumRenderer(stack, Path.home() / ".cache/babeldoc/fonts")
            paragraph = "Kết quả cho thấy bộ điều khiển giữ hệ trong tập an toàn. " * 5
            markdown = "\n\n".join(["[[FIGURE_001]]", r"**Hình 1.** Quỹ đạo của $x_1$.",
                                      paragraph, paragraph, paragraph])
            data, errors = renderer.render(markdown, {"[[FIGURE_001]]": figure},
                                           pymupdf.Rect(0, 0, 612, 792), two_columns=True)
            self.assertEqual(errors, 0)
            self.assertEqual(renderer.page.locator("figure.wide > figcaption").count(), 1)
            self.assertEqual(renderer.page.locator("figcaption .katex").count(), 1)
            self.assertEqual(renderer.page.locator("figure.wide").evaluate(
                "(node) => getComputedStyle(node).columnSpan"), "all")
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                self.assertEqual(len(pdf), 1)
                page = pdf[0]
                image = pymupdf.Rect(page.get_image_info()[0]["bbox"])
                caption = page.search_for("Hình 1.")[0]
                self.assertAlmostEqual(image.width, 482, delta=2)
                self.assertLess(image.x0, 305)
                self.assertGreater(image.x1, 305)
                self.assertLessEqual(image.y1, caption.y0)
                self.assertLess(caption.y0 - image.y1, 15)

    def test_ieee_paragraph_and_heading_styles(self):
        markdown = r"""# Tựa đề

## IV. Kết quả

Ngay sau tiêu đề.

Đoạn văn mới.

Câu dẫn cho phương trình
\[
x=y
\]

Ngay sau công thức.

**Lưu ý.** Đây là lời mở đầu.

Ngay sau lời mở đầu.

Đoạn mới có một cụm **in đậm** giữa câu.
"""
        with ExitStack() as stack:
            renderer = ChromiumRenderer(stack, Path.home() / ".cache/babeldoc/fonts")
            _, errors = renderer.render(markdown, {}, pymupdf.Rect(0, 0, 612, 792), two_columns=True)
            self.assertEqual(errors, 0)
            self.assertEqual(renderer.page.locator("main").evaluate("(el) => getComputedStyle(el).columnCount"), "2")
            self.assertEqual(renderer.page.locator(".roman-heading").evaluate("(el) => getComputedStyle(el).textAlign"), "center")
            styles = renderer.page.locator("p").evaluate_all("""(nodes) => nodes.map(node => {
                const style = getComputedStyle(node);
                return [parseFloat(style.textIndent) / parseFloat(style.fontSize), style.textAlign, style.breakAfter];
            })""")
            self.assertEqual([indent for indent, _, _ in styles], [0, 1.25, 1.25, 0, 0, 0, 1.25])
            self.assertEqual({align for _, align, _ in styles}, {"justify"})
            self.assertEqual(styles[2][2], "avoid")

    def test_ieee_margin_fallback(self):
        rect = pymupdf.Rect(0, 0, 612, 792)
        self.assertEqual([preset[-2:] for preset in layout_presets(rect, True)], [(38, 40), (32, 34), (27, 28)])
        with ExitStack() as stack:
            renderer = ChromiumRenderer(stack, Path.home() / ".cache/babeldoc/fonts")
            markdown = "\n\n".join(["Đây là một đoạn thử dàn trang IEEE. " * 4] * 80)
            data, _ = renderer.render(markdown, {}, rect, two_columns=True)
            self.assertEqual(renderer.page.locator("body").evaluate("(el) => getComputedStyle(el).padding"), "37.3333px 36px")
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                self.assertEqual(len(pdf), 1)

    def test_math_delimiters_and_vietnamese_connectives(self):
        source = r"\(x \text{ and } y\) và \[z=1 \text{where} x=2 \text{if} y>1 \text{for all} i\]"
        code = "\n\n" + chr(96) + r"\(\text{and}\)" + chr(96)
        expected = r"$x \verb| và | y$ và " + "$$\n" + r"z=1 \verb|trong đó| x=2 \verb|nếu| y>1 \verb|với mọi| i" + "\n$$"
        actual = localize_math_connectives(normalize_math_delimiters(source + code))
        self.assertEqual(actual, expected + code)
        with ExitStack() as stack:
            renderer = ChromiumRenderer(stack, Path.home() / ".cache/babeldoc/fonts")
            _, errors = renderer.render(actual, {}, pymupdf.Rect(0, 0, 612, 792))
            self.assertEqual(errors, 0)
            math = " ".join(" ".join(renderer.page.locator(".math-source").all_text_contents()).split())
            for phrase in ("và", "trong đó", "nếu", "với mọi"):
                self.assertIn(phrase, math)
            self.assertNotIn(r"\text", math)

    def test_bad_vision_page_does_not_replace_checkpoint(self):
        figure = "[[FIGURE_001]]"
        valid = f"Original text.\n\n{figure}"
        with TemporaryDirectory() as temp, pymupdf.open() as doc, patch("pdf_deep_worker.worker_event") as event:
            checkpoint = Path(temp) / "page_002.src.md"
            doc.new_page()
            page = doc.new_page()
            reader = Mock()
            reader.request.side_effect = ["", "No figure marker.", valid]
            args = (reader, checkpoint, page, b"png", {figure: Path(temp) / "image.png"}, figure)
            with self.assertRaises(RequestFailed):
                read_vision_page(*args)
            self.assertFalse(checkpoint.exists())
            self.assertIn("Trang 2", event.call_args.kwargs["message"])
            self.assertEqual(read_vision_page(*args), valid)
            self.assertEqual(read_vision_page(*args), valid)
            self.assertEqual(reader.request.call_count, 3)
