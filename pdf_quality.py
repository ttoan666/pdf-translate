"""Inspect staged page geometry and repair verified PDF regions before publication."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import math
from pathlib import Path
import re
from statistics import median
import unicodedata

import pymupdf

from translation_quality import english_prose, has_vietnamese_diacritics

from pdf_layout_runtime import (CITATION, INDEXED_NAME, INLINE_EQUATION, MATH_FACE, MATH_TOKEN, MEASUREMENT,
                                equation_strokes, protected_equations)
from pdf_diagnostics import paragraph_fingerprint

RAW_LATEX = re.compile(
    r"""\$\$|\\[\[\]()]\s*|\\\s*(?:begin|end|tag|frac|text|operatorname|hspace|mathbb|mathrm|tilde|dot|ddot)\*?\s*\{"""
    r"""|\\\s*(?:left|right)\s*(?:[()[\]{}.|]|\\[A-Za-z{}|])|\\\s*varepsilon\b|\\\s*Delta\s*_"""
    r"""|<code\b[^>]*\bclass\s*=\s*["'][^"']*\blatex\b""", re.I
)
MATH_RENDER_FAILURE = "[Equation rendering failed]"
ASSIGNMENT = re.compile(r"(?<!\w)[A-Za-zΑ-Ωα-ω][₀-₉⁰¹²³⁴-⁹0-9]{0,4}\s*[=≤≥≈≠]\s*[+−-]?\d+(?:[.,]\d+)?(?!\w)")


@dataclass(frozen=True)
class Glyph:
    text: str
    font: str
    size: float
    origin: tuple
    box: pymupdf.Rect
    gid: int
    span: int

    @property
    def ink(self):
        inset = self.box.width * 0.12
        return pymupdf.Rect(self.box.x0 + inset, self.origin[1] - self.size * 0.70,
                           self.box.x1 - inset, self.origin[1] + self.size * 0.06)


def glyphs(page):
    for index, span in enumerate(page.get_texttrace()):
        if span["type"] == 3 or span["opacity"] <= 0.01 or span["dir"] != (1, 0):
            continue
        for code, gid, origin, box in span["chars"]:
            if 0 <= code <= 0x10FFFF and not chr(code).isspace():
                yield Glyph(chr(code), span["font"].split("+")[-1], span["size"],
                            origin, pymupdf.Rect(box), gid, index)


def inside(glyph, box):
    return (box.x0 <= (glyph.box.x0 + glyph.box.x1) / 2 <= box.x1
            and box.y0 <= glyph.origin[1] - glyph.size * 0.32 <= box.y1)


def issue(code, box, severe=True, **fields):
    return {"code": code, "severity": "FAILED" if severe else "WARNING",
            "bbox": [round(value, 2) for value in box], **fields}


def equation_signature(items, box):
    return [(item.text, item.font, item.origin) for item in items if inside(item, box)]


def equation_matches(source, rendered):
    # Compare coordinates within tolerance, without depending on drawing order or PDF font xref.
    if len(source) != len(rendered):
        return False
    by_symbol = defaultdict(list)
    for char, font, position in rendered:
        by_symbol[char, font].append(position)
    for char, font, position in source:
        points = by_symbol[char, font]
        index = next((i for i, other in enumerate(points) if math.dist(position, other) < 0.9), None)
        if index is None:
            return False
        points.pop(index)
    return True


def columns(page):
    words = page.get_text("words")
    rows = defaultdict(list)
    for x0, y0, x1, y1, word, *_ in words:
        if len(word) > 1:
            rows[round(y0 / 9)].append((x0, x1))
    lo, hi = page.rect.x0, page.rect.x1
    # Require repeated aligned text on both sides, and a mostly clear gutter.
    # This also handles asymmetric columns with a gutter away from the centre.
    for center in sorted(range(int(lo + (hi - lo) * .30), int(lo + (hi - lo) * .70), 2),
                         key=lambda x: abs(x - (lo + hi) / 2)):
        left = right = both = crossing = 0
        for row in rows.values():
            a = sum(x1 < center - 3 for _, x1 in row) >= 3
            b = sum(x0 > center + 3 for x0, _ in row) >= 3
            left += a
            right += b
            both += a and b
            crossing += any(x0 < center + 2 and x1 > center - 2 for x0, x1 in row)
        if min(left, right) >= 6 and both >= 4 and crossing <= max(2, both / 6):
            return center
    return None


def glyph_position(glyph):
    return glyph.text, glyph.font, round(glyph.origin[0], 1), round(glyph.origin[1], 1)


def overlap_issues(source, target, equations, gutter=None):
    old = {glyph_position(g) for g in source}
    grid = defaultdict(list)
    collisions = defaultdict(list)
    for g in target:
        if not g.text.isalnum() or MATH_FACE.search(g.font) or any(inside(g, b) for b in equations):
            continue
        ink = g.ink
        area = ink.get_area()
        if area <= 0 or g.size < 4:
            continue
        native = glyph_position(g) in old
        row, col = int(ink.y0 // 10), int(ink.x0 // 10)
        for y in range(row - 2, row + 3):
            for x in range(col - 2, col + 3):
                for other, other_ink, other_native in grid.get((y, x), ()):
                    if ((g.span == other.span and abs(g.origin[1] - other.origin[1]) < .1)
                            or (native and other_native)):
                        continue
                    contact = ink & other_ink
                    min_ratio = .20 if native or other_native else .40
                    if contact.get_area() < min_ratio * min(area, other_ink.get_area()):
                        continue
                    code = "source_text_overlap" if native or other_native else "text_overlap"
                    merged = ink | other_ink
                    line_key = round((merged.y0 + merged.y1) / 16)
                    col_key = 0 if not gutter or (merged.x0 + merged.x1) / 2 < gutter else 1
                    pair = (g.origin, other.origin, merged) if native >= other_native else (other.origin, g.origin, merged)
                    collisions[code, line_key, col_key].append(pair)
        grid[row, col].append((g, ink, native))

    findings = []
    for (code, _, _), pairs in collisions.items():
        # A single inline symbol or adjacent style run can intersect an estimated ink box.
        if any(len({pair[side] for pair in pairs}) < 3 for side in (0, 1)):
            continue
        box = pymupdf.Rect()
        for _, _, contact in pairs:
            box |= contact
        findings.append(issue(code, box))
    return findings


def visible_lines(page, *, full=False):
    # Default clipping silently drops a long line's tail before it can be
    # measured or wrapped. Keep off-page characters belonging to visible rows.
    clip = pymupdf.INFINITE_RECT() if full else None
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT, clip=clip)["blocks"]:
        for line in block.get("lines", ()):
            if line["dir"] == (1, 0) and (not full or page.rect.intersects(line["bbox"])):
                yield line


def image_boxes(page):
    return [pymupdf.Rect(entry["bbox"]) for entry in page.get_image_info()]


def mixed_source_issues(rendered, old, new, equations):
    def family(font):
        return re.sub(r"[^a-z0-9]", "", font.casefold().split("+")[-1])

    native = Counter(family(g.font) for g in old if g.text.isascii() and g.text.isalpha()
                     and not MATH_FACE.search(g.font))
    if not native:
        return []
    prose_font = native.most_common(1)[0][0]
    source_fonts = {family(g.font) for g in old}
    original_positions = {glyph_position(g) for g in old}
    retained = [g for g in new if glyph_position(g) in original_positions and family(g.font) == prose_font]
    results = []
    for line in visible_lines(rendered):
        box = pymupdf.Rect(line["bbox"])
        if any(region.contains(box) for region in equations):
            continue
        spans = line["spans"]
        carried = [s["text"] for s in spans if family(s["font"]) == prose_font]
        new_prose = "".join(s["text"] for s in spans if family(s["font"]) not in source_fonts)
        if (len(carried) >= 4 and english_prose(" ".join(carried))
                and has_vietnamese_diacritics(new_prose)
                and sum(inside(g, box) for g in retained) >= 12):
            results.append(issue("mixed_source_line", box))
    return results


def inline_equation_issues(source, rendered):
    """Check printed expressions, including repetitions and line wraps.

    Count standalone copies too. An intact display cannot make up for a
    missing occurrence of the very same expression inside a paragraph.
    """
    def expressions(text):
        return [re.sub(r"\s+", "", m[0]) for m in INLINE_EQUATION.finditer(text)]

    expected, inline = Counter(), {}
    for line in visible_lines(source):
        text = "".join(span["text"] for span in line["spans"])
        found = expressions(text)
        expected.update(found)
        if (found and "://" not in text and re.search(r"[^\W\d_]{3,}", INLINE_EQUATION.sub(" ", text))
                and not any(MATH_FACE.search(s["font"]) for s in line["spans"])):
            for expression in found:
                inline.setdefault(expression, line["bbox"])
    if not inline:
        return []
    actual = Counter()
    for block in rendered.get_text("blocks", flags=pymupdf.TEXTFLAGS_TEXT):
        lines = block[4].splitlines()
        single = Counter(e for line in lines for e in expressions(line))
        joined = Counter(expressions(" ".join(lines)))
        actual.update(single | joined)
    return [issue("inline_equation_changed", inline[key], count=count)
            for key, count in (expected - actual).items() if key in inline]


def inspect_page(source, rendered, originals=None, equation_regions=None, gutter=None):
    old = list(glyphs(source)) if originals is None else originals
    new = list(glyphs(rendered))
    equations = list(protected_equations(source)) if equation_regions is None else equation_regions
    boxes = [box for _, box in equations]
    if any(abs(a - b) > 0.8 for a, b in zip(source.rect, rendered.rect, strict=True)):
        return [issue("page_geometry", rendered.rect)]
    issues = inline_equation_issues(source, rendered) if any(g.text in "=≤≥≈≠" for g in old) else []
    original_tokens = Counter(MATH_TOKEN.findall(source.get_text())) if any(g.text == "Z" for g in old) else Counter()
    if any(g.text in "₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹" for g in old):
        scripts = Counter(w for w in INDEXED_NAME.findall(source.get_text()) if not w[-1].isascii())
        missing = scripts - Counter(INDEXED_NAME.findall(rendered.get_text()))
        if missing:
            issues.append(issue("index_notation_changed", rendered.rect, severe=False, count=missing.total()))
    src_paths, dst_paths = source.get_drawings(), rendered.get_drawings()
    src_rules = list(equation_strokes(src_paths)) if equations else []
    dst_rules = list(equation_strokes(dst_paths)) if src_rules else []
    for label, box in equations:
        expected = equation_signature(old, box)
        # Fraction bars and matrix brackets may be drawn without a text glyph.
        missing = sum(1 for rule in src_rules if box.contains(rule.tl) and box.contains(rule.br)
                      and not any(all(abs(a - b) < .8 for a, b in zip(rule, other, strict=True))
                                  for other in dst_rules))
        if missing or expected and not equation_matches(expected, equation_signature(new, box)):
            issues.append(issue("equation_changed", box, equation=label, missing_strokes=missing))
    old_invalid = Counter((g.text, g.font) for g in old if invalid(g))
    for g in (g for g in new if invalid(g)):
        key = g.text, g.font
        if old_invalid[key]:
            old_invalid[key] -= 1
        else:
            issues.append(issue("invalid_glyph", g.box))
    for line in visible_lines(rendered, full=not rendered.rotation):
        box = pymupdf.Rect(line["bbox"])
        text = "".join(span["text"] for span in line["spans"])
        for token in MATH_TOKEN.findall(text):
            if original_tokens[token] > 0:
                original_tokens[token] -= 1
            else:
                issues.append(issue("placeholder_leaked", box))
        if len(text.strip()) > 4 and box.get_area() > 0:
            if box.get_area() - (box & rendered.rect).get_area() > 4 and (
                box.x0 < rendered.rect.x0 - 2 or box.x1 > rendered.rect.x1 + 2
                or box.y0 < rendered.rect.y0 - 2 or box.y1 > rendered.rect.y1 + 2
            ):
                issues.append(issue("text_overflow", box))
            if gutter and box.x0 < gutter - 12 and box.x1 > gutter + 12 and not any(
                l["bbox"][0] < gutter - 12 and l["bbox"][2] > gutter + 12
                and abs(l["bbox"][1] - box.y0) < 12 for l in visible_lines(source)
            ):
                issues.append(issue("column_crossing", box))
        for span in line["spans"]:
            if len(span["text"].split()) >= 3 and span["size"] < 6:
                r = pymupdf.Rect(span["bbox"])
                peers = [g.size for g in old if not MATH_FACE.search(g.font) and inside(g, r + (-3, -3, 3, 3))]
                if peers and min(peers) >= 8:
                    issues.append(issue("small_font", r, severe=False))
    issues.extend(overlap_issues(old, new, boxes, gutter))
    issues.extend(mixed_source_issues(rendered, old, new, boxes))
    if old and not new:
        issues.append(issue("missing_text_layer", rendered.rect))
    elif old:
        for block in source.get_text("blocks"):
            box = pymupdf.Rect(block[:4])
            if block[6] == 0 and len(block[4].split()) >= 8 and not any(inside(g, box) for g in new):
                issues.append(issue("possible_missing_paragraph", box, severe=False))
    expected_images, images = image_boxes(source), image_boxes(rendered)
    for rect in expected_images:
        if not any(rect.get_area() and (rect & im).get_area() / max(rect.get_area(), im.get_area()) > .94
                   for im in images):
            issues.append(issue("image_displaced", rect))
    # A vector path may be split or moved into forms by the writer. An inventory
    # difference is advisory unless text collides with a protected region.
    if src_paths and len(dst_paths) < len(src_paths) * .7:
        issues.append(issue("vector_inventory_changed", source.rect, severe=False))
    return issues


def invalid(glyph):
    return glyph.gid == 0 or glyph.text in ("\ufffd", "\ufffe", "\uffff") or unicodedata.category(glyph.text) in ("Cc", "Cs")


def isolated_equation(region, lines):
    """A redaction removes whole glyphs even if only their edge is touched."""
    for line in lines:
        if not region.intersects(line["bbox"]):
            continue
        if not region.contains(line["bbox"]):
            return False
        for span in line["spans"]:
            if not MATH_FACE.search(span["font"]) and re.search(r"[^\W\d_]{4,}", span["text"]):
                return False
    return True


def restore_region(original, page, region, *, equation=False):
    """Replace an isolated region and avoid painting its original strokes twice."""
    from pdf_layout import apply_text_redactions, remove_text

    def clear(target):
        if equation:
            target.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                                    graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED)
        else:
            apply_text_redactions(target)

    remove_text(page, region)
    clear(page)
    # Import text clipped to the region from a scratch copy, never the whole page's
    # hidden text layer. Keep artwork that crosses the boundary intact.
    with pymupdf.open() as art:
        art.insert_pdf(original.parent, from_page=original.number, to_page=original.number, annots=False)
        src = art[0]
        for outside in (pymupdf.Rect(0, 0, src.rect.width, region.y0),
                        pymupdf.Rect(0, region.y1, src.rect.width, src.rect.height),
                        pymupdf.Rect(0, region.y0, region.x0, region.y1),
                        pymupdf.Rect(region.x1, region.y0, src.rect.width, region.y1)):
            if not outside.is_empty:
                remove_text(src, outside)
        clear(src)
        if not any((path["rect"] + (-.5, -.5, .5, .5)).intersects(region) for path in src.get_drawings()):
            src.add_redact_annot(src.rect, fill=False, cross_out=False)
            src.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                                 graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                                 text=pymupdf.PDF_REDACT_TEXT_NONE)
        clip = region & src.rect
        if not clip.is_empty:
            page.show_pdf_page(clip, art, 0, clip=clip, keep_proportion=False)


def paragraph_bands(page, gutter, equations):
    if not gutter:
        return
    for lo, hi in ((page.rect.x0, gutter), (gutter, page.rect.x1)):
        blockers = [b for _, b in equations if lo <= b.x0 and b.x1 <= hi]
        blockers.extend(b for b in image_boxes(page) if b.x0 < hi and b.x1 > lo)
        prose = [(pymupdf.Rect(line["bbox"]), line) for line in visible_lines(page)
                 if lo <= line["bbox"][0] and line["bbox"][2] <= hi
                 and sum(bool(re.search(r"[A-Za-z]{3,}", s["text"])) for s in line["spans"]) >= 1
                 and len("".join(s["text"] for s in line["spans"]).split()) >= 5]
        if prose:
            left = min(box.x0 for box, _ in prose)
            for box, _ in prose:
                if not 6 < box.x0 - left < 24 or any(b.intersects(box) for b in blockers):
                    continue
                # Split on a conventional first-line indent only when the
                # previous body line actually ends before that indentation.
                previous = max((other for other, _ in prose if other.y0 < box.y0 - 2),
                               key=lambda item: item.y0, default=None)
                if previous and previous.y1 <= box.y0 and previous.x1 < hi - 20:
                    cut = (previous.y1 + box.y0) / 2
                    blockers.append(pymupdf.Rect(lo, cut, hi, cut))
        blockers.sort(key=lambda b: b.y0)
        top = page.rect.y0
        for box in blockers + [pymupdf.Rect(lo, page.rect.y1, hi, page.rect.y1)]:
            if box.y0 > top + 5:
                yield pymupdf.Rect(lo, top, hi, box.y0)
            top = max(top, box.y1)


def wrap_prose(text, font, width, size, *, keep_assignments=False):
    """Use measured advances, with no discretionary breaks inside a Latin word."""
    lines, line = [], ""
    if keep_assignments:
        for pattern in (INLINE_EQUATION, ASSIGNMENT, MEASUREMENT):
            text = pattern.sub(lambda m: re.sub(r"\s+", "\u00a0", m[0]), text)
    for word in text.split(" ") if keep_assignments else text.split():
        word = word.replace("\u00a0", " ")
        if font.text_length(word, fontsize=size) > width:
            return None
        joined = f"{line} {word}" if line else word
        if font.text_length(joined, fontsize=size) > width:
            lines.append(line)
            line = word
        else:
            line = joined
    return lines + [line] if line else lines


def reflow_broken_paragraphs(source, rendered, gutter, equations, fingerprints):
    """Rewrap plain, uniformly styled blocks. Never guess whether two syllables form a word."""
    from babeldoc.const import CACHE_FOLDER
    from pdf_layout import apply_text_redactions, remove_text

    font_path = Path(CACHE_FOLDER) / "fonts/NotoSerif-Regular.ttf"
    if not font_path.is_file():
        return []
    # Clipping first can silently lose the end of a line when reconstructing
    # a paragraph. Overflow is handled separately with its full glyph run.
    blocks = rendered.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT, clip=pymupdf.INFINITE_RECT())["blocks"]
    font = obstacles = source_expressions = None
    changes = []
    for block in blocks:
        lines = block.get("lines", ())
        if not 2 <= len(lines) <= 24 or any(line["dir"] != (1, 0) for line in lines):
            continue
        rows = ["".join(s["text"] for s in line["spans"]) for line in lines]
        joined, spaced = "".join(rows), " ".join(rows)
        # The renderer retains a trailing space at normal word breaks. Require
        # a full match against the validated text before joining any letters.
        raw = "\n".join(rows)
        letters_touch = any(a and b and a[-1].isalpha() and b[0].isalpha() for a, b in zip(rows, rows[1:]))
        broken = bool(fingerprints and letters_touch and paragraph_fingerprint(joined) in fingerprints
                      and paragraph_fingerprint(spaced) not in fingerprints)
        if not broken and (letters_touch or not (
                re.search(r"[=≤≥≈≠+−*/×·÷±-]\s*\n|\n\s*[=≤≥≈≠+−*/×·÷±-]|[=≤≥≈≠] *\d+ +[,.;]", raw)
                or any("\n" in m[0] for m in MEASUREMENT.finditer(raw)))):
            continue
        text = " ".join((joined if broken else spaced).split())
        if re.search(r"[\[\]{}<>∑∫√\\\u200b\u00ad]", CITATION.sub("", text)) or len(text.split()) < 5:
            continue
        def expressions(value):
            return Counter(re.sub(r"\s+", "", m[0]) for p in (INLINE_EQUATION, MEASUREMENT) for m in p.finditer(value))

        required = expressions(text)
        if not broken or required:
            if source_expressions is None:
                source_expressions = expressions(source.get_text())
            if not required or required - source_expressions:
                continue
        if re.search(r"[=≤≥≈≠]", INLINE_EQUATION.sub("", text)):
            continue
        text = re.sub(r"(?<=\d) +(?=[,.;])", "", text)
        first = lines[0]["spans"][0]
        x, baseline = first["origin"]
        pts = first["size"]
        if not 7 <= pts <= 20 or any(abs(line["bbox"][0] - x) > 1 for line in lines):
            continue
        if any(re.sub(r"[^a-z]", "", span["font"].casefold()) != "notoserifregular"
               or abs(span["size"] - pts) > .1 or span["color"] != first["color"]
               or abs(span["origin"][1] - line["spans"][0]["origin"][1]) > .1
               for line in lines for span in line["spans"]):
            continue
        if font is None:
            font = pymupdf.Font(fontfile=str(font_path))
            obstacles = [box for _, box in equations] + [link["from"] for link in rendered.get_links()]
            for page in (source, rendered):
                obstacles.extend(image_boxes(page))
                obstacles.extend(d["rect"] + (-.5, -.5, .5, .5) for d in page.get_drawings())
        if any(not font.has_glyph(ord(c), fallback=False) for c in text):
            continue
        box = pymupdf.Rect(block["bbox"])
        wrapped = wrap_prose(text, font, box.width + .1, pts, keep_assignments=True)
        if not wrapped or len(wrapped) > len(rows) + 2:
            continue
        step = 1.3 * pts
        band = box | pymupdf.Rect(x, baseline - font.ascender * pts, box.x1 + .1,
                                  baseline + step * (len(wrapped) - 1) - font.descender * pts)
        if (not rendered.rect.contains(band) or (gutter and band.x0 < gutter < band.x1)
                or any(ob.intersects(band) for ob in obstacles)
                or any(b is not block and band.intersects(b["bbox"]) for b in blocks)):
            continue
        remove_text(rendered, box)
        apply_text_redactions(rendered)
        for i, row in enumerate(wrapped):
            rendered.insert_text((x, baseline + step * i), row, fontsize=pts, fontname="dichqaserif",
                                 fontfile=str(font_path), color=pymupdf.sRGB_to_pdf(first["color"]))
        obstacles.append(band)
        changes.append({"action": "rewrap_paragraph", "bbox": list(box)})
    return changes


def rewrap_overflow(source, rendered, region, gutter, *, enlarge=False, equations=()):
    """Reflow an isolated plain line into a source-aligned free band."""
    from babeldoc.const import CACHE_FOLDER
    from pdf_layout import apply_text_redactions, remove_text

    font_path = Path(CACHE_FOLDER) / "fonts/NotoSerif-Regular.ttf"
    if not font_path.is_file():
        return False
    matches = [line for line in visible_lines(rendered, full=True)
               if all(abs(a - b) < .1 for a, b in zip(region, line["bbox"], strict=True))]
    if len(matches) != 1:
        return False
    spans = matches[0]["spans"]
    if not all(re.sub(r"[^a-z]", "", span["font"].casefold()) == "notoserifregular"
               and span["color"] == spans[0]["color"]
               and abs(span["size"] - spans[0]["size"]) < .25 for span in spans):
        return False
    text = "".join(span["text"] for span in spans)
    if not text.strip() or re.search(r"[\[\]{}<>∑∫√=]", text):
        return False
    right_edge = gutter - 4 if gutter and region.x0 < gutter else source.rect.x1 - 6
    neighbors = [pymupdf.Rect(line["bbox"]) for line in visible_lines(source)
                 if line["bbox"][0] < right_edge and line["bbox"][2] <= right_edge + 4
                 and abs(region.x0 - line["bbox"][0]) < 20 and abs(region.y0 - line["bbox"][1]) < 54]
    if not neighbors:
        return False
    right = min(right_edge, max(box.x1 for box in neighbors) + 2)
    obstacles = [pymupdf.Rect(line["bbox"]) for line in visible_lines(rendered, full=True)
                 if any(abs(x - y) > .1 for x, y in zip(line["bbox"], region, strict=True))]
    obstacles += image_boxes(source) + image_boxes(rendered)
    obstacles.extend(box for _, box in equations)
    for page in (source, rendered):
        obstacles.extend(path["rect"] + (-.5, -.5, .5, .5) for path in page.get_drawings())
    obstacles.extend(link["from"] for link in rendered.get_links())
    if any(box.intersects(region) for box in obstacles):
        return False
    bottom = min([source.rect.y1 - 6, region.y1 + spans[0]["size"] * 2] +
                 [box.y0 - 1 for box in obstacles if box.x0 < right and box.x1 > region.x0
                  and box.y0 >= region.y1])
    font = pymupdf.Font(fontfile=str(font_path))
    if any(not font.has_glyph(ord(char), fallback=False) for char in text if not char.isspace()):
        return False
    size = spans[0]["size"]
    if enlarge:
        neighbors_sizes = [span["size"] for line in visible_lines(source) for span in line["spans"]
                           if abs(line["bbox"][0] - region.x0) < 20
                           and abs(line["bbox"][1] - region.y0) < 14
                           and len(span["text"].split()) >= 3]
        if not neighbors_sizes:
            return False
        size = max(size, min(neighbors_sizes))
    baseline = spans[0]["origin"][1]
    for scale, leading in ((1, 1.25), (1, 1.12), (.94, 1.12), (.88, 1.12), (.84, 1.08), (.80, 1.06)):
        pts = max(7.5, size * scale)
        lines = wrap_prose(" ".join(text.split()), font, right - region.x0, pts, keep_assignments=True)
        if not lines or baseline + (len(lines) - 1) * pts * leading - font.descender * pts > bottom:
            continue
        band = pymupdf.Rect(region.x0, baseline - font.ascender * pts, right,
                            baseline + (len(lines) - 1) * pts * leading - font.descender * pts)
        if not rendered.rect.contains(band) or any(box.intersects(band) for box in obstacles):
            continue
        remove_text(rendered, region)
        apply_text_redactions(rendered)
        for index, line in enumerate(lines):
            rendered.insert_text((region.x0, baseline + index * pts * leading), line,
                                 fontname="dichqaserif", fontfile=str(font_path), fontsize=pts,
                                 color=pymupdf.sRGB_to_pdf(spans[0]["color"]))
        return True
    return False


def separate_prose_lines(source, rendered, collision, gutter, equations):
    """Separate a compact overlap, keeping all original and new positions clear."""
    from babeldoc.const import CACHE_FOLDER
    from pdf_layout import apply_text_redactions, remove_text

    path = Path(CACHE_FOLDER) / "fonts/NotoSerif-Regular.ttf"
    if not path.is_file():
        return False
    lines = list(visible_lines(rendered, full=True))
    group = [line for line in lines if collision.intersects(line["bbox"])]
    if not 2 <= len(group) <= 5:
        return False
    group.sort(key=lambda line: line["spans"][0]["origin"][1])
    font = pymupdf.Font(fontfile=str(path))
    first = group[0]["spans"][0]
    size = first["size"]
    if size < 7 or size > 20:
        return False
    band = pymupdf.Rect()
    original = pymupdf.Rect()
    previous, baseline = None, first["origin"][1]
    placements = []
    for line in group:
        spans = line["spans"]
        x, y = spans[0]["origin"]
        text = "".join(span["text"] for span in spans)
        if (len(text.split()) < 2 or re.search(r"[\[\]{}<>∑∫√=]", text)
                or any(not font.has_glyph(ord(c), fallback=False) for c in text if not c.isspace())
                or any(re.sub(r"[^a-z]", "", s["font"].casefold()) != "notoserifregular"
                       or abs(s["size"] - size) > .1 or abs(s["origin"][1] - y) > .1
                       or s["color"] != first["color"] for s in spans)):
            return False
        # Identical baselines have ambiguous reading order (often shadow text).
        if previous is not None:
            if y - previous < .5:
                return False
            baseline = max(y, baseline + size * 1.30)
        previous = y
        width = font.text_length(text, fontsize=size)
        original |= pymupdf.Rect(line["bbox"])
        band |= pymupdf.Rect(x, baseline - font.ascender * size, x + width, baseline - font.descender * size)
        placements.append(((x, baseline), text))
    obstacles = [pymupdf.Rect(line["bbox"]) for line in lines if line not in group]
    obstacles.extend(box for _, box in equations)
    for page in (source, rendered):
        obstacles.extend(image_boxes(page))
        obstacles.extend(path["rect"] + (-.5, -.5, .5, .5) for path in page.get_drawings())
    obstacles.extend(link["from"] for link in rendered.get_links())
    # At the bottom of a page or just above a diagram the lower line cannot
    # move down by a full line. Borrow only the missing space from above.
    bottom = min([rendered.rect.y1] + [box.y0 - 1 for box in obstacles
                                      if box.y0 >= original.y1 and box.x0 < band.x1 and box.x1 > band.x0])
    rise = max(0, band.y1 - bottom)
    band = original | (band + (0, -rise, 0, -rise))
    if rise > size * 1.3 or not rendered.rect.contains(band) or (gutter and band.x0 < gutter < band.x1):
        return False
    if any(box.intersects(band) for box in obstacles):
        return False
    remove_text(rendered, band)
    apply_text_redactions(rendered)
    for (x, y), text in placements:
        rendered.insert_text((x, y - rise), text, fontname="dichqaserif", fontfile=str(path),
                             fontsize=size, color=pymupdf.sRGB_to_pdf(first["color"]))
    return True


def rendered_math_issues(page):
    text = page.get_text()
    findings = []
    if RAW_LATEX.search(text):
        findings.append(issue("raw_latex_leak", page.rect, severe=False))
    # This label can wrap when a column is narrow.
    if any(token in " ".join(text.split()) for token in (MATH_RENDER_FAILURE, "[Lỗi hiển thị công thức]")):
        findings.append(issue("math_render_failed", page.rect, severe=False))
    return findings


def reflow_body_metrics(lines):
    sizes = []
    bounds = []
    for line in lines:
        spans = line["spans"]
        letter_counts = [sum(c.isalpha() for c in span["text"]) for span in spans]
        if sum(letter_counts) < 15:
            continue
        for span, count in zip(spans, letter_counts, strict=True):
            sizes.extend([span["size"]] * count)
        bounds.append(line["bbox"])
    if not sizes:
        return None, 0, 0
    # Ignore isolated headings, sidenotes and other horizontal outliers.
    trim = len(bounds) // 10
    width = sorted(box[2] for box in bounds)[-1 - trim] - sorted(box[0] for box in bounds)[trim]
    return median(sizes), width, len(bounds)


def inspect_reflow(source, rendered, *, compare_prose=False):
    # Chromium maps a shaped cluster to logical text via PDF ActualText.
    # Its component glyphs can lack individual Unicode mappings, even when
    # the selectable text and all visible glyph IDs are present.
    text = rendered.get_text()
    shaped = ("\ufffd" not in text and re.search(r"[\u0900-\u097f\u0e00-\u0e7f]", text)
              and b"/ActualText" in rendered.read_contents())
    findings = [issue("invalid_glyph", glyph.box, severe=False) for glyph in glyphs(rendered)
                if invalid(glyph) and not (shaped and glyph.gid > 0 and glyph.text == "\ufffd")]
    findings.extend(rendered_math_issues(rendered))
    if abs(source.rect.width - rendered.rect.width) > .8 or rendered.rect.height < source.rect.height - .8:
        findings.append(issue("page_geometry", rendered.rect))
    elif rendered.rect.height > source.rect.height + .8:
        findings.append(issue("reflow_extended_page", rendered.rect, severe=False,
                              original_height=round(source.rect.height, 2)))
    rendered_lines = list(visible_lines(rendered, full=not rendered.rotation))
    for line in rendered_lines:
        box = pymupdf.Rect(line["bbox"])
        if box.get_area() - (box & rendered.rect).get_area() > 4:
            findings.append(issue("text_overflow", box, severe=False))
    src_size, src_width, src_lines = reflow_body_metrics(visible_lines(source))
    dst_size, dst_width, dst_lines = reflow_body_metrics(rendered_lines)
    if dst_size is not None and dst_size < 7:
        findings.append(issue("small_font", rendered.rect, severe=False,
                              source_pt=round(src_size, 2) if src_size else None, rendered_pt=round(dst_size, 2)))
    if min(src_lines, dst_lines) >= 6 and dst_width < .65 * src_width:
        findings.append(issue("excessive_shrink", rendered.rect, severe=False,
                              source_width=round(src_width, 2), rendered_width=round(dst_width, 2)))
    if compare_prose:
        from translation_quality import english_prose, normalize

        target = " " + normalize(rendered.get_text()) + " "
        for block in source.get_text("blocks"):
            if block[6] != 0:
                continue
            candidates = re.split(r"(?<=[.!?])\s+", block[4])
            if any(english_prose(text) and " " + normalize(text) + " " in target for text in candidates):
                findings.append(issue("source_prose_rendered", rendered.rect, severe=False))
                break
    return findings


def quality_gate(original, translated, destination, *, stop=None, source_retained=(), compare_prose=False,
                 reflow=False, fingerprints=()):
    """Return per-page evidence. Re-validate isolated regions, then use a clean source page."""
    report = []
    with pymupdf.open(original) as src, pymupdf.open(translated) as dst:
        if src.page_count != dst.page_count:
            raise ValueError("QA page count differs from input")
        retained = []
        for index, (source, rendered) in enumerate(zip(src, dst, strict=True)):
            if stop is not None and stop.exists():
                return None
            if reflow:
                findings = inspect_reflow(source, rendered, compare_prose=compare_prose)
                status = "FAILED" if any(f["severity"] == "FAILED" for f in findings) else (
                    "WARNING" if findings else "PASS")
                residue = [finding for finding in findings if finding["code"] == "source_prose_rendered"]
                report.append({"page": index + 1, "source_prose": residue, "status": status, "before": findings,
                               "after": findings, "before_source_fallback": [], "actions": []})
                continue
            originals = list(glyphs(source))
            equations = list(protected_equations(source))
            gutter = columns(source)
            before = inspect_page(source, rendered, originals, equations, gutter)
            active = before
            actions = []
            if not source.rotation and not rendered.rotation and index not in source_retained:
                repaired_regions = []
                target_lines = list(visible_lines(rendered, full=True)) if equations else []
                for finding in before:
                    rect = pymupdf.Rect(finding["bbox"])
                    region = rect + (-.3, -.3, .3, .3)
                    if (finding["code"] == "equation_changed"
                            and not any(r.intersects(region) for r in repaired_regions)
                            and isolated_equation(region, target_lines)):
                        restore_region(source, rendered, region, equation=True)
                        repaired_regions.append(rect)
                        actions.append({"action": "restore_equation", "bbox": finding["bbox"]})
                actions.extend(reflow_broken_paragraphs(source, rendered, gutter, equations, fingerprints))
                if actions:
                    active = inspect_page(source, rendered, originals, equations, gutter)
                tried_rewrap = set()
                for _ in range(6):
                    repaired = False
                    for finding in active:
                        key = (finding["code"], tuple(finding["bbox"]))
                        if key in tried_rewrap or finding["code"] not in (
                                "text_overflow", "column_crossing", "small_font", "text_overlap"):
                            continue
                        tried_rewrap.add(key)
                        rect = pymupdf.Rect(finding["bbox"])
                        overlap = finding["code"] == "text_overlap"
                        fixed = (separate_prose_lines(source, rendered, rect, gutter, equations) if overlap else
                                 rewrap_overflow(source, rendered, rect, gutter, equations=equations,
                                                 enlarge=finding["code"] == "small_font"))
                        if fixed:
                            actions.append({"action": "separate_lines" if overlap else "rewrap_prose",
                                            "bbox": finding["bbox"]})
                            active = inspect_page(source, rendered, originals, equations, gutter)
                            repaired = True
                            break
                    if not repaired:
                        break
                overlap_codes = ("source_text_overlap", "text_overlap")
                protected_art = image_boxes(source) + [pymupdf.Rect(d["rect"]) for d in source.get_drawings()]
                for band in paragraph_bands(source, gutter, equations):
                    if (band.height > 145 or any(box.intersects(band) for box in protected_art)
                            or not any(inside(g, band) for g in originals)):
                        continue
                    band_findings = [
                        f for f in active
                        if f["code"] in (*overlap_codes, "invalid_glyph", "mixed_source_line")
                        and band.contains((pymupdf.Rect(f["bbox"]).tl + pymupdf.Rect(f["bbox"]).br) / 2)
                    ]
                    if not band_findings:
                        continue
                    restore_region(source, rendered, band)
                    actions.append({"action": "retain_source_region", "bbox": list(band)})
                if actions:
                    active = inspect_page(source, rendered, originals, equations, gutter)
            unresolved = active
            if index in source_retained or any(f["severity"] == "FAILED" for f in active):
                retained.append(index)
                actions.append({"action": "retain_source_page"})
                active = inspect_page(source, source, originals, equations, gutter)
            status = "FAILED" if any(f["severity"] == "FAILED" for f in active) else (
                "WARNING" if active or any(a["action"].startswith("retain_source") for a in actions) else "PASS"
            )
            residue = []
            if compare_prose:
                from translation_quality import pdf_source_residue

                residue = pdf_source_residue(source, source if index in retained else rendered)
                if residue and status == "PASS":
                    status = "WARNING"
            report.append({"page": index + 1, "source_prose": residue, "status": status, "before": before, "after": active,
                           "before_source_fallback": unresolved if index in retained else [], "actions": actions})
        if retained:
            # Replace pages in place, avoiding a rebuilt page tree for good pages.
            for i in reversed(retained):
                dst.delete_page(i)
                dst.insert_pdf(src, from_page=i, to_page=i, start_at=i)
        if destination is not None:
            dst.save(destination, garbage=3, deflate=True)
    return report


def quality_status(pages, segments=()):
    if any(item["status"] == "FAILED" for item in pages):
        return "FAILED"
    if segments or any(item["status"] == "WARNING" for item in pages):
        return "WARNING"
    return "PASS"


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("translated", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.report.exists() or args.output.resolve() == args.report.resolve():
        parser.error("Use new, separate paths for the PDF and report.")
    report = quality_gate(args.source, args.translated, args.output)
    status = quality_status(report)
    args.report.write_text(json.dumps({"status": status, "pages": report}, ensure_ascii=False, indent=2), encoding="utf-8")
    raise SystemExit(2 if status == "FAILED" else 0)
