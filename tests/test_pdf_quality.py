"""Regression coverage for contextual prompts and positions in PDF output."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Timer
import unittest

import pymupdf

from pdf2zh_worker import INPUT_MARKER, SINGLE_MARKER, audited_pdf_request, ensure_newline_spacing, format_pdf_response, keep_pdf_literal
from pdf_layout import prepare_pdf, restore_pdf
from pdf_layout_runtime import InlineFormula, formula_token, inline_formula_parts
from pdf_quality import MATH_RENDER_FAILURE, columns, glyphs, inspect_page, inspect_reflow, paragraph_bands, quality_gate, rewrap_overflow
from translation_quality import english_prose, has_vietnamese_diacritics, language_issue, normalize
from test_engine_runtime import finish, worker
from test_translation import FAKE_KEY, ROOT, api, configure, fixture


class PDFQualityTests(unittest.TestCase):
    def test_language_filter_ignores_acronyms_names_urls_and_code(self):
        self.assertFalse(english_prose("RL, CBF, CLF, QP, LLM and API."))
        self.assertFalse(english_prose("https://example.com/the-and-or/api/v1"))
        self.assertFalse(english_prose("the-and-or-api.example.com/v1"))
        self.assertEqual(normalize("Read `model.predict(x)` at https://example.com/api"),
                         "read at")
        self.assertIsNone(language_issue("Ada Lovelace and Alan Turing",
                                         "Ada Lovelace và Alan Turing"))
        self.assertIsNone(language_issue(
            "The RL method of Ada Lovelace uses the API at https://example.com/api.",
            "Phương pháp RL của Ada Lovelace dùng API tại https://example.com/api.",
        ))
        self.assertFalse(english_prose("if ready and valid:\n    return model.predict(x)"))

    def test_retry_only_unresolved_batch_items_and_gate_cache_admission(self):
        items = [
            {"id": 1, "input": "The model learns a function from the training data."},
            {"id": 2, "input": "The objective is evaluated on new data with {v4}."},
            {"id": 3, "input": "if ready and valid:"},
        ]
        prompt = INPUT_MARKER + json.dumps(items)
        calls = []

        def reply(request):
            payload = json.loads(request.rpartition(INPUT_MARKER)[-1])
            calls.append([item["id"] for item in payload])
            if len(calls) == 1:
                return json.dumps([{"id": 2, "output": items[1]["input"],
                                    }, {"id": 1, "output": "Mô hình học một hàm từ dữ liệu huấn luyện."}])
            return json.dumps([{"id": 2, "output": "Hàm mục tiêu được đánh giá trên dữ liệu mới với {v4}."}])

        result, valid = audited_pdf_request(prompt, reply)
        self.assertEqual(calls, [[1, 2], [2]])
        self.assertTrue(valid)
        self.assertIn("{v4}", json.loads(result)[1]["output"])
        self.assertEqual(json.loads(result)[2]["output"], items[2]["input"])
        fallback, valid = audited_pdf_request(prompt, lambda _: '[]')
        self.assertFalse(valid)
        self.assertEqual(json.loads(fallback)[1]["output"], items[1]["input"])

    def test_english_clauses_are_detected_around_math_and_inside_vietnamese(self):
        self.assertTrue(has_vietnamese_diacritics("Đ và việt"))
        self.assertFalse(has_vietnamese_diacritics("η, ε, Δ – ∀ β"))
        for source, target, expected in (
            ("where {v0} is", "where η is", "unchanged_prose"),
            ("with {v0} defined in (3)", "with ε defined in (3)", "unchanged_prose"),
            ("The result is obtained from the training data.",
             "Giá trị η is obtained from the training data.", "mixed_english_prose"),
            ("The result is obtained from the training data.",
             "Kết quả thu được từ dữ liệu huấn luyện, with ε defined in (3).", "mixed_english_prose"),
            ("The result is obtained from the training data.",
             "The result Δ is obtained from the training data –", "unchanged_prose"),
        ):
            with self.subTest(target=target):
                self.assertEqual(language_issue(source, target), expected)
        self.assertIsNone(language_issue("with {v0} defined in (3)", "với {v0} được định nghĩa trong (3)"))
        self.assertFalse(keep_pdf_literal("where {v0} is"))
        self.assertFalse(keep_pdf_literal("with {v0} defined in (3)"))

    def test_batch_falls_back_to_one_segment_repair_after_two_invalid_answers(self):
        entries = [{"id": 4, "input": "With {v0} defined in (3)."},
                   {"id": 5, "input": "The model learns a function from the training data."}]
        calls = []

        def provider(prompt):
            calls.append(prompt)
            if SINGLE_MARKER in prompt:
                self.assertIn("invalid_placeholders", prompt)
                self.assertTrue(prompt.endswith(entries[0]["input"]))
                return "Với {v0} được định nghĩa trong (3)."
            return json.dumps([{"id": 4, "output": "Với biến được định nghĩa trong (3)."},
                               *([{"id": 5, "output": "Mô hình học một hàm từ dữ liệu huấn luyện."}]
                                 if len(calls) == 1 else [])])

        response, cacheable = audited_pdf_request(INPUT_MARKER + json.dumps(entries), provider)
        self.assertEqual(len(calls), 3)
        self.assertEqual(json.loads(calls[1].rpartition(INPUT_MARKER)[-1]), [entries[0]])
        self.assertTrue(cacheable)
        self.assertEqual(json.loads(response)[0]["output"], "Với {v0} được định nghĩa trong (3).")

    def test_real_pdf_cache_only_reuses_validated_response(self):
        from batch_translate import Provider, cli_config, run_cli
        from uuid import uuid4

        english = "The model learns a function from the training data."
        vietnamese = "Mô hình học một hàm từ dữ liệu huấn luyện."
        valid = False

        def reply(messages, default):
            body = messages[-1]["content"]
            if INPUT_MARKER in body:
                return json.dumps([{"id": item["id"], "output": vietnamese if valid else item["input"]}
                                   for item in json.loads(body.rpartition(INPUT_MARKER)[-1])], ensure_ascii=False)
            if SINGLE_MARKER in body and english in body:
                return vietnamese if valid else english
            return default

        with TemporaryDirectory() as temporary, api(content_override=reply) as (port, calls, _):
            root = Path(temporary)
            source = root / "book.pdf"
            with pymupdf.open() as doc:
                doc.new_page().insert_text((45, 80), english)
                doc.save(source)
            config = cli_config({"translation": {"lang_in": "en", "lang_out": "vi",
                                 "ignore_cache": False, "no_auto_extract_glossary": True},
                                 "pdf": {"skip_scanned_detection": True}}, {})
            provider = Provider("Mock", f"http://127.0.0.1:{port}/mock/v1", f"qa-cache-{uuid4()}", 50, FAKE_KEY)
            for attempt in range(3):
                valid = attempt > 0
                calls.clear()
                out = root / str(attempt)
                out.mkdir()
                self.assertIsNone(run_cli(root, source, out, config, provider, "mono", []))
                report = json.loads((out / "quality.json").read_text())
                with pymupdf.open(next(out.glob("*.mono.pdf"))) as result:
                    self.assertIn(vietnamese if valid else english, result[0].get_text())
                self.assertEqual(report["needs_review"], not valid)
                paragraph_requests = [prompt for _, prompt in calls if english in prompt]
                if attempt == 2:
                    self.assertEqual(paragraph_requests, [])
                else:
                    self.assertTrue(paragraph_requests)

    def test_batch_validation_preserves_formula_count_style_and_ids(self):
        for connector in ("in", "or", "as", "of"):
            self.assertFalse(keep_pdf_literal(f"{{v8}} {connector} {{v9}}"))
        self.assertTrue(keep_pdf_literal("{v1} + {v2}"))
        self.assertTrue(keep_pdf_literal("if ready and valid:"))
        token = formula_token(1)
        inputs = ["The estimate {v1} and " + token, "The model with {v3}", "Other {v4}",
                  "A <style id='3'>citation</style> and {v5}"]
        prompt = INPUT_MARKER + json.dumps([{"id": i, "input": text} for i, text in enumerate(inputs)])
        result = json.loads(format_pdf_response(prompt, json.dumps([
            {"id": 0, "output": f"Ước lượng {' '.join(token)} và {{ v1 }}"},
            {"id": 1, "output": "Mô hình {v3} {v3}"},
            {"id": 2, "output": "Sai {v99}"}, {"id": 2, "output": "Đúng {v4}"},
            {"id": 3, "output": "Một trích dẫn và {v5}"}, {"id": 99, "output": "unexpected"},
        ])))
        self.assertEqual([item["output"] for item in result],
                         [f"Ước lượng {token} và {{v1}}", *inputs[1:]])

    def test_inline_detector_rejects_display_math_with_roman_punctuation(self):
        def span(text, font, x, baseline):
            return {"text": text, "font": font, "origin": (x, baseline),
                    "bbox": (x, baseline - 7, x + 8, baseline + 2), "size": 10}

        middle = [span("ˆ", "CMR10", 29, 10), span("V", "CMMI10", 28, 13),
                  span("ε", "CMMI7", 36, 16)]
        display = {"spans": [span("=", "CMR10", 12, 13), *middle, span("(θ)", "CMR7", 46, 13)]}
        prose = {"spans": [span("The estimate", "TimesRoman", 10, 13), *middle,
                           span("is useful", "TimesRoman", 50, 13)]}
        self.assertEqual(len(list(inline_formula_parts([display, prose]))), 1)

    def test_qa_retains_only_the_damaged_page_and_its_art(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            paths = [root / name for name in ("source.pdf", "broken.pdf", "checked.pdf")]
            with pymupdf.open() as original, pymupdf.open() as translated:
                for index in range(2):
                    page = original.new_page(width=300, height=350)
                    page.insert_text((40, 45), f"Original text on page {index}", fontsize=11)
                    page.draw_rect(pymupdf.Rect(50, 100, 220, 120))
                    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10), False)
                    pixmap.clear_with(140)
                    page.insert_image(pymupdf.Rect(60, 150, 100, 190), pixmap=pixmap)
                    translated.insert_pdf(original, from_page=index, to_page=index)
                    dest = translated[index]
                    if index == 0:
                        dest.insert_text((41, 45), "Mixed text", fontname="hebo", fontsize=11)
                    else:
                        dest.insert_text((40, 245), "Translation survives", fontsize=11)
                original.save(paths[0])
                translated.save(paths[1])
            report = quality_gate(*paths)
            self.assertEqual([page["status"] for page in report], ["WARNING", "PASS"])
            self.assertIn("source_text_overlap", [f["code"] for f in report[0]["before"]])
            self.assertEqual(report[0]["actions"][-1]["action"], "retain_source_page")
            with pymupdf.open(paths[2]) as doc:
                self.assertNotIn("Mixed text", doc[0].get_text())
                self.assertIn("Translation survives", doc[1].get_text())
                self.assertEqual(len(doc[0].get_image_info()), 1)
                self.assertEqual(len(doc[0].get_drawings()), 1)

    def test_qa_ignores_isolated_glyph_contacts_and_restores_a_colliding_band(self):
        with TemporaryDirectory() as temporary, pymupdf.open() as original, pymupdf.open() as translated:
            paths = [Path(temporary) / name for name in ("source.pdf", "translated.pdf", "checked.pdf")]
            source = original.new_page(width=380, height=140)
            rendered = translated.new_page(width=380, height=140)
            english = "A model is fit to data."
            vietnamese = "Mô hình tính toán mô hình"
            inline_x = 25 + pymupdf.get_text_length(vietnamese[:-1], fontsize=10)
            for row, y in enumerate(range(25, 116, 13)):
                right = f"A distinct paragraph on the right {row}."
                source.insert_text((25, y), english, fontsize=10)
                source.insert_text((215, y), right, fontsize=10)
                rendered.insert_text((25, y), vietnamese if row == 0 else english, fontsize=10)
                rendered.insert_text((215, y), right, fontsize=10)
            for page in (source, rendered):
                page.insert_text((inline_x, 25), "x", fontsize=8)
                page.insert_text((inline_x, 45), "x", fontsize=8)
            rendered.insert_text((inline_x + 1, 45), "z", fontsize=8)
            bands = list(paragraph_bands(source, columns(source), []))
            self.assertTrue(any(band.contains(pymupdf.Point(inline_x, 22)) for band in bands))
            original.save(paths[0])
            translated.save(paths[1])

            page_report, = quality_gate(*paths)
            self.assertFalse(any("overlap" in item["code"] for item in page_report["before"]))
            self.assertEqual(page_report["status"], "PASS")
            self.assertFalse(page_report["actions"])
            with pymupdf.open(paths[2]) as checked:
                first_line = checked[0].get_text(clip=pymupdf.Rect(20, 10, 180, 28))
                self.assertIn(vietnamese, first_line)
                self.assertNotIn(english, first_line)

            right_translation = "Thông tin bổ sung."
            rendered.insert_text((26, 64), "A different model", fontname="hebo", fontsize=10)
            rendered.insert_text((215, 125), right_translation, fontsize=10, fontname="noto",
                                 fontfile=Path.home() / ".cache/babeldoc/fonts/NotoSerif-Regular.ttf")
            damaged = paths[1].with_name("damaged.pdf")
            translated.save(damaged)
            repaired, = quality_gate(paths[0], damaged, paths[2])
            self.assertIn("source_text_overlap", {item["code"] for item in repaired["before"]})
            self.assertEqual([item["action"] for item in repaired["actions"]], ["retain_source_region"])
            with pymupdf.open(paths[2]) as checked:
                self.assertIn(english, checked[0].get_text(clip=pymupdf.Rect(20, 10, 180, 28)))
                self.assertIn(right_translation, checked[0].get_text())
                self.assertNotIn("A different model", checked[0].get_text())

    def test_reflow_flags_raw_latex_and_narrow_tiny_body(self):
        with pymupdf.open() as original, pymupdf.open() as translated:
            source = original.new_page(width=612, height=792)
            rendered = translated.new_page(width=612, height=792)
            for y in range(60, 200, 16):
                for x in (40, 320):
                    source.insert_text((x, y), "The result is evaluated on several data sets.", fontsize=10)
                rendered.insert_text((248, y), "The result is evaluated on several data sets.", fontsize=5)
            rendered.insert_text((248, 250), r'$$\begin{aligned}x&=y\tag{2}$$', fontsize=5)
            findings = {entry["code"]: entry for entry in inspect_reflow(source, rendered)}
            self.assertEqual(set(findings), {"raw_latex_leak", "small_font", "excessive_shrink"})
            self.assertAlmostEqual(findings["small_font"]["rendered_pt"], 5)
            self.assertLess(findings["excessive_shrink"]["rendered_width"], 150)

    def test_reflow_warns_on_extra_height_and_formula_placeholder(self):
        with pymupdf.open() as original, pymupdf.open() as translated:
            source = original.new_page(width=612, height=792)
            rendered = translated.new_page(width=612, height=900)
            font = Path.home() / ".cache/babeldoc/fonts/NotoSerif-Regular.ttf"
            if not font.is_file():
                self.skipTest("BabelDOC serif font asset is unavailable")
            rendered.insert_text((30, 830), MATH_RENDER_FAILURE, fontname="qa_serif", fontfile=str(font))
            findings = {entry["code"]: entry["severity"] for entry in inspect_reflow(source, rendered)}
            self.assertEqual(findings, {"math_render_failed": "WARNING", "reflow_extended_page": "WARNING"})

    def test_rewrap_uses_real_serif_glyphs_and_word_boundaries(self):
        from babeldoc.const import CACHE_FOLDER

        font = Path(CACHE_FOLDER) / "fonts/NotoSerif-Regular.ttf"
        if not font.is_file():
            self.skipTest("BabelDOC serif font asset is unavailable")
        with pymupdf.open() as original, pymupdf.open() as translated:
            source = original.new_page(width=380, height=350)
            source.insert_text((25, 65), "A technical paragraph fits in the left column.", fontsize=10)
            page = translated.new_page(width=380, height=350)
            text = "Kiểm chứng dữ liệu dài và bảo toàn từ tiếng Việt ở mỗi dòng"
            page.insert_text((25, 65), text, fontname="qa_serif", fontfile=str(font), fontsize=10)
            box = pymupdf.Rect(page.get_text("dict")["blocks"][0]["lines"][0]["bbox"])
            self.assertTrue(rewrap_overflow(source, page, box, 221))
            self.assertEqual(" ".join(page.get_text().split()), text)
            self.assertLess(max(g.box.x1 for g in glyphs(page)), 221)
            self.assertEqual(inspect_page(source, page), [])

    def test_skewed_inline_formula_restores_inside_allocated_slot(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            original, stage = root / "original.pdf", root / "paper.vi.mono.pdf"
            with pymupdf.open() as doc:
                page = doc.new_page()
                page.insert_text((100, 85), "V", fontsize=12)
                page.insert_text((101, 78), "^", fontsize=8)
                page.insert_text((109, 89), "e,t", fontsize=7)
                doc.save(original)
            token = formula_token(2)
            with pymupdf.open() as doc:
                page = doc.new_page()
                page.insert_text((40, 125), f"estimate {token} (32)", fontsize=12)
                page.insert_text((40, 136), "for the optimization problem", fontsize=12)
                doc.save(stage)
            output = root / "output"
            output.mkdir()
            formula = InlineFormula(pymupdf.Rect(99, 70, 119, 92), 85, 12, token)
            restore_pdf(original, stage, output, {0: [("inline", formula)]}, "mono", False, False, True)
            with pymupdf.open(output / stage.name) as result:
                page = result[0]
                self.assertNotIn(token, page.get_text())
                self.assertIn("for the optimization problem", page.get_text())
                estimate = page.search_for("estimate")[0]
                reference = page.search_for("(32)")[0]
                mark, base, index = (page.search_for(label)[0] for label in ("^", "V", "e,t"))
                for fragment in (mark, base, index):
                    self.assertGreaterEqual(fragment.x0, estimate.x1)
                    self.assertLessEqual(fragment.x1, reference.x0)
                self.assertLess(mark.y1, base.y1)
                self.assertGreater(index.y1, base.y1)

    def test_rendered_vietnamese_list_words_and_colored_link(self):
        def reply(text):
            return (text.replace("First list item", "Mục kiểm chứng thứ nhất")
                    .replace("Second list item", "Mục kiểm chứng thứ hai")
                    .replace("A small test line fits here", "Đây là dòng kiểm chứng ngắn với bộ nhớ"))

        def mock(messages, default):
            prompt = messages[-1]["content"]
            if INPUT_MARKER in prompt:
                entries = json.loads(prompt.rpartition(INPUT_MARKER)[-1])
                return json.dumps([{"id": item["id"], "output": reply(item["input"])} for item in entries],
                                  ensure_ascii=False)
            if SINGLE_MARKER in prompt:
                return reply(prompt.rpartition(SINGLE_MARKER)[-1].strip())
            return default

        with TemporaryDirectory() as tmp, api(content_override=mock) as (port, _, _):
            root = Path(tmp)
            fixture(root, 1)
            source = root / "paper.pdf"
            with pymupdf.open() as doc:
                page = doc.new_page(width=360, height=450)
                page.insert_text((60, 80), "1) First list item")
                page.insert_text((60, 96), "2) Second list item")
                page.insert_text((60, 145), "A small test line fits here")
                page.insert_text((60, 162), "with results shown below")
                page.insert_text((60, 255), "For background see")
                page.insert_text((161, 255), "[1]", color=(0, 0, 1))
                page.insert_text((181, 255), "for related work.")
                page.insert_link({"kind": pymupdf.LINK_URI, "from": page.search_for("[1]")[0],
                                  "uri": "https://example.test/reference"})
                page.insert_text((60, 280), "Another reference is")
                page.insert_text((161, 280), "[2]", color=(0, 0, 1))
                page.insert_link({"kind": pymupdf.LINK_GOTO, "from": page.search_for("[2]")[0],
                                  "page": 0, "to": pymupdf.Point(60, 96)})
                doc.save(source)
            configure(root, port, [("primary", "free", FAKE_KEY)])
            with worker(root, source, mode="both") as child:
                events = finish(child)
            self.assertEqual(events[-1]["event"], "done", events)
            output = Path(events[-1]["path"])
            mono = next(output.glob("*-vi-full.pdf"))
            dual = next(output.glob("*-dual-full.pdf"))
            with pymupdf.open(mono) as doc:
                page = doc[0]
                self.assertLess(page.search_for("1)")[0].y0, page.search_for("2)")[0].y0)
                self.assertNotRegex(page.get_text(), r"kiểm\s+ch\s*\n\s*ứng")
                self.assertIn("kiểm chứng", " ".join(page.get_text().split()))
            for path in (mono, dual):
                with self.subTest(output=path.name), pymupdf.open(path) as doc:
                    pages = [doc[0]] if doc.page_count == 1 else list(doc)
                    for page in pages:
                        links = page.get_links()
                        for citation in page.search_for("[1]"):
                            self.assertTrue(any(link.get("uri") == "https://example.test/reference"
                                                and link["from"].intersects(citation) for link in links))
                        for citation in page.search_for("[2]"):
                            self.assertTrue(any(link.get("page") == page.number
                                                and link["from"].intersects(citation) for link in links))
                        colors = [span["text"] for block in page.get_text("dict")["blocks"]
                                  for line in block.get("lines", ()) for span in line["spans"]
                                  if span["color"] == 255]
                        for citation in ("[1]", "[2]"):
                            self.assertIn(citation, " ".join(colors))

    def test_contextual_glossary_reaches_the_worker(self):
        sentences = {
            "CPU and memory": "CPU và bộ nhớ",
            "save or cancel": "lưu hoặc hủy",
            "AND gate": "cổng AND",
            "OR gate": "cổng OR",
            "CPU AND MEMORY": "CPU VÀ BỘ NHỚ",
            "Combine an AND gate and an OR gate.": "Kết hợp một cổng AND và một cổng OR.",
            "Use gradient descent on the training set to reduce the loss function.":
                "Dùng hạ gradient trên tập huấn luyện để giảm giá trị của hàm mất mát.",
        }
        code = "if ready and valid:"
        translated_inputs = []

        def translate(text):
            normalized = " ".join(text.split())
            translated_inputs.append(normalized)
            return sentences.get(normalized, text)

        def response(messages, default):
            prompt = messages[-1]["content"]
            if INPUT_MARKER in prompt:
                entries = json.loads(prompt.rpartition(INPUT_MARKER)[-1])
                return json.dumps([{"id": entry["id"], "output": translate(entry["input"])}
                                   for entry in entries], ensure_ascii=False)
            if SINGLE_MARKER in prompt:
                return translate(prompt.rpartition(SINGLE_MARKER)[-1].strip())
            return default

        with TemporaryDirectory() as tmp, api(content_override=response) as (port, calls, _):
            root = Path(tmp)
            fixture(root, 1)
            shutil.copyfile(ROOT / "glossary.csv", root / "glossary.csv")
            source = root / "context.pdf"
            with pymupdf.open() as doc:
                page = doc.new_page()
                for index, text in enumerate((*sentences, code)):
                    page.insert_text((60, 90 + index * 55), text, fontname="cour" if text == code else "hebo",
                                     fontsize=11)
                doc.save(source)
            configure(root, port, [("primary", "free", FAKE_KEY)])
            with worker(root, source) as child:
                events = finish(child)
            self.assertEqual(events[-1]["event"], "done", events)
            self.assertNotIn(code, translated_inputs)
            for text in sentences:
                self.assertIn(text, translated_inputs)
            with pymupdf.open(events[-1]["primary_file"]) as result:
                fonts = [font[3] for font in result[0].get_fonts()]
                self.assertTrue(any("Noto Serif" in font for font in fonts), fonts)
                normalized = " ".join(result[0].get_text().split())
                for target in (*sentences.values(), code):
                    self.assertIn(target.casefold(), normalized.casefold())
            prompts = "\n".join(prompt for _, prompt in calls)
            self.assertIn("IT, AI or engineering textbook", prompts)
            self.assertIn("supplied glossary", prompts)
            self.assertIn("concise, natural academic Vietnamese", prompts)
            self.assertIn("RL, CBF, CLF, QP, LLM, API", prompts)
            self.assertIn("Preserve line breaks", prompts)
            self.assertRegex(prompts, r"(?i)\|\s*gradient descent\s*\|\s*hạ gradient\s*\|")
            glossary = (ROOT / "glossary.csv").read_text()
            self.assertNotRegex(glossary, r"(?im)^(and|or|not),")

    def test_vietnamese_newline_spacing_guard(self):
        self.assertEqual(ensure_newline_spacing("Mục một.\n2) Mục hai."), "Mục một. \n2) Mục hai.")
        self.assertEqual(ensure_newline_spacing("Mục một. \n2) Mục hai."), "Mục một. \n2) Mục hai.")
        batch_prompt = "Header" + INPUT_MARKER + '\n[{"id": 1, "input": "Item one.\\n2) Item two."}]'
        batch_reply = json.dumps([{"id": 1, "output": "Ý một.\n2) Ý hai."}], ensure_ascii=False)
        parsed = json.loads(format_pdf_response(batch_prompt, batch_reply))
        self.assertEqual(parsed, [{"id": 1, "output": "Ý một. \n2) Ý hai."}])

    def test_regions_restore_table_cells_and_bit_positions(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            original, clean = root / "source.pdf", root / "clean.pdf"
            rendered = root / "book.vi.mono.pdf"
            with pymupdf.open() as doc:
                page = doc.new_page()
                page.insert_text((160, 70), "Table 1.3 Test table")
                for y in (81, 104, 126, 149):
                    page.draw_line((132, y), (420, y))
                page.insert_text((171, 98), "System")
                page.insert_text((290, 98), "Range")
                page.insert_text((171, 119), "Unsigned")
                page.insert_text((280, 119), "[0, 2^N - 1]")
                page.insert_text((171, 143), "Two's Complement")
                page.insert_text((280, 143), "[-8, 7]")
                page.draw_line((110, 180), (450, 180))
                for number in range(8):
                    x = 130 + 32 * number
                    page.draw_line((x, 180), (x, 187))
                    page.insert_text((x - 4, 202), str(number), fontsize=9)
                    page.insert_text((x - 9, 222), f"{number:04b}", fontsize=9)
                page.insert_text((160, 250), "Figure 1.11 Number line")
                doc.save(original)
            changed, regions = prepare_pdf(original, clean)
            self.assertTrue(changed)
            self.assertEqual([kind for kind, _ in regions[0]], ["table", "figure"])
            with pymupdf.open(clean) as stage:
                self.assertNotIn("0000", stage[0].get_text())
                self.assertNotIn("Unsigned", stage[0].get_text())
                stage.save(rendered)
            output = root / "output"
            output.mkdir()
            restore_pdf(original, rendered, output, regions, "both", True, False, True)
            self.assertEqual({path.name for path in output.iterdir()}, {"book.vi.dual.pdf", "book.vi.mono.pdf"})
            with pymupdf.open(original) as src, pymupdf.open(output / "book.vi.mono.pdf") as mono:
                before = {w[4]: w[:4] for w in src[0].get_text("words") if re.fullmatch(r"[01]{4}", w[4])}
                after = {w[4]: w[:4] for w in mono[0].get_text("words") if re.fullmatch(r"[01]{4}", w[4])}
                self.assertEqual(set(before), set(after))
                for label in before:
                    for old, new in zip(before[label], after[label]):
                        self.assertAlmostEqual(old, new, places=2)
                mono_raw = mono[0].get_text()
                mono_text = " ".join(mono_raw.split())
                self.assertIn("[0, 2^N - 1]", mono_text)
                self.assertEqual(mono_raw.count("0000"), 1)
                if Path("/System/Library/Fonts/Supplemental/Arial.ttf").exists():
                    self.assertIn("Hệ", mono_text)
                    self.assertIn("Phạm vi", mono_text)
                    self.assertIn("Không dấu", mono_text)
                    self.assertIn("Mã bù hai", mono_text)
                    self.assertNotIn("Two's Complement", mono_text)
            with pymupdf.open(output / "book.vi.dual.pdf") as dual:
                self.assertEqual(len(dual), 2)
                self.assertIn("Two's Complement", dual[0].get_text())

    def _run_batch(self, root, args, stop_on_event=None):
        cmd = [sys.executable, str(ROOT / "batch_translate.py"), "--root", str(root), *args]
        if stop_on_event is None:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            stdout, stderr = done.stdout, done.stderr
        else:
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
                timer = Timer(180, child.kill)
                timer.start()
                lines = []
                try:
                    for line in child.stdout:
                        lines.append(line)
                        event = json.loads(line)
                        stop_on_event(event)
                    stderr = child.stderr.read()
                finally:
                    timer.cancel()
                stdout = "".join(lines)
        self.assertNotIn(FAKE_KEY, stdout + stderr)
        self.assertEqual(stderr, "")
        events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        self.assertTrue(events)
        return events

    def test_inspect_doc_pdf_and_epub(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            pdf_path = fixture(root, 8, toc=[[1, "Part One", 1], [1, "Part Two", 5]])
            pdf_events = self._run_batch(root, ["--action", "inspect-doc", "--file", str(pdf_path)])
            self.assertEqual(pdf_events[-1]["event"], "inspect-doc")
            self.assertEqual(pdf_events[-1]["format"], "pdf")
            self.assertEqual(pdf_events[-1]["pages"], 8)
            self.assertEqual([c["startPage"] for c in pdf_events[-1]["chapters"]], [1, 5])

            from test_epub import epub_fixture

            epub_path = epub_fixture(root)
            epub_events = self._run_batch(root, ["--action", "inspect-doc", "--file", str(epub_path)])
            self.assertEqual(epub_events[-1]["event"], "inspect-doc")
            self.assertEqual(epub_events[-1]["format"], "epub")
            self.assertEqual(epub_events[-1]["pages"], 2)
            self.assertEqual(len(epub_events[-1]["chapters"]), 2)

    def test_pdf_page_range_pause_cancel_and_chapter_skip(self):
        with TemporaryDirectory() as temp, api() as (port, requests, replies):
            root = Path(temp)
            toc = [[1, "Ch 1", 1], [1, "Ch 2", 3], [1, "Ch 3", 6]]
            path = fixture(root, 8, toc=toc)
            configure(root, port, [("primary", "free", FAKE_KEY)])
            stop = root / "stop"

            # 1) Translate only pages 1-5 (`Ch 1` + `Ch 2`), never touching pages 6-8
            events = self._run_batch(
                root,
                ["--file", str(path), "--output-mode", "mono", "--stop", str(stop),
                 "--lang-in", "en", "--lang-out", "vi", "--pages", "1-5"],
            )
            self.assertEqual(events[-1]["event"], "done", events)
            full_pdf = root / "output" / "Sách kỹ thuật mẫu" / "Sách kỹ thuật mẫu-vi-full.pdf"
            with pymupdf.open(full_pdf) as merged:
                self.assertEqual(len(merged), 5)
            self.assertTrue(any("PAGE-001" in p for _, p in requests))
            self.assertTrue(any("PAGE-005" in p for _, p in requests))
            self.assertFalse(any("PAGE-006" in p or "PAGE-007" in p or "PAGE-008" in p for _, p in requests))

            # 2) Pause after chapter 1 on a fresh temp root, then cancel via `cancel` payload
            root2 = Path(temp) / "cancel_case"
            root2.mkdir()
            path2 = fixture(root2, 8, toc=toc)
            configure(root2, port, [("primary", "free", FAKE_KEY)], batch=50)
            stop2 = root2 / "stop"
            requests.clear()

            paused = self._run_batch(
                root2,
                ["--file", str(path2), "--output-mode", "mono", "--stop", str(stop2),
                 "--lang-in", "en", "--lang-out", "vi", "--pages", "1-5"],
                stop_on_event=lambda ev: stop2.touch() if ev.get("event") == "checkpoint" and ev.get("chapters_done") == 1 else None,
            )
            self.assertEqual(paused[-1]["event"], "paused", paused)
            self.assertEqual(paused[-1]["chapters_done"], 1)
            self.assertEqual(paused[-1]["chapters_total"], 2)

            stop2.unlink()
            replies["primary"] = lambda prompt: (stop2.write_bytes(b"cancel"), (200, ""))[1] if "PAGE-003" in prompt else (200, "")
            cancelled = self._run_batch(
                root2,
                ["--file", str(path2), "--output-mode", "mono", "--stop", str(stop2),
                 "--lang-in", "en", "--lang-out", "vi", "--pages", "1-5"],
            )
            self.assertEqual(cancelled[-1]["event"], "cancelled", cancelled)
            prog2 = json.loads((root2 / "output" / "Sách kỹ thuật mẫu" / "progress.json").read_text(encoding="utf-8"))
            self.assertEqual(prog2["status"], "cancelled")

            # 3) Skip Chapter 1 explicitly via `--skip-chapters` on a 2-chapter PDF
            root3 = Path(temp) / "skip_case"
            root3.mkdir()
            path3 = fixture(root3, 2, toc=[[1, "Chapter 1", 1], [1, "Chapter 2", 2]])
            configure(root3, port, [("primary", "free", FAKE_KEY)])
            stop3 = root3 / "stop"
            replies.clear()
            requests.clear()

            skipped_events = self._run_batch(
                root3,
                ["--file", str(path3), "--output-mode", "mono", "--stop", str(stop3),
                 "--lang-in", "en", "--lang-out", "vi", "--skip-chapters", "01_Chapter_1"],
            )
            self.assertEqual(skipped_events[-1]["event"], "done", skipped_events)
            self.assertFalse(any("PAGE-001" in p for _, p in requests))
            self.assertTrue(any("PAGE-002" in p for _, p in requests))
            prog3 = json.loads((root3 / "output" / "Sách kỹ thuật mẫu" / "progress.json").read_text(encoding="utf-8"))
            self.assertEqual([c["status"] for c in prog3["chapters"]], ["skipped", "done"])
            with pymupdf.open(root3 / "output" / "Sách kỹ thuật mẫu" / "Sách kỹ thuật mẫu-vi-full.pdf") as merged3:
                self.assertEqual(len(merged3), 1)
