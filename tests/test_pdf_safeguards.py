"""Exercise the final PDF, including glyphs outside the default page clip."""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import pymupdf

from batch_translate import pdf_review_summary, pdf_translation_coverage
from pdf2zh_worker import INPUT_MARKER, check_segment, render_script_forms, restore_local_terms, translation_request
from pdf_deep_render import ChromiumRenderer, PageLayoutError
from pdf_deep_worker import translate_pdf
from pdf_deep_worker import ProtectedMarkdown, read_vision_page, missing_marker_equations, SOURCE_PAGE_FALLBACK, layer_one
from pdf_diagnostics import paragraph_fingerprint, segment_result
from pdf_layout_runtime import intact_prose_boxes, native_box, numbered_equations, protected_equations, script_spellings
from pdf_quality import quality_gate, glyphs, inspect_page

FONTS = Path.home() / ".cache/babeldoc/fonts"
SERIF = FONTS / "NotoSerif-Regular.ttf"


class CoverageTests(unittest.TestCase):
    def test_connection_probe_is_not_a_paragraph_even_if_factory_raises(self):
        from types import SimpleNamespace
        from pdf2zh_next.translator import utils
        from pdf2zh_next.translator.base_translator import BaseTranslator
        from pdf2zh_worker import install_pdf_literal_protection

        translator = SimpleNamespace(ignore_cache=True)
        requests = []

        def send(instance, text, *args):
            requests.append(text)
            return "Xin chào"

        def factory(fail=False):
            BaseTranslator.translate(translator, "Hello", ignore_cache=True)
            if fail:
                raise RuntimeError("provider offline")
            return translator

        with (patch.object(utils, "_create_translator_instance", factory),
              patch.object(BaseTranslator, "translate", send),
              patch.object(BaseTranslator, "llm_translate", BaseTranslator.llm_translate),
              patch("pdf2zh_worker.segment_result") as record):
            install_pdf_literal_protection()
            self.assertIs(utils._create_translator_instance(), translator)
            with self.assertRaises(RuntimeError):
                utils._create_translator_instance(fail=True)
            record.assert_not_called()
            self.assertEqual(BaseTranslator.translate(translator, "Hello", ignore_cache=True), "Xin chào")
            record.assert_called_once_with("translated", None, "Hello", "Xin chào")
            self.assertEqual(requests, ["Hello"] * 3)

    def test_coverage_retains_different_signs_indices_and_page_numbers(self):
        with patch("pdf_diagnostics.append_record") as append:
            for text in ("Notes / 01", "Notes / 02", "Notes  / 02", "x₁ = 3", "x₂ = 3"):
                segment_result("translated", 0, text, "Đã dịch")
            segment_result("unresolved", 1, "x₂ = −3", None)
        rows = [call.args[1] for call in append.call_args_list]
        report = pdf_translation_coverage([], rows)
        self.assertEqual((report["translated"], report["untranslated"]), (4, 1))
        self.assertNotIn("Notes", json.dumps(rows))

    def test_short_fallback_is_reported_even_without_a_known_page(self):
        short = {"kind": "result", "segment_id": None, "status": "unresolved", "source_sha256": "one"}
        report = {"pages": [{"page": 1, "status": "PASS"}], "pages_to_review": [],
                  "segments": [short, short, dict(short, source_sha256="two", segment_id=0)]}
        expected = {"pages_to_review": [], "source_retained_pages": [], "unresolved_segments": 2}
        self.assertEqual(pdf_review_summary(report), expected)
        self.assertEqual(pdf_review_summary(json.loads(json.dumps(report))), expected)
        report["segments"] = [{"kind": "result", "status": "unresolved", "source_sha256": "deep-page"}]
        self.assertNotIn("unresolved_segments", pdf_review_summary(report))

    def test_translated_duplicate_does_not_hide_an_unresolved_occurrence(self):
        row = {"kind": "result", "segment_id": 0, "source_sha256": "repeat"}
        for order in (["translated", "unresolved"], ["unresolved", "translated"]):
            records = [dict(row, status=status, chapter_id=i) for i, status in enumerate(order)]
            summary = pdf_translation_coverage([], records)
            self.assertEqual(summary["unresolved_segments"], 1)
            self.assertEqual(summary["translated"], 0)
            self.assertTrue(summary["needs_review"])
            self.assertEqual(pdf_review_summary(summary)["unresolved_segments"], 1)
            deep = pdf_translation_coverage([{"status": "PASS", "deep_qa": {}, "page": 1}], records)
            self.assertEqual(deep["translated"], 1)
            self.assertNotIn("unresolved_segments", deep)


class InlineEquationTests(unittest.TestCase):
    def test_match_whole_chains_units_and_decimals_only(self):
        from pdf_layout_runtime import INLINE_EQUATION

        for expr in ("x\u00a0=\u00a0b + c", "x = 0.125MHz", "a = 9.81 m/s²", "I = −5.4 μA", "k = 3.5e-4 Hz",
                     "V = 3,4mV", "y = 2x + 3 = 7", "Δm = (30 − 21) / 3 = 3"):
            with self.subTest(expr=expr):
                self.assertEqual(INLINE_EQUATION.findall(f"Read {expr} here."), [expr])
                locked = ProtectedMarkdown(f"Read {expr} here.")
                self.assertEqual(list(locked.fragments.values()), [expr])
        for literal in ("https://example.org/x=5?q=r&y=z#t=4", "x = 3.5unknown", "x = y + coefficient",
                        "x = (b + c", "x = a^word", "x == a", "x = a = unknown", "x = a +"):
            with self.subTest(literal=literal):
                self.assertEqual(INLINE_EQUATION.findall(literal), [])

    def test_local_retry_masks_equation_ids_and_requires_an_exact_round_trip(self):
        source = "Choose ZXM003Q and ZXM004Q at 9 °C."
        message, terms = translation_request(source, [], repair=2)
        self.assertTrue(message.endswith("Choose VAR_A and VAR_B at VALUE_C."))
        real = restore_local_terms(source, "Chọn VAR_A và VAR_B ở VALUE_C.", terms)
        self.assertEqual(real, "Chọn ZXM003Q và ZXM004Q ở 9 °C.")
        self.assertIsNone(check_segment(source, real)[1])
        self.assertFalse(restore_local_terms(source, "Chọn VAR_A ở VALUE_C.", terms))
        self.assertFalse(restore_local_terms(source, "Chọn VAR_B và VAR_B ở VALUE_C.", terms))

    def test_cache_and_reporting_distinguish_two_documents_using_the_same_token(self):
        import os
        from types import SimpleNamespace
        from pdf2zh_next.translator import utils
        from pdf2zh_next.translator.base_translator import BaseTranslator
        from pdf2zh_worker import install_pdf_literal_protection

        cache, calls, records = {}, [], []
        translator = SimpleNamespace(ignore_cache=False, translate_call_count=0, translate_cache_call_count=0,
                                     cache=SimpleNamespace(get=cache.get, set=cache.__setitem__))
        raw = "Calculate ZXM000Q before the next step."
        prompt = INPUT_MARKER + json.dumps([{"id": 0, "input": raw}])
        answer = "Tính ZXM000Q trước bước tiếp theo."

        def send(instance, text, *args):
            calls.append(text)
            return json.dumps([{"id": 0, "output": answer}])

        with TemporaryDirectory() as temp:
            path = Path(temp) / "equations.json"
            for expr in ("x² = 4", "x₂ = 4", "x² = 4"):
                path.write_text(json.dumps({"ZXM000Q": expr}), encoding="utf-8")
                with (patch.dict(os.environ, DICH_PDF_EQUATIONS=str(path)),
                      patch.object(utils, "_create_translator_instance", utils._create_translator_instance),
                      patch.object(BaseTranslator, "translate", BaseTranslator.translate),
                      patch.object(BaseTranslator, "llm_translate", send),
                      patch("pdf_diagnostics.append_record", lambda _, row: records.append(row))):
                    install_pdf_literal_protection()
                    output = BaseTranslator.llm_translate(translator, prompt)
                target = answer.replace("ZXM000Q", expr)
                self.assertEqual(json.loads(output)[0]["output"], target)
                self.assertEqual(records[-1]["status"], "translated")
                self.assertEqual(records[-1]["source_sha256"], paragraph_fingerprint(raw.replace("ZXM000Q", expr)))
                self.assertEqual(records[-1]["target_fingerprint"], paragraph_fingerprint(target))
        self.assertEqual(len(calls), 2)
        self.assertEqual(translator.translate_cache_call_count, 1)
        self.assertEqual(pdf_translation_coverage([], records)["translated"], 2)
        self.assertTrue(all("ZXM000Q" in value for value in cache.values()))

    def test_dropped_equation_is_never_cached_or_published_as_translated(self):
        from pdf2zh_worker import audited_pdf_request

        text = "Use ZXM000Q before the last step."
        prompt = INPUT_MARKER + json.dumps([{"id": 2, "input": text}])
        def reply(request):
            bad = "Hãy làm bước cuối."
            return json.dumps([{"id": 2, "output": bad}]) if INPUT_MARKER in request else bad

        with patch("pdf2zh_worker.segment_result") as result:
            response, valid = audited_pdf_request(prompt, reply)
        result.assert_called_once_with("unresolved", 2, text, None)
        self.assertFalse(valid)
        restored = render_script_forms(prompt, response, {}, {"ZXM000Q": "x = a + b"})
        self.assertEqual(json.loads(restored)[0]["output"], "Use x = a + b before the last step.")

    @unittest.skipUnless(SERIF.is_file(), "BabelDOC font assets required")
    def test_whole_block_order_link_code_and_later_page_literal_survive(self):
        from pdf_layout import prepare_pdf

        with TemporaryDirectory() as folder:
            src, dst = (Path(folder) / name for name in ("source.pdf", "prepared.pdf"))
            rows = ["The first line introduces the model.", "Keep x² = 4 and x₂ = 3 in this order.",
                    "The final line completes the argument."]
            with pymupdf.open() as doc:
                page = doc.new_page()
                for i, row in enumerate(rows):
                    page.insert_text((40, 80 + 15 * i), row, fontname="noto", fontfile=str(SERIF))
                page.insert_text((40, 165), "See x = a + b on this page.")
                page.insert_link({"kind": pymupdf.LINK_URI, "uri": "https://example.org/",
                                  "from": page.search_for("a + b")[0]})
                page.insert_text((40, 210), "print(x = a + b)")
                page.insert_text((40, 270), "Use x = a + b in this listing.", fontname="cour")
                doc.new_page().insert_text((40, 90), "Original ID ZXM000Q.")
                doc.save(src)
            original = src.read_bytes()
            mapping = {}
            changed, regions = prepare_pdf(src, dst, inline_text=mapping)
            self.assertTrue(changed)
            self.assertFalse(regions)
            self.assertEqual(mapping, {"ZXM001Q": "x² = 4", "ZXM002Q": "x₂ = 3"})
            self.assertEqual(src.read_bytes(), original)
            with pymupdf.open(dst) as result:
                blocks = [b[4] for b in result[0].get_text("blocks") if "ZXM001Q" in b[4]]
                self.assertEqual(len(blocks), 1)
                restored = render_script_forms(blocks[0], blocks[0], {}, mapping)
                self.assertEqual(restored.replace("\u00a0", " ").splitlines(), rows)
                self.assertEqual(result[0].get_text().count("x = a + b"), 3)
                self.assertEqual(result[0].get_links()[0]["uri"], "https://example.org/")
                self.assertIn("Original ID ZXM000Q.", result[1].get_text())
                self.assertFalse(inspect_page(result[1], result[1]))

    def test_inline_expression_crossing_two_ordinary_font_runs(self):
        from pdf_layout import prepare_pdf

        with TemporaryDirectory() as folder, pymupdf.open() as doc:
            page = doc.new_page()
            first = "Compute x = "
            page.insert_text((40, 72), first)
            page.insert_text((40 + pymupdf.get_text_length(first), 72), "a + b here.", fontname="heit")
            src, dst = (Path(folder) / name for name in ("source.pdf", "prepared.pdf"))
            doc.save(src)
            mapping = {}
            self.assertTrue(prepare_pdf(src, dst, inline_text=mapping)[0])
            self.assertEqual(mapping, {"ZXM000Q": "x = a + b"})
            with pymupdf.open(dst) as masked:
                self.assertEqual(masked[0].get_text().replace("\u00a0", " ").strip(), "Compute ZXM000Q here.")

    def test_rendered_sign_change_requires_fallback_even_with_an_intact_display(self):
        with TemporaryDirectory() as folder:
            paths = [Path(folder) / name for name in ("source.pdf", "rendered.pdf", "verified.pdf")]
            for path, prose in zip(paths[:2], ("Use x = a + b for the sum.", "Dung x = a - b cho tong.")):
                with pymupdf.open() as doc:
                    page = doc.new_page()
                    page.insert_text((40, 72), prose)
                    page.insert_text((135, 140), "x = a + b")
                    doc.save(path)
            result, = quality_gate(*paths)
            self.assertEqual(result["before_source_fallback"][0]["code"], "inline_equation_changed")
            self.assertEqual(result["actions"], [{"action": "retain_source_page"}])
            self.assertEqual(result["status"], "WARNING")
            with pymupdf.open(paths[2]) as checked:
                self.assertEqual(checked[0].get_text().count("x = a + b"), 2)

    def test_wrapped_formula_and_real_placeholder_literal_are_distinguished(self):
        with pymupdf.open() as source, pymupdf.open() as target:
            a, b = source.new_page(), target.new_page()
            a.insert_text((40, 70), "Code ZXM005Q uses x = a + b here.")
            b.insert_text((40, 70), "Ma ZXM005Q dung x = a +")
            b.insert_text((40, 85), "b o day.")
            self.assertFalse(inspect_page(a, b))
            b.insert_text((40, 155), "ZXM005Q")
            self.assertIn("placeholder_leaked", [i["code"] for i in inspect_page(a, b)])


class MathTests(unittest.TestCase):
    def test_ordinary_inline_equations_preserve_both_sides_in_fast_and_deep(self):
        cases = [
            ("x = a + b", "x = a - b"), ("F = m × a", "F = m × b"),
            ("y = 2x + 5", "y = 2z + 5"), ("V = 2.1e-3", "U = 2.1e-3"),
            ("P = A / (B + C)", "P = A / (B - C)"), ("x² + y² = z²", "x² - y² = z²"),
            ("a = f(t)", "a = f(u)"), ("f(t) = sin(t)", "f(t) = cos(t)"),
            ("x_i = a_i * b_i", "x_i = a_i / b_i"),
        ]
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((40, 72), "Test")
            for equation, damaged in cases:
                with self.subTest(equation=equation):
                    raw = f"Use {equation} here."
                    valid, bad = f"Dùng {equation} ở đây.", f"Dùng {damaged} ở đây."
                    self.assertIsNone(check_segment(raw, valid)[1])
                    self.assertEqual(check_segment(raw, bad)[1], "invalid_placeholders")
                    message, values = translation_request(raw, [])
                    self.assertEqual(list(values.values()), [equation])
                    self.assertNotIn(equation, message.split("\n\n\n")[-1])
                    locked = ProtectedMarkdown(raw)
                    self.assertEqual(locked.markdown, "Use [[MATH_BLOCK_001]] here.")
                    self.assertEqual(locked.restore("Dùng [[MATH_BLOCK_001]] ở đây."), valid)
                    self.assertIn("changed_math", layer_one(raw, bad, {}, page, "en", "vi"))
                    self.assertNotIn("changed_math", layer_one(raw, valid, {}, page, "en", "vi"))

    def test_plain_equation_is_not_markdown_formatting_or_a_query_parameter(self):
        from pdf_deep_render import markdown_html

        literal = "Use x_i = a_i * b_i and x = a*b*c."
        example = "Read https://example.org/path?a=b&x=5, then compare " + chr(96) + "x=y" + chr(96)
        marked = ProtectedMarkdown(example + ". " + literal)
        self.assertIn("?a=b&x=5", marked.markdown)
        self.assertEqual(len(marked.fragments), 3)
        self.assertEqual(marked.restore(marked.markdown), example + ". " + literal)
        html = markdown_html(literal, {})
        self.assertEqual(html.count('class="plain-equation"'), 2)
        self.assertIn(">x_i = a_i * b_i</span>", html)
        self.assertIn(">x = a*b*c</span>", html)
        self.assertNotIn("<em>", html)

    def test_optional_signal_glossary_is_additive(self):
        import csv
        from batch_translate import snapshot_glossaries

        root = Path(__file__).resolve().parents[1]
        base = snapshot_glossaries(root, {})
        enabled = snapshot_glossaries(root, {"translation": {
            "glossaries": "glossary.csv, glossaries/signal-processing-en-vi.csv"}})
        self.assertEqual(len(base), 1)
        self.assertEqual(enabled[:1], base)
        self.assertEqual(len(enabled), 2)
        terms = {}
        for _, data in enabled:
            for row in csv.DictReader(data.decode("utf-8").splitlines()):
                key = row["source"].casefold()
                self.assertNotIn(key, terms)
                self.assertTrue(row["target"] and row["tgt_lng"] == "vi")
                terms[key] = row["target"]
        self.assertEqual(terms["spike"], "xung nhọn")
        self.assertEqual(terms["moving average"], "trung bình trượt")

    def test_local_repair_protects_units_and_avoids_marker_digits(self):
        from pdf2zh_worker import REPAIR_PASS, adapt_segments, audited_pdf_request

        source = "Wait 4 s after the spike at t {v1}."
        header = "| spike | xung nhọn |\n"
        prompt = header + INPUT_MARKER + json.dumps([{"id": 1, "input": source}])
        attempts = []

        def translate(raw, glossary):
            message, terms = translation_request(raw, glossary, repair=REPAIR_PASS.get())
            attempts.append(message.split("\n\n\n")[-1])
            if len(attempts) < 3:
                return "Chờ 4 giây sau xung nhọn tại t {v1}."
            self.assertEqual(terms, {"VAR_A": "t {v1}", "TERM_B": "xung nhọn", "VALUE_C": "4 s"})
            return restore_local_terms(raw, "Chờ VALUE_C sau TERM_B tại VAR_A.", terms)

        result, ok = audited_pdf_request(prompt, lambda p: adapt_segments(p, translate))
        self.assertTrue(ok)
        self.assertEqual(len(set(attempts)), 3)
        self.assertEqual(json.loads(result)[0]["output"], "Chờ 4 s sau xung nhọn tại t {v1}.")
        self.assertEqual(REPAIR_PASS.get(), 0)
        msg, terms = translation_request("Keep VALUE_A and wait 4 s.", [], repair=2)
        self.assertEqual(terms, {"VALUE_B": "4 s"})
        self.assertIn("Keep VALUE_A and wait VALUE_B.", msg)
        for bad in ["VALUE_A VALUE_BB", "VALUE_A VALUE_B VALUE_B", "VALUE_A VALUE_B TERM_F"]:
            self.assertFalse(restore_local_terms("Keep VALUE_A and wait 4 s.", bad, terms))

    def test_repair_keeps_only_relevant_glossary_entries_and_equation_tokens(self):
        from pdf2zh_worker import SINGLE_MARKER, adapt_segments, audited_pdf_request

        source = "A spike lasts {v1} samples on average."
        header = ("| Source Term | Target Term |\n|-------------|-------------|\n"
                  "| spike | xung nhọn |\n| RAG | RAG |\n| kernel | nhân |\n")
        prompt = header + INPUT_MARKER + json.dumps([{"id": 2, "input": source}])
        calls = []

        def request(payload):
            calls.append(payload)
            if SINGLE_MARKER not in payload:
                return json.dumps([{"id": 2, "output": "Một xung kéo dài vài mẫu."}])

            def repair(text, terms):
                self.assertEqual(text, source)
                self.assertEqual(terms, [("spike", "xung nhọn")])
                return "Một xung nhọn kéo dài trung bình {v1} mẫu."

            return adapt_segments(payload, repair)

        output, valid = audited_pdf_request(prompt, request)
        self.assertTrue(valid)
        self.assertEqual(len(calls), 3)
        self.assertEqual(json.loads(output)[0]["output"], "Một xung nhọn kéo dài trung bình {v1} mẫu.")

    def test_duplicate_detection_must_actually_cut_a_word(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((34, 52), "Two channels record inputs.")
            word = page.search_for("channels")[0]
            whole = native_box((33, 40, 210, 56), "plain text")
            partial = native_box(((word.x0 + word.x1) / 2, 40, 210, 56), "plain text")
            column = native_box((word.x1 + 1, 40, 209, 56), "plain text")
            formula = native_box((word.x0 + 5, 40, 210, 56), "isolate_formula")
            self.assertEqual(intact_prose_boxes(page, [partial, whole, column, formula]), [whole, column, formula])
            self.assertEqual(intact_prose_boxes(page, [partial]), [partial])

    def test_unicode_indices_are_restored_only_for_unique_source_spellings(self):
        names = script_spellings(["Compute x₁ with y² and z₂.", "y₂ z2 v₁ and a¹²."])
        self.assertEqual(names, {"x1": "x₁", "v1": "v₁", "a12": "a¹²"})
        src = "Use x1 {v1}and y2 {v2}."
        dst = "Dùng x1 {v1} và y2 {v2}."
        expected = dst.replace("x1", "x₁")
        self.assertEqual(render_script_forms(src, dst, names), expected)
        self.assertEqual(render_script_forms(src, dst, {}), dst)
        self.assertEqual(render_script_forms(src, dst + " x1", names), dst + " x1")
        prompt = INPUT_MARKER + json.dumps([{"id": "x1", "input": src}])
        result = json.dumps([{"id": "x1", "output": dst}])
        self.assertEqual(json.loads(render_script_forms(prompt, result, names)),
                         [{"id": "x1", "output": expected}])
        self.assertEqual(check_segment(src, dst.replace("x1", "z1"))[1], "invalid_placeholders")

    def test_measurements_remain_attached_to_their_values(self):
        src = "Read 3.5 V at 23 °C."
        self.assertIsNone(check_segment(src, "Đọc 3,5 V ở 23 °C.")[1])
        for bad in ("Đọc 3,5 V ở 23 °F.", "Đọc 23 V ở 3.5 °C.", "Đọc 3.5 V ở 23."):
            self.assertEqual(check_segment(src, bad)[1], "changed_measurement")
        with pymupdf.open() as doc:
            p = doc.new_page()
            p.insert_text((40, 90), "Test.")
            issues = layer_one(src, "Đọc 13.5 mV ở 23 °C.", {}, p, "en", "vi")
            self.assertIn("changed_measurement", issues)
            self.assertIn("changed_number", issues)

    def test_measurement_signs_with_spaces_and_micro_units(self):
        src = "Read − 5 μV at 4 mA with a tolerance of ± 2 %."
        dst = "Đọc -5 µV ở 4 mA với dung sai ±2%."
        self.assertIsNone(check_segment(src, dst)[1])
        for changed in (dst.replace("-5", "5"), dst.replace("±", ""), dst.replace("±", "+")):
            self.assertEqual(check_segment(src, changed)[1], "changed_number")
        for changed in (dst.replace("µV", "mV"), dst.replace("mA", "A")):
            self.assertEqual(check_segment(src, changed)[1], "changed_measurement")

    def test_compound_units_and_powers_stay_with_values(self):
        src = "Move 10 m in 2 s with an acceleration of 5 m/s² and a force of 3 kN."
        dst = "Di chuyển 10 m trong 2 s với gia tốc 5 m / s² và lực 3 kN."
        self.assertIsNone(check_segment(src, dst)[1])
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((50, 70), "Test.")
            for a, b in [("10 m", "10 s"), ("2 s", "2 h"), ("s²", "s"), ("kN", "N"),
                         ("m / s²", "m / h²"), ("10 m", "10 metres")]:
                changed = dst.replace(a, b)
                self.assertEqual(check_segment(src, changed)[1], "changed_measurement")
                self.assertIn("changed_measurement", layer_one(src, changed, {}, page, "en", "vi"))

    def test_check_indexed_assignments_even_when_the_numbers_are_permuted(self):
        src = "Use x₁ = 3 and x₂ = 7."
        self.assertIsNone(check_segment(src, "Dùng x₁ = 3 và x₂ = 7.")[1])
        self.assertEqual(check_segment(src, "Dùng x₁ = 7 và x₂ = 3.")[1], "invalid_placeholders")

    def test_math_term_honors_glossary_and_prose_context(self):
        for glossary, wanted in [([], "Định thức"), ([("determinant", "định thức ma trận")], "Định thức ma trận")]:
            source = "The determinant of this matrix is positive."
            _, terms = translation_request(source, glossary)
            self.assertEqual(restore_local_terms(source, "ZXQTERM0QXZ dương.", terms), wanted + " dương.")
        self.assertEqual(translation_request("A determinant of growth.", [])[1], {})
        self.assertEqual(translation_request("The determinant of this matrix.", [], "en", "fr")[1], {})
        self.assertEqual(restore_local_terms("The channel.", "ZXQTERM0QXZ.", {"ZXQTERM0QXZ": "kênh"}), "Kênh.")

    def test_split_inline_variable_stays_next_to_its_operator_and_footnote_survives(self):
        src = "{v1}Take n {v2}samples with x = 3 and E=mc^2."
        message, terms = translation_request(src, [])
        payload = message.split("\n\n\n")[-1]
        self.assertEqual(payload, "Take MATH001 samples with ZXQTERM1QXZ and ZXQTERM2QXZ.")
        dst = restore_local_terms(src, "Lấy MATH001 mẫu với ZXQTERM1QXZ và ZXQTERM2QXZ.", terms)
        self.assertEqual(dst, "{v1} Lấy n {v2} mẫu với x = 3 và E=mc^2.")
        self.assertEqual(check_segment(src, dst)[1], None)
        self.assertEqual(check_segment(src, dst.replace("n {v2} mẫu", "n mẫu {v2}"))[1], "invalid_placeholders")
        self.assertEqual(check_segment(src, dst.replace("x = 3", "x = 5"))[1], "invalid_placeholders")
        self.assertFalse(restore_local_terms("x", "ZXQTERM9QXZ", {}))

    def test_split_variable_does_not_consume_units_or_existing_identifiers(self):
        src = "MATH001 takes n {v1}samples at 9 °C {v2}."
        message, terms = translation_request(src, [])
        self.assertEqual(terms, {"MATH002": "n {v1}"})
        self.assertTrue(message.endswith("MATH001 takes MATH002 samples at 9 °C {v2}."))
        dst = "MATH001 lấy MATH002 mẫu ở 9 °C {v2}."
        self.assertEqual(restore_local_terms(src, dst, terms), "MATH001 lấy n {v1} mẫu ở 9 °C {v2}.")
        for bad in ["MATH003", "MATH002 MATH002", "MATH0024", "MATH002 M A T H 0 0 3"]:
            self.assertFalse(restore_local_terms(src, "MATH001 " + bad + " {v2}.", terms))

    def test_reject_numeric_drift_without_counting_citation_or_marker_ids(self):
        src = "With n {v1}samples the increase is 9 °C, or 4.5% [1, 2]."
        dst = "Với n {v1} mẫu, mức tăng là 9 °C, tức 4,5 % [1,2]."
        self.assertIsNone(check_segment(src, dst)[1])
        for value in ["3", "−9", "9 9", ""]:
            self.assertEqual(check_segment(src, dst.replace("9", value))[1], "changed_number")
        self.assertEqual(check_segment(src, dst.replace(" %", ""))[1], "changed_number")

    def test_nested_formula_markers_and_glossary_in_local_translation(self):
        raw = "Move {{NODE{v1}ID}} to the server with E{v2}mc{v3}."
        message, terms = translation_request(raw, [("server", "máy chủ")])
        payload = message.split("\n\n\n")[-1]
        self.assertNotIn("{v1}", payload)
        self.assertNotIn("mc", payload)
        self.assertEqual(restore_local_terms(raw, payload, terms), raw.replace("server", "máy chủ"))
        self.assertFalse(restore_local_terms(raw, payload.replace(next(iter(terms)), ""), terms))
        self.assertFalse(restore_local_terms(raw, payload + " ZXQTERM99QXZ", terms))
        self.assertEqual(check_segment(raw, raw.replace("}}", "}"))[1], "invalid_placeholders")

    def test_restore_plain_formula_without_replacing_prose(self):
        with TemporaryDirectory() as temp:
            paths = [Path(temp) / (n + ".pdf") for n in ("source", "translated", "checked")]
            for path, equation, label in zip(paths[:2], ("E = mc^2", "E = mc^3"), ("Introduction", "Intro")):
                with pymupdf.open() as doc:
                    page = doc.new_page()
                    page.insert_text((48, 72), label)
                    page.insert_text((132, 112), equation)
                    doc.save(path)
            report, = quality_gate(*paths)
            self.assertEqual(report["actions"][0]["action"], "restore_equation")
            with pymupdf.open(paths[2]) as result:
                self.assertIn("E = mc^2", result[0].get_text())
                self.assertIn("Intro\n", result[0].get_text())

    def test_order_and_exact_restoration(self):
        raw = r"Compute \(a_i\) then $b_j$, using " + chr(96) + "x = 3" + chr(96) + "."
        locked = ProtectedMarkdown(raw)
        self.assertNotIn("a_i", locked.markdown)
        self.assertNotIn("x = 3", locked.markdown)
        self.assertEqual(locked.restore(locked.markdown), raw.replace(r"\(a_i\)", "$a_i$"))
        self.assertEqual(locked.repair_draft("old $z$ draft"), locked.markdown)
        self.assertIsNone(locked.restore(locked.markdown.replace("001", "003")))
        self.assertIsNone(locked.restore(locked.markdown + " $x$"))
        literal = "A [[MATH_BLOCK_001]] token and $x$."
        collision = ProtectedMarkdown(literal)
        self.assertEqual(collision.restore(collision.markdown), literal)
        self.assertEqual(check_segment("A {v1} before {v2}", "Đặt {v2} trước {v1}")[1], "invalid_placeholders")
        self.assertEqual(check_segment("Add ZXM00AQ to {v1}", "Cộng {v1} vào ZXM00AQ")[1], "invalid_placeholders")
        self.assertEqual(check_segment("Use {v2} and {v1}", "Dùng {v1} trước {v2}")[1], "invalid_placeholders")
        self.assertIn("changed_math", SOURCE_PAGE_FALLBACK)

    def test_cached_mixed_up_formula_and_leaked_marker_are_not_published(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((35, 50), "Example.")
            self.assertIn("changed_math", layer_one("$$x$$ and $$y$$", "$$y$$ và $$x$$", {}, page, "en", "vi"))
            self.assertNotIn("changed_math", layer_one("a $2$ by $2$ matrix $A$", "ma trận $A$ cỡ $2$ nhân $2$",
                                                       {}, page, "en", "vi"))
            self.assertIn("changed_math", layer_one("$$x$$", "$x$", {}, page, "en", "vi"))
            issues = layer_one("Example.", "Ví dụ. [[MATH_BLOCK_002]]", {}, page, "en", "vi")
            self.assertIn("placeholder_leaked", issues)
            self.assertTrue(SOURCE_PAGE_FALLBACK.intersection(issues))

    def test_inline_fragments_are_not_standalone_equations(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((30, 66), "Compute")
            page.insert_text((88, 66), "a = b")
            page.insert_text((121, 66), "for these values.")
            page.insert_text((80, 120), "a = b")
            found = list(protected_equations(page))
            self.assertEqual(len(found), 1)
            self.assertGreater(found[0][1].y0, 100)

    def test_restoration_never_erases_translated_prose_crossing_formula(self):
        with TemporaryDirectory() as temp:
            paths = [Path(temp) / (n + ".pdf") for n in ("source", "translated", "checked")]
            for path, text, x in zip(paths[:2], ("E = mc^2", "Translated prose should not be cut in half"), (128, 48)):
                with pymupdf.open() as doc:
                    page = doc.new_page()
                    page.insert_text((x, 92), text)
                    doc.save(path)
            entry, = quality_gate(*paths)
            self.assertEqual(entry["actions"], [{"action": "retain_source_page"}])
            self.assertEqual(entry["status"], "WARNING")
            with pymupdf.open(paths[2]) as result:
                self.assertEqual(result[0].get_text().strip(), "E = mc^2")

    def test_two_column_math_uses_full_width_then_breaks_between_atoms(self):
        with ExitStack() as stack:
            renderer = ChromiumRenderer(stack, FONTS)
            for terms in (25, 58):
                expr = "+".join("x_{%s}" % i for i in range(terms))
                md = "Introductory prose.\n\n$$" + expr + r"=42\tag{20}$$" + "\n\n" + "Body of the paper. " * 90
                data, errors = renderer.render(md, {}, pymupdf.Rect(0, 0, 612, 792), two_columns=True)
                self.assertEqual(errors, 0)
                self.assertEqual(renderer.page.locator(".display-math.wide").count(), 1)
                if terms == 58:
                    self.assertEqual(renderer.page.locator(".display-math.wrap").count(), 1)
                with pymupdf.open(stream=data, filetype="pdf") as pdf:
                    page = pdf[0]
                    self.assertIn("(20)", page.get_text())
                    parts = [g for g in glyphs(page) if "KaTeX" in g.font]
                    self.assertEqual(sum(g.text == "x" for g in parts), terms)
                    self.assertLess(max(g.box.x1 for g in parts), 580)
                    self.assertLess(max(g.box.y1 for g in parts), page.search_for("Body")[0].y0 + 2)

    def test_math_in_own_paragraph_and_indivisible_formula(self):
        with ExitStack() as stack:
            renderer = ChromiumRenderer(stack, FONTS)
            rect = pymupdf.Rect(0, 0, 420, 600)
            data, errors = renderer.render("Heading\n\n$x_1 = 2$\n\nEnd", {}, rect)
            self.assertEqual(errors, 0)
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                self.assertNotIn("DICHRENDER", pdf[0].get_text())
                self.assertTrue(any("KaTeX" in g.font for g in glyphs(pdf[0])))
            huge = r"$$\frac{" + "x" * 200 + "}{2}$$"
            _, errors = renderer.render(huge, {}, rect, two_columns=True)
            self.assertGreater(errors, 0)

    def test_attached_label_and_number_below_a_wide_equation(self):
        def span(text, font, x, y, width):
            return {"bbox": (x, y - 8, x + width, y + 2), "text": text,
                    "font": font, "origin": (x, y)}
        rows = [{"spans": [span("x+y", "CMMI10", 45, 60, 150), span("(7)", "Times", 202, 60, 16)]},
                {"spans": [span("long equation", "CambriaMath", 44, 112, 172)]},
                {"spans": [span("(8.2)", "Times", 192, 123, 26)]},
                {"spans": [span("See equation", "Times", 50, 150, 100), span("(9)", "Times", 160, 150, 14)]}]
        with pymupdf.open() as doc, patch("pdf_layout_runtime.line_rows", return_value=rows):
            found = list(numbered_equations(doc.new_page()))
            self.assertEqual([label for label, _ in found], ["(7)", "(8.2)"])
            self.assertEqual(found[1][1], pymupdf.Rect(44, 104, 218, 125))

    def test_plain_display_tags_are_distinct_from_function_arguments(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((80, 80), "y = f(2)")
            page.insert_text((80, 120), "x = f (3)")
            page.insert_text((80, 160), "E = mc^2       (4.2a)")
            self.assertEqual(missing_marker_equations(page, "See (4.2a)."), {"4.2a"})
            self.assertFalse(missing_marker_equations(page, r"$$E = mc^2\tag{4.2a}$$"))

    def test_detached_plain_label_does_not_cross_prose_or_consume_an_argument(self):
        with pymupdf.open() as doc:
            p = doc.new_page()
            p.insert_text((120, 80), "E = mc^2")
            p.insert_text((502, 80), "(4.2a)")
            p.insert_text((120, 130), "a = b + c + d + e + f + g + h + i")
            p.insert_text((250, 142), "(5)")
            p.insert_text((120, 190), "y = f")
            p.insert_text((146, 190), "(2)")
            p.insert_text((120, 240), "z = x")
            p.insert_text((299, 240), "See the next example")
            p.insert_text((502, 240), "(9)")
            found = {n: rect for n, rect in protected_equations(p) if n}
            self.assertEqual(set(found), {"(4.2a)", "(5)"})
            self.assertTrue(found["(4.2a)"].contains(p.search_for("(4.2a)")[0]))
            self.assertEqual(missing_marker_equations(p, r"$$E = mc^2\tag{4.2a}$$"), {"5"})

    def test_fast_can_restore_just_the_dropped_label_with_its_equation(self):
        with TemporaryDirectory() as folder:
            paths = [Path(folder) / name for name in ("source.pdf", "target.pdf", "checked.pdf")]
            for path, prose in zip(paths, ("Introduction", "Résumé")):
                with pymupdf.open() as doc:
                    page = doc.new_page()
                    page.insert_text((40, 60), prose)
                    page.insert_text((120, 100), "E = mc^2")
                    if path == paths[0]:
                        page.insert_text((500, 100), "(7)")
                    doc.save(path)
            entry, = quality_gate(*paths)
            self.assertEqual([a["action"] for a in entry["actions"]], ["restore_equation"])
            with pymupdf.open(paths[2]) as doc:
                self.assertEqual(doc[0].get_text().count("(7)"), 1)
                self.assertIn("Résumé", doc[0].get_text())

    def test_missing_fraction_bar_and_bracket_are_restored_even_if_all_glyphs_match(self):
        with TemporaryDirectory() as folder:
            paths = [Path(folder) / name for name in ("source.pdf", "target.pdf", "checked.pdf")]
            for original, path in zip((True, False), paths):
                with pymupdf.open() as doc:
                    page = doc.new_page()
                    page.insert_text((30, 50), "Original" if original else "Traduit")
                    for x, y, text in [(56, 90, "a ="), (98, 80, "b + c"), (107, 100, "d"),
                                       (251, 90, "(1)"), (307, 90, "A ="), (350, 81, "1  0"),
                                       (350, 99, "0  1"), (511, 90, "(2)")]:
                        page.insert_text((x, y), text, fontsize=12)
                    if original:
                        page.draw_line((138, 86), (91, 86))
                        page.draw_line((343, 69), (343, 103))
                    page.draw_line((377, 103), (377, 69))
                    doc.save(path)
            entry, = quality_gate(*paths)
            missing = {f["equation"]: f["missing_strokes"] for f in entry["before"]
                       if f["code"] == "equation_changed"}
            self.assertEqual(missing, {"(1)": 1, "(2)": 1})
            self.assertEqual(entry["status"], "PASS")
            with pymupdf.open(paths[0]) as src, pymupdf.open(paths[2]) as result:
                self.assertIn("Traduit", result[0].get_text())
                self.assertEqual(missing_marker_equations(src[0], ""), {"1", "2"})
                for _, region in protected_equations(src[0]):
                    area = region + (-2, -2, 2, 2)
                    self.assertEqual(src[0].get_pixmap(clip=area).samples, result[0].get_pixmap(clip=area).samples)

    def test_stacked_label_needs_a_rule_or_two_aligned_rows_and_no_intervening_words(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            for y in (80, 150):
                page.insert_text((90, y-10), "2 + 3 = 5")
                page.insert_text((90, y+10), "5 - 3 = 2")
                page.insert_text((510, y), "(3)" if y == 80 else "(4)")
            page.insert_text((255, 150), "Do not touch these words")
            self.assertEqual(missing_marker_equations(page, ""), {"3"})

    def test_single_unprintable_page_keeps_following_pages_aligned(self):
        with TemporaryDirectory() as temp, ExitStack() as stack, \
                patch("pdf_deep_worker.worker_event"), patch("pdf_deep_worker.Endpoint") as endpoint, \
                patch("pdf_deep_worker.ChromiumRenderer") as renderer:
            root = Path(temp)
            path = root / "book.pdf"
            with pymupdf.open() as src, pymupdf.open() as dst:
                for label in ("An oversized chapter.", "A regular chapter."):
                    src.new_page().insert_text((40, 80), label)
                src.save(path)
                dst.new_page().insert_text((40, 80), "Une section normale.")
                renderer.return_value.render.side_effect = [PageLayoutError(), (dst.tobytes(), 0)]
            endpoint.return_value.gate.stopped.return_value = False
            endpoint.return_value.request.side_effect = [
                "An oversized chapter.", "Une section trop grande.", "A regular chapter.", "Une section normale."]
            provider = {"url": "local", "model": "mock"}
            config = {"translation": {"lang_out": "fr"}, "provider": provider, "vision": provider}
            translate_pdf(path, root, root / "cache", config, None, stack)
            report = json.loads((root / "deep-qa.json").read_text())
            self.assertEqual(report["1"]["issues"], ["page_geometry"])
            self.assertTrue(report["1"]["source_retained"])
            self.assertFalse(report["2"]["source_retained"])
            with pymupdf.open(root / "book.mono.pdf") as result:
                self.assertEqual([p.get_text().strip() for p in result],
                                 ["An oversized chapter.", "Une section normale."])

    def test_vision_retries_omitted_display_and_ignores_tag_in_code(self):
        with TemporaryDirectory() as temp, pymupdf.open() as doc, \
                patch("pdf_deep_worker.protected_equations", return_value=[("(7)", None)]):
            page = doc.new_page()
            path = Path(temp) / "page.src.md"
            wrong = "Prose " + chr(96) + r"$$x\tag{7}$$" + chr(96)
            right = r"$$x\tag{7}$$"
            reader = Mock()
            reader.request.side_effect = [wrong, right]
            self.assertEqual(missing_marker_equations(page, wrong), {"7"})
            self.assertEqual(read_vision_page(reader, path, page, b"png", {}, ""), right)
            self.assertEqual(path.read_text(), right)
            self.assertEqual(reader.request.call_count, 2)
            path.write_text(wrong)
            reader.request.side_effect = [right]
            self.assertEqual(read_vision_page(reader, path, page, b"png", {}, ""), right)
            self.assertEqual(path.read_text(), right)
            self.assertEqual(reader.request.call_count, 3)

    def test_summary_identifies_retained_pages(self):
        report = {"pages": [{"page": 3, "actions": [{"action": "retain_source_region"}]},
                            {"page": 6, "actions": [{"action": "rewrap_prose"}]}], "pages_to_review": [3]}
        self.assertEqual(pdf_review_summary(report), {"source_retained_pages": [3], "pages_to_review": [3]})


@unittest.skipUnless(SERIF.is_file(), "BabelDOC font assets required")
class FastLayoutTests(unittest.TestCase):
    def test_ambiguous_flattened_script_is_flagged_without_guessing(self):
        with pymupdf.open() as a, pymupdf.open() as b:
            src, dst = a.new_page(), b.new_page()
            for p, value in [(src, "Compare x₁ and x1."), (dst, "So sánh x1 và x1.")]:
                p.insert_text((32, 50), value, fontname="noto", fontfile=str(SERIF), fontsize=11)
            self.assertIn("index_notation_changed", [i["code"] for i in inspect_page(src, dst)])

    def test_split_words_need_a_validated_target_and_clear_band(self):
        text = "Hai kênh ghi lại những tín hiệu khác nhau."
        rows = [(50, "Hai kênh ghi lại những t"), (64, "ín hiệu khác nhau.")]
        evidence = {paragraph_fingerprint(text)}
        self.assertFalse(self.inspect(rows)[0]["actions"])
        entry, output = self.inspect(rows, fingerprints=evidence)
        self.assertEqual(entry["actions"][0]["action"], "rewrap_paragraph")
        self.assertEqual(output, text)
        self.assertFalse(self.inspect(rows, fingerprints=evidence, obstruction=True)[0]["actions"])

    def test_keep_simple_equation_measurement_and_citation_together(self):
        rows = [(50, "Ta đo ở 24 "), (64, "°C rồi lấy x₂ "), (78, "= 2 , xem [3].")]
        src = "We measure at 24 °C and use x₂ = 2, see [3]."
        entry, output = self.inspect(rows, source=src, keep_lines=True)
        self.assertEqual(entry["actions"][0]["action"], "rewrap_paragraph")
        self.assertIn("24 °C", output)
        self.assertIn("x₂ = 2,", output)
        self.assertIn("[3].", output)
        self.assertFalse(self.inspect(rows, source=src.replace("24", "23"))[0]["actions"])

    def inspect(self, rows, *, obstruction=False, ceiling=False, fingerprints=(), source=None, keep_lines=False):
        with TemporaryDirectory() as temp, pymupdf.open() as src, pymupdf.open() as dst:
            paths = [Path(temp) / (n + ".pdf") for n in ("source", "translated", "checked")]
            original = src.new_page(width=300, height=260)
            original.insert_text((32, 50), source or "These are two lines of a technical document.",
                                 fontname="noto", fontfile=str(SERIF), fontsize=10)
            page = dst.new_page(width=300, height=260)
            for y, text in rows:
                page.insert_text((32, y), text, fontname="noto", fontfile=str(SERIF), fontsize=11)
            if obstruction:
                for p in (page, original):
                    p.draw_line((10, 61), (280, 61))
                    if ceiling:
                        p.draw_line((10, 35), (280, 35))
            src.save(paths[0])
            dst.save(paths[1])
            entry, = quality_gate(*paths, fingerprints=fingerprints)
            with pymupdf.open(paths[2]) as result:
                text = result[0].get_text()
                return entry, text if keep_lines else " ".join(text.split())

    def test_overflow_repairs_entire_line_including_clipped_tail(self):
        text = "Nội dung này tràn ra ngoài phạm vi của một trang trong tài liệu."
        entry, output = self.inspect([(50, text)])
        self.assertEqual(entry["actions"][0]["action"], "rewrap_prose")
        self.assertEqual(output, text)
        self.assertEqual(entry["status"], "PASS")

    def test_colliding_translation_only_moves_into_empty_space(self):
        rows = [(50, "Đây là dòng thứ nhất."), (54, "Đây là dòng thứ hai.")]
        entry, output = self.inspect(rows)
        self.assertEqual(entry["actions"][0]["action"], "separate_lines")
        self.assertEqual(output, " ".join(t for _, t in rows))
        self.assertEqual(entry["status"], "PASS")
        # Just above a rule the group can rise into empty space, but never
        # through another rule above it.
        raised, output = self.inspect(rows, obstruction=True)
        self.assertEqual(raised["actions"][-1]["action"], "separate_lines")
        self.assertEqual(raised["status"], "PASS")
        self.assertEqual(output, " ".join(t for _, t in rows))
        blocked, _ = self.inspect(rows, obstruction=True, ceiling=True)
        self.assertEqual(blocked["actions"][-1]["action"], "retain_source_page")
        self.assertEqual(blocked["status"], "WARNING")
