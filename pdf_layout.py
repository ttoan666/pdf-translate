"""Conservative layout hints for diagrams and compact ruled tables in BabelDOC."""

from pathlib import Path
import re

import pymupdf

from pdf_layout_runtime import (INLINE_EQUATION, MATH_FACE, MATH_TOKEN, InlineFormula, figure_boxes,
                                formula_token, inline_formula_parts, line_rows, restore_citation_links)

from pdf_quality import columns

CAPTION = re.compile(r"^(figure|fig\.|table)\s+\d+(?:[.-]\d+)*\b", re.I)
BIT = re.compile(r"(?<!\d)[01]{4,12}(?!\d)")


def horizontal_rules(page):
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] == "l":
                _, start, end = item
                if abs(start.y - end.y) < 0.8 and abs(start.x - end.x) >= 85:
                    yield min(start.x, end.x), max(start.x, end.x), start.y


def protected_regions(page):
    if page.rotation:
        return []
    lines = [
        (pymupdf.Rect(line["bbox"]), "".join(span["text"] for span in line["spans"]))
        for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
        for line in block.get("lines", ())
    ]
    captions = [(box, CAPTION.match(text.strip())) for box, text in lines]
    captions = [(box, match[1].lower()) for box, match in captions if match]
    if not captions:
        return []
    rules = list(horizontal_rules(page))
    regions = []
    gutter = columns(page) if any(name != "table" for _, name in captions) else None
    artwork = figure_boxes(page) if gutter is not None else []
    for caption, name in captions:
        if name == "table":
            # Rules of one table share their horizontal endpoints. Require several
            # separators and keep the caption outside the protected cells.
            for left, right, top in sorted(rules, key=lambda rule: rule[2]):
                if not 0 <= top - caption.y1 <= 20 or not left <= caption.x0 <= right:
                    continue
                rows = sorted({y for x0, x1, y in rules if abs(x0 - left) < 2
                               and abs(x1 - right) < 2 and top <= y <= top + 140})
                contiguous = [rows[0]]
                for row in rows[1:]:
                    if row - contiguous[-1] > 32:
                        break
                    contiguous.append(row)
                if len(contiguous) >= 4:
                    regions.append(("table", pymupdf.Rect(left - 1, top - 1, right + 1, contiguous[-1] + 1)))
                    break
        else:
            # Raster content already survives translation. Protect selectable plot
            # labels only when the drawing is wide and has a nearby caption below.
            wide = next((box for box in artwork
                         if box.width >= .55 * page.rect.width and box.x0 < gutter < box.x1
                         and 0 <= caption.y0 - box.y1 <= 28
                         and caption.x0 < box.x1 and caption.x1 > box.x0
                         and any(box.contains(label) and text.strip() for label, text in lines)), None)
            if wide is not None:
                regions.append(("figure", wide))
                continue
            # A row of bit strings beneath a long axis is part of the drawing.
            # Its labels must stay at their own x/y coordinates.
            for left, right, axis in sorted(rules, key=lambda rule: rule[2], reverse=True):
                if not 22 < caption.y0 - axis < 160:
                    continue
                bit_lines = [(box, text) for box, text in lines if axis < box.y0 < caption.y0
                             and left - 7 < box.x0 < right and BIT.search(text)]
                if sum(len(BIT.findall(text)) for _, text in bit_lines) >= 8:
                    bottom = min(max(box.y1 for box, _ in bit_lines) + 1.5, caption.y0 - 3)
                    regions.append(("figure", pymupdf.Rect(left - 4, axis - 2, right + 4, bottom)))
                    break
    return [(kind, pymupdf.Rect(bounds) & page.rect)
            for kind, bounds in dict.fromkeys((kind, tuple(region)) for kind, region in regions)]


CELL_TERMS = {
    "system": "Hệ",
    "range": "Phạm vi",
    "unsigned": "Không dấu",
    "sign/magnitude": "Dấu–độ lớn",
    "sign-magnitude": "Dấu–độ lớn",
    "two's complement": "Mã bù hai",
}


def mixed_style_openings(page):
    """One plain-prose line whose italic lead-in follows a short heading."""
    rows = [line for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
            for line in block.get("lines", ())]
    for heading, line in zip(rows, rows[1:]):
        spans = line["spans"]
        text = "".join(span["text"] for span in spans)
        first, last = spans[0], spans[-1]
        heading_text = "".join(span["text"] for span in heading["spans"])
        if (len(spans) < 2 or not first["flags"] & 2 or last["flags"] & 2
                or len(first["text"].split()) < 2 or len(last["text"].split()) < 4
                or len(heading_text) > 60 or not 0 <= line["bbox"][1] - heading["bbox"][3] < 9
                or abs(line["bbox"][0] - heading["bbox"][0]) > 3 or line["dir"] != (1, 0)
                or any(abs(span["origin"][1] - first["origin"][1]) > 0.5
                       or abs(span["size"] - first["size"]) > 0.5 for span in spans)
                or any(ord(char) < 32 for char in text)):
            continue
        yield pymupdf.Rect(line["bbox"]), text, first


def remove_text(page, box):
    page.add_redact_annot(box, fill=False, cross_out=False)


def apply_text_redactions(page):
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                          graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)


def mask_plain_equations(page, blockers, font, allocate, values):
    """Rewrite complete, single-column prose blocks in their original line order.

    Redacting just the equation line appends it after the rest of the paragraph
    in a PDF's drawing order. BabelDOC would then translate two broken sentences.
    """
    from engine_runtime import is_code_listing

    blocks = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
    unsupported = pymupdf.TEXT_FONT_MONOSPACED | pymupdf.TEXT_FONT_SUPERSCRIPT
    occupied = [pymupdf.Rect(line["bbox"]) for b in blocks for line in b.get("lines", ())]
    protected = blockers + [link["from"] for link in page.get_links()]
    for block in blocks:
        lines = block.get("lines", ())
        texts = ["".join(s["text"] for s in line["spans"]) for line in lines]
        if not any(INLINE_EQUATION.search(text) for text in texts):
            continue
        if any(is_code_listing(text) or "://" in text or "`" in text or not text.strip()
               or (INLINE_EQUATION.search(text) and not re.search(r"[^\W\d_]{3,}", INLINE_EQUATION.sub(" ", text)))
               for text in texts):
            continue
        first = lines[0]["spans"][0]
        rows = []
        previous = None
        for line, text in zip(lines, texts, strict=True):
            box = pymupdf.Rect(line["bbox"])
            span = line["spans"][0]
            size, baseline = span["size"], span["origin"][1]
            if (line["dir"] != (1, 0) or not page.rect.contains(box)
                    or any(box.intersects(other) for other in protected)
                    or abs(size - first["size"]) > .5
                    or abs(span["origin"][0] - first["origin"][0]) > size * 2.5
                    or previous is not None and not size * .85 < baseline - previous < size * 2
                    or any(MATH_FACE.search(part["font"]) or part["flags"] & unsupported
                           or abs(part["origin"][1] - baseline) > .3 or abs(part["size"] - size) > .3
                           or part["color"] != span["color"] for part in line["spans"])):
                break
            # A thin strip through the middle of each glyph avoids clipping
            # neighboring ascenders and descenders in a tightly spaced paragraph.
            y = baseline - size * .35
            strip = pymupdf.Rect(box.x0 + .05, y - .25, box.x1 - .05, y + .25)
            if strip.is_empty or sum(strip.intersects(other) for other in occupied) != 1:
                break
            masked = INLINE_EQUATION.sub("ZXM000Q", text)
            if not all(font.has_glyph(ord(c), fallback=False) for c in masked):
                break
            rows.append((strip, box, text, span))
            previous = baseline
        else:
            replacements = {}

            def replace(match):
                token = allocate()
                replacements[token] = match[0]
                return token or match[0]

            ready = [(strip, box, INLINE_EQUATION.sub(replace, text), span) for strip, box, text, span in rows]
            if None in replacements:
                return
            values.update(replacements)
            yield from ready


def prepare_pdf(source, prepared, stop=None, *, inline_text=None):
    """Give paragraph layout no text to regroup inside protected regions."""
    with pymupdf.open(source) as doc:
        regions_by_page = {}
        changed = False
        formula_count = 0
        font_path = Path("/System/Library/Fonts/Supplemental/Times New Roman.ttf")
        if not font_path.is_file():
            from babeldoc.const import CACHE_FOLDER
            font_path = Path(CACHE_FOLDER) / "fonts/NotoSerif-Regular.ttf"
        font = pymupdf.Font(fontfile=str(font_path)) if font_path.is_file() else None
        # Tokens are resolved chapter-wide, so reserve literals even on later pages.
        reserved = set()
        if font:
            for page in doc:
                if stop is not None and stop.exists():
                    return False, {}
                reserved.update(MATH_TOKEN.findall(page.get_text().upper()))

        def allocate():
            nonlocal formula_count
            while formula_count < 36**3:
                token = formula_token(formula_count)
                formula_count += 1
                if token not in reserved:
                    return token

        for page in doc:
            if stop is not None and stop.exists():
                return False, {}
            if page.rotation:
                continue
            regions = protected_regions(page)
            openings = list(mixed_style_openings(page)) if font else []
            formulas = []
            formula_lines = {}
            plain_lines = []
            if font:
                lines = list(line_rows(page))
                for line, first, end, box, baseline, size in inline_formula_parts(lines):
                    if formula_count >= 36**3 or any(box.intersects(region) for _, region in regions):
                        continue
                    if any(box.intersects(other) for other, _, _ in openings):
                        continue
                    token = allocate()
                    if token is None:
                        break
                    formulas.append(InlineFormula(box, baseline, size, token))
                    _, replacements = formula_lines.setdefault(id(line), (line, {}))
                    replacements[first] = (end, token)
                if inline_text is not None:
                    blockers = [b for _, b in regions] + [b for b, _, _ in openings] + [f.box for f in formulas]
                    plain_lines = list(mask_plain_equations(page, blockers, font, allocate, inline_text))
            if not regions and not openings and not formulas and not plain_lines:
                continue
            changed = True
            if regions or formulas:
                regions_by_page[page.number] = regions + [("inline", formula) for formula in formulas]
            for _, region in regions:
                remove_text(page, region)
            for strip, *_ in plain_lines:
                remove_text(page, strip)
            for line, _ in formula_lines.values():
                for span in line["spans"]:
                    span_box = pymupdf.Rect(span["bbox"])
                    if span_box.width > 0.02 and span_box.height > 0.1:
                        remove_text(page, span_box + (0.01, 0.05, -0.01, -0.05))
            for box, _, _ in openings:
                # Avoid touching a superscript that begins on the following line.
                remove_text(page, pymupdf.Rect(box.x0, box.y0 + 1, box.x1, box.y1 - 1))
            apply_text_redactions(page)
            for _, box, text, span in plain_lines:
                anchor = pymupdf.Point(span["origin"])
                scale = box.width / font.text_length(text, fontsize=span["size"])
                page.insert_text(anchor, text, fontname="dichroman", fontfile=str(font_path), fontsize=span["size"],
                                 color=pymupdf.sRGB_to_pdf(span["color"]), morph=(anchor, pymupdf.Matrix(scale, 1)))
            for line, replacements in formula_lines.values():
                spans = line["spans"]
                runs = []
                index = 0
                while index < len(spans):
                    span = spans[index]
                    if index in replacements:
                        index, token = replacements[index]
                        runs.append((token, span["color"]))
                    else:
                        runs.append((span["text"], span["color"]))
                        index += 1
                box = pymupdf.Rect(line["bbox"])
                # Keep the source text and formula token together in drawing
                # order. Appending a marker by itself makes it a separate
                # paragraph even at the right coordinates.
                size = spans[0]["size"]
                y = spans[0]["origin"][1]
                text = "".join(value for value, _ in runs)
                scale = box.width / font.text_length(text, fontsize=size)
                if all(color == runs[0][1] for _, color in runs):
                    runs = [(text, runs[0][1])]
                x = box.x0
                for text, color in runs:
                    anchor = pymupdf.Point(x, y)
                    page.insert_text(anchor, text, fontname="dichroman", fontfile=str(font_path),
                                     fontsize=size, color=pymupdf.sRGB_to_pdf(color),
                                     morph=(anchor, pymupdf.Matrix(scale, 1)))
                    x += font.text_length(text, fontsize=size) * scale
            for box, text, span in openings:
                size = span["size"]
                width = font.text_length(text, fontsize=size)
                anchor = pymupdf.Point(span["origin"])
                page.insert_text(anchor, text, fontname="dichroman", fontfile=str(font_path), fontsize=size,
                                 morph=(anchor, pymupdf.Matrix(box.width / width, 1)))
        if changed:
            doc.save(prepared, garbage=3, deflate=True)
        return changed, regions_by_page


def translate_table_labels(page, tables):
    """Fit known glossary labels within their own cells and retain unknown cells."""
    font_path = Path("/System/Library/Fonts/Supplemental/Arial.ttf")
    if not tables or not font_path.is_file():
        return
    font = pymupdf.Font(fontfile=str(font_path))
    replacements = []
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        for line in block.get("lines", ()):
            if len(line["spans"]) != 1 or line["dir"] != (1, 0):
                continue
            span = line["spans"][0]
            text = span["text"].strip().lower().replace("’", "'")
            box = pymupdf.Rect(span["bbox"])
            table = next((rect for rect in tables if rect.contains(box)), None)
            target = CELL_TERMS.get(text)
            if table is None or target is None:
                continue
            midpoint = (table.x0 + table.x1) / 2
            left, right = (table.x0 + 4, midpoint - 4) if box.x1 <= midpoint else (midpoint + 4, table.x1 - 4)
            if box.x0 < left or box.x1 > right:
                continue
            size = min(span["size"], (right - left) / font.text_length(target, fontsize=1))
            if size < span["size"] * 0.85:
                continue
            width = font.text_length(target, fontsize=size)
            center = (box.x0 + box.x1) / 2
            x = min(max(left, center - width / 2), right - width)
            replacements.append((x, span["origin"][1], target, size, pymupdf.sRGB_to_pdf(span["color"])))
            remove_text(page, box)
    if replacements:
        apply_text_redactions(page)
    for x, y, target, size, color in replacements:
        page.insert_text((x, y), target, fontsize=size, fontname="dichcell",
                         fontfile=str(font_path), color=color)


def place_inline_formula(page, formula):
    hits = page.search_for(formula.token)
    if len(hits) != 1:
        raise ValueError("can't locate a complete inline formula in rendered PDF")
    slot = hits[0]
    spans = [span for block in page.get_text("dict", clip=slot)["blocks"]
             for line in block.get("lines", ()) for span in line["spans"]]
    if not spans:
        raise ValueError("can't locate inline formula baseline")
    baseline = spans[0]["origin"][1]
    # Keep the horizontal footprint inside the reserved word. Use the
    # rendered font size for height so hats and subscripts keep their baseline.
    scale = min(slot.width / formula.box.width, spans[0]["size"] / formula.size)
    top = baseline + (formula.box.y0 - formula.baseline) * scale
    x = (slot.x0 + slot.x1 - formula.box.width * scale) / 2
    target = pymupdf.Rect(x, top, x + formula.box.width * scale,
                         top + formula.box.height * scale)
    # Redact the center of each marker glyph instead of its whole bounding box.
    # Adjacent glyph boxes may overlap under serif kerning.
    chars = [char for block in page.get_text("rawdict", clip=slot + (-1, -1, 1, 1))["blocks"]
             for line in block.get("lines", ()) for span in line["spans"] for char in span["chars"]]
    at = "".join(char["c"] for char in chars).find(formula.token)
    if at < 0:
        raise ValueError("can't isolate rendered inline formula marker")
    for char in chars[at:at + len(formula.token)]:
        bounds = pymupdf.Rect(char["bbox"])
        x = (bounds.x0 + bounds.x1) / 2
        y = (bounds.y0 + bounds.y1) / 2
        remove_text(page, pymupdf.Rect(x - 0.15, y - 0.15, x + 0.15, y + 0.15))
    return target


def restore_pdf(source, rendered, output, regions, mode, alternating, translated_first, translate_tables,
                *, allow_source_fallback=False):
    """Restore protected geometry before writing the staged PDF."""
    failed = []
    with pymupdf.open(source) as original, pymupdf.open(rendered) as mono:
        if mono.page_count != original.page_count:
            raise ValueError("page count differs after PDF layout")
        for index, protected in regions.items():
            try:
                restore_page_regions(original, mono[index], index, protected, translate_tables)
            except (ValueError, RuntimeError):
                if not allow_source_fallback:
                    raise
                failed.append(index)
        for index in reversed(failed):
            mono.delete_page(index)
            mono.insert_pdf(original, from_page=index, to_page=index, start_at=index)
        restore_citation_links(original, mono)
        write_pdf_modes(original, mono, output, rendered.name.removesuffix(".mono.pdf"),
                        mode, alternating, translated_first)
    return failed


def restore_page_regions(original, dst, index, protected, translate_tables):
    src = original[index]
    if not (abs(src.rect.width - dst.rect.width) < 0.1 and abs(src.rect.height - dst.rect.height) < 0.1):
        raise ValueError("protected PDF page geometry changed")
    for kind, box in protected:
        if kind == "inline":
            continue
        inset = box + (0.75, 0.75, -0.75, -0.75)
        if dst.get_textbox(inset).strip():
            raise ValueError("translated text crosses a protected PDF region")
    placements = [(kind, value.box, place_inline_formula(dst, value)) if kind == "inline"
                  else (kind, value, value) for kind, value in protected]
    if any(kind == "inline" for kind, _, _ in placements):
        apply_text_redactions(dst)
    for kind, box, target in placements:
        # Remove text outside the clip from the imported form as well.
        # PDF readers can otherwise expose clipped text when searching.
        with pymupdf.open() as art:
            art.insert_pdf(original, from_page=index, to_page=index, annots=False)
            page = art[0]
            for outside in ((0, 0, page.rect.width, box.y0),
                            (0, box.y1, page.rect.width, page.rect.height),
                            (0, box.y0, box.x0, box.y1),
                            (box.x1, box.y0, page.rect.width, box.y1)):
                if not pymupdf.Rect(outside).is_empty:
                    remove_text(page, outside)
            apply_text_redactions(page)
            if kind == "table" and translate_tables:
                translate_table_labels(page, [box])
            dst.show_pdf_page(target, art, 0, clip=box, keep_proportion=False)

def write_pdf_modes(original, mono, output, name, mode, alternating, translated_first):
    if mode != "dual":
        mono.save(output / f"{name}.mono.pdf", garbage=3, deflate=True)
    if mode == "mono":
        return
    with pymupdf.open() as dual:
        left, right = (mono, original) if translated_first else (original, mono)
        for i in range(mono.page_count):
            if alternating:
                dual.insert_pdf(left, from_page=i, to_page=i)
                dual.insert_pdf(right, from_page=i, to_page=i)
            else:
                left_rect, right_rect = left[i].rect, right[i].rect
                page = dual.new_page(width=left_rect.width + right_rect.width,
                                     height=max(left_rect.height, right_rect.height))
                page.show_pdf_page(left_rect, left, i)
                page.show_pdf_page(right_rect + (left_rect.width, 0, left_rect.width, 0), right, i)
        dual.save(output / f"{name}.dual.pdf", garbage=3, deflate=True)
