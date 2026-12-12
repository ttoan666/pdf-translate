"""Geometry hints for the BabelDOC 0.7.1 Python-to-Rust layout callback."""

from collections.abc import Iterable
from dataclasses import dataclass
import re
import unicodedata

import pymupdf

MATH_FACE = re.compile(r"(?:CMMI|CMSY|CMEX|(?:MSAM|MSBM)|CambriaMath|STIX.*Math)", re.I)
DISPLAY_FACE = re.compile(r"(?:CMR\d|CMTI\d|CMBX\d|ComputerModern)", re.I)
EQUATION_NUMBER = re.compile(r"\(\d{1,4}[a-z]?\)")
PROSE = re.compile(r"\b[^\W\d_]{2,}\b", re.UNICODE)
ACCENT = re.compile(r"[ˆ˙^˜¯¨˘]+")
LIST = re.compile(r"^\s*(?:(\d{1,3})[.)]|([-•]))\s+\S")
MATH_TOKEN = re.compile(r"ZXM[0-9A-Z]{3}Q")
CITATION = re.compile(r"\[\d+(?:\s*[,–-]\s*\d+)*\]")
COMPOUND_ACRONYM = re.compile(r"\b[A-Z][A-Z0-9]+(?:[-–/][A-Z][A-Z0-9]+)+\b")


def figure_boxes(page):
    """Collect raster figures and clustered vector art in displayed coordinates."""
    boxes = [pymupdf.Rect(info["bbox"]) for info in page.get_image_info()]
    unrotated = page.rect * page.derotation_matrix
    drawings = [path for path in page.get_drawings() if path["rect"].get_area() < .9 * unrotated.get_area()]
    vectors = page.cluster_drawings(clip=unrotated, drawings=drawings, x_tolerance=8, y_tolerance=8)
    boxes.extend(box for box in vectors if box.width >= 18 and box.height >= 18)
    candidates = sorted(((box * page.rotation_matrix) & page.rect for box in boxes),
                        key=lambda box: (-box.get_area(), tuple(box)))
    figures = []
    for box in candidates:
        # Full-page scans are OCR input, not standalone figures.
        if box.width >= 8 and box.height >= 8 and box.get_area() < .9 * page.rect.get_area() and not any(
                (box & outer).get_area() >= .9 * box.get_area() for outer in figures):
            figures.append(box)
    return sorted(figures, key=lambda box: (box.y0, box.x0))


@dataclass(frozen=True)
class InlineFormula:
    box: pymupdf.Rect
    baseline: float
    size: float
    token: str


def line_rows(page):
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        for line in block.get("lines", ()):
            if line["dir"] == (1, 0):
                yield line


def inline_formula_parts(lines):
    for line in lines:
        indexed = [(index, span) for index, span in enumerate(line["spans"]) if span["text"].strip()]
        spans = [span for _, span in indexed]
        for index, accent in enumerate(spans[:-1]):
            base = spans[index + 1]
            if not (ACCENT.fullmatch(accent["text"]) and MATH_FACE.search(base["font"])
                    and accent["origin"][1] < base["origin"][1] - 1):
                continue
            mark = pymupdf.Rect(accent["bbox"])
            box = pymupdf.Rect(base["bbox"])
            if mark.x1 < box.x0 or mark.x0 > box.x1 + 1:
                continue
            box |= mark
            end = index + 2
            for script in spans[index + 2:]:
                bounds = pymupdf.Rect(script["bbox"])
                if bounds.x0 > box.x1 + 2 or not MATH_FACE.search(script["font"]):
                    break
                box |= bounds
                end += 1
            # Exclude display formulas and boxes that would erase prose.
            other = spans[:index] + spans[end:]
            if end == index + 2 or not all(
                any(not (MATH_FACE.search(s["font"]) or DISPLAY_FACE.search(s["font"]))
                    and PROSE.search(s["text"]) for s in side)
                for side in (spans[:index], spans[end:])
            ):
                continue
            # Rewriting a line as prose is only safe if the rest of it does
            # not contain a second math run, superscript or accent.
            if any(MATH_FACE.search(s["font"]) or ACCENT.fullmatch(s["text"]) for s in other):
                continue
            if any((box & pymupdf.Rect(s["bbox"])).get_area() > 0.4
                   for s in other if not MATH_FACE.search(s["font"])):
                continue
            yield line, indexed[index][0], indexed[end - 1][0] + 1, box, base["origin"][1], base["size"]


def numbered_equations(page):
    """Find standalone mathematical rows attached to a right-aligned number."""
    lines = list(line_rows(page))
    math = []
    numbers = []
    for line in lines:
        spans = [span for span in line["spans"] if span["text"].strip()]
        rect = pymupdf.Rect(line["bbox"])
        label = "".join(span["text"] for span in spans)
        if EQUATION_NUMBER.fullmatch(label) and rect.width < 42:
            numbers.append((rect, label))
        elif spans and all(MATH_FACE.search(s["font"]) or DISPLAY_FACE.search(s["font"])
                           for s in spans):
            math.append(rect)
    for number, label in numbers:
        # Limit search to the width of the column ending at this number.
        neighbor = [box.x1 for box, _ in numbers if box.x1 < number.x0 - 48]
        left = max(neighbor, default=page.rect.x0)
        candidates = [box for box in math if left + 3 < box.x0 < number.x0
                      and box.x1 <= number.x0 + 3 and abs(box.y0 - number.y0) < 58]
        chosen = [box for box in candidates if box.y1 > number.y0 - 2 and box.y0 < number.y1 + 2]
        if not chosen:
            continue
        region = pymupdf.Rect(chosen[0])
        for box in chosen[1:]:
            region |= box
        for _ in range(len(candidates)):
            before = tuple(region)
            for box in candidates:
                if (box.y0 < region.y1 + 3.5 and box.y1 > region.y0 - 3.5
                        and box.x0 < region.x1 + 3 and box.x1 > region.x0 - 3):
                    region |= box
            if tuple(region) == before:
                break
        # Reject candidates intersecting a non-mathematical line by its baseline.
        for line in lines:
            if any(PROSE.search(s["text"]) and not (MATH_FACE.search(s["font"]) or DISPLAY_FACE.search(s["font"]))
                   and region.x0 < s["bbox"][2] and s["bbox"][0] < region.x1
                   and region.y0 + 1 < s["origin"][1] < region.y1 - 1 for s in line["spans"]):
                break
        else:
            yield label, region | number


def formula_token(index):
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    return "ZXM" + "".join(alphabet[(index // base) % 36] for base in (36**2, 36, 1)) + "Q"


def list_item_boxes(lines) -> Iterable[pymupdf.Rect]:
    """Split a native text region only where adjacent aligned items are visible."""
    candidates = []
    for line in lines:
        text = unicodedata.normalize("NFC", "".join(span["text"] for span in line["spans"]))
        match = LIST.match(text)
        if match:
            candidates.append((pymupdf.Rect(line["bbox"]), match.groups()))
    for index, (box, marker) in enumerate(candidates):
        connected = False
        for other in candidates[max(index - 1, 0):index] + candidates[index + 1:index + 2]:
            neighbor, symbol = other
            if not (abs(box.x0 - neighbor.x0) < 6 and 4 < abs(box.y0 - neighbor.y0) < 45):
                continue
            if ((marker[0] and symbol[0] and abs(int(marker[0]) - int(symbol[0])) == 1)
                    or (marker[1] and symbol[1] == marker[1])):
                connected = True
        if connected:
            # A sub-point inset keeps the neighboring line's tall glyph bounds
            # from also matching the higher-priority layout.
            yield box + (-0.5, 1.0, 0.5, -1.0)


def native_box(rect, label):
    return tuple((64, float(value)) for value in rect), 1.0, label


def restore_citation_links(original, translated, page_map=None, *, dual=False,
                           alternating=False, translated_first=False):
    """Re-anchor source citations after the PDF text moves."""
    page_map = page_map if page_map is not None else {i: i for i in range(original.page_count)}

    def placement(index, translated_side):
        output_index = page_map[index]
        if not dual:
            return output_index, None
        first = translated_side == translated_first
        if alternating:
            return 2 * output_index + (0 if first else 1), None
        dest = translated[output_index]
        source_width = original[index].rect.width
        split = dest.rect.width - source_width if translated_first else source_width
        return output_index, (0, split) if first else (split, dest.rect.width)

    changed = False
    for source_index in page_map:
        src = original[source_index]
        links = src.get_links()
        if not links:
            continue
        for translated_side in (True, False) if dual else (True,):
            output_index, columns = placement(source_index, translated_side)
            dest = translated[output_index]
            existing = dest.get_links()
            for link in links:
                changed |= restore_citation(src, dest, existing, link, columns, page_map,
                                            placement, translated_side)
    return changed


def restore_citation(src, dest, existing, link, columns, page_map, placement, translated_side):
    kind = link["kind"]
    if kind not in (pymupdf.LINK_URI, pymupdf.LINK_GOTO):
        return False
    rect = link["from"]
    label = src.get_textbox(rect + (-0.6, -0.6, 0.6, 0.6)).strip()
    if not CITATION.fullmatch(label):
        return False
    source_hits, hits = src.search_for(label), dest.search_for(label)
    if columns:
        hits = [hit for hit in hits if columns[0] <= (hit.x0 + hit.x1) / 2 < columns[1]]
    if not hits or len(source_hits) != len(hits):
        return False
    index = next((i for i, hit in enumerate(source_hits) if hit.intersects(rect)), None)
    if index is None:
        return False
    target = hits[index]
    link_dest = {key: link[key] for key in ("kind", "uri", "page", "to", "zoom") if key in link}
    if kind == pymupdf.LINK_GOTO:
        if link_dest.get("page") not in page_map:
            return False
        link_dest["page"], destination_columns = placement(link_dest["page"], translated_side)
        if destination_columns and "to" in link_dest:
            link_dest["to"] += (destination_columns[0], 0)
    matching = [item for item in existing if all(item.get(k) == v for k, v in link_dest.items())]
    if any(item["from"].intersects(target) for item in matching):
        return False
    if columns:
        rect += (columns[0], 0, columns[0], 0)
    for item in matching:
        if item["from"].intersects(rect):
            dest.delete_link(item)
            existing.remove(item)
    dest.insert_link({**link_dest, "from": target})
    return True


def install_layout_runtime():
    from babeldoc.rust_layout_service import LayoutService
    from pdf_diagnostics import trace

    if getattr(LayoutService, "_dich_geometry", False):
        return

    original_begin = LayoutService.begin
    original_next = LayoutService.next_page

    def begin(self, inputs):
        self._dich_page_numbers = [item[0] for item in inputs]
        return original_begin(self, inputs)

    def next_page(self):
        result = original_next(self)
        if result is None or result[0] is None:
            return result
        index, size, boxes = result
        page = self.pdf[self._dich_page_numbers[index]]
        if page.rotation:
            return result
        lines = list(line_rows(page))
        items = list(list_item_boxes(lines))
        equations = list(numbered_equations(page))
        token_blocks = [
            pymupdf.Rect(block[:4])
            for block in page.get_text("blocks", flags=pymupdf.TEXTFLAGS_TEXT)
            if len(block) > 4 and MATH_TOKEN.search(block[4])
        ]
        if not (token_blocks or items or equations):
            return result

        # Give each source item its own paragraph ID before Rust discards
        # embedded newlines in translated strings.
        updated = [native_box(box, "isolate_formula") for _, box in equations]
        updated.extend(native_box(box, "content") for box in items)
        updated.extend(native_box(box, "content") for box in token_blocks)
        updated.extend(boxes)
        trace("layout_hints", page=page.number + 1,
              equations=[{"label": label, "bbox": list(box)} for label, box in equations],
              items=[list(box) for box in items], formula_lines=[list(box) for box in token_blocks])
        return index, size or (page.mediabox_size.x, page.mediabox_size.y), updated

    LayoutService.begin = begin
    LayoutService.next_page = next_page
    LayoutService._dich_geometry = True
