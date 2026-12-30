"""Exercise the final PDF, including glyphs outside the default page clip."""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import pymupdf

from batch_translate import pdf_review_summary
from pdf2zh_worker import INPUT_MARKER, check_segment, render_script_forms, restore_local_terms, translation_request
from pdf_deep_render import ChromiumRenderer, PageLayoutError
from pdf_deep_worker import translate_pdf
from pdf_deep_worker import ProtectedMarkdown, read_vision_page, missing_marker_equations, SOURCE_PAGE_FALLBACK, layer_one
from pdf_diagnostics import paragraph_fingerprint
from pdf_layout_runtime import intact_prose_boxes, native_box, numbered_equations, protected_equations, script_spellings
from pdf_quality import quality_gate, glyphs, inspect_page

FONTS = Path.home() / ".cache/babeldoc/fonts"
SERIF = FONTS / "NotoSerif-Regular.ttf"


class MathTests(unittest.TestCase):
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

    def inspect(self, rows, *, obstruction=False, fingerprints=(), source=None, keep_lines=False):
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
        blocked, _ = self.inspect(rows, obstruction=True)
        self.assertEqual(blocked["actions"][-1]["action"], "retain_source_page")
        self.assertEqual(blocked["status"], "WARNING")
