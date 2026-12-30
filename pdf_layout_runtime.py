"""Geometry hints for the BabelDOC 0.7.1 Python-to-Rust layout callback."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
import re
import unicodedata

import pymupdf

MATH_FACE = re.compile(r"(?:CMMI|CMSY|CMEX|MSAM|MSBM|Cambria[- ]?Math|STIX.*Math|"
                       r"LatinModernMath|LMMath|XITSMath|AsanaMath|TeXGyre\w+Math)", re.I)
DISPLAY_FACE = re.compile(r"(?:CMR\d|CMTI\d|CMBX\d|ComputerModern)", re.I)
EQUATION_NUMBER = re.compile(r"\(\d{1,4}(?:\.\d{1,3})?[a-z]?\)")
PROSE = re.compile(r"\b[^\W\d_]{2,}\b", re.UNICODE)
ACCENT = re.compile(r"[ˆ˙^˜¯¨˘]+")
LIST = re.compile(r"^\s*(?:(\d{1,3})[.)]|([-•]))\s+\S")
MATH_TOKEN = re.compile(r"ZXM[0-9A-Z]{3}Q")
CITATION = re.compile(r"\[\d+(?:\s*[,–-]\s*\d+)*\]")
QUANTITY = r"(?:[+−±-][ \t]*)?\d+(?:[.,]\d+)*(?:[eE][+\-−]?\d+)?"
NUMBER = re.compile(QUANTITY + r"(?:[ \t]*%)?")
UNIT = (r"(?:°[CF]|dB|rpm|rad|[pnuµμmckMGT]?(?:Hz|Pa|Wh|Ah|mol|[mgsLNWVAKJΩFH])|h)"
        r"(?:\^[23]|[²³])?")
# Han, Kana and Thai prose can touch a measurement or a formula. Korean
# particles can also directly follow a unit, e.g. "21 °C입니다".
WORD_EDGE = r"[^\W\u0E00-\u0E7F\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]"
COMPOUND_ACRONYM = re.compile(rf"(?<!{WORD_EDGE})[A-Z][A-Z0-9]+(?:[-–/][A-Z][A-Z0-9]+)+(?!{WORD_EDGE})")
INDEXED_NAME = re.compile(
    rf"(?<!{WORD_EDGE})(?<!\{{)[A-Za-zΑ-Ωα-ω](?:[0-9]{{1,4}}|[₀-₉]{{1,4}}|[⁰¹²³⁴-⁹]{{1,4}})(?!{WORD_EDGE})(?!\}})"
)
MEASUREMENT = re.compile(rf"(?<!{WORD_EDGE})({QUANTITY})\s*({UNIT}(?:\s*[/·]\s*{UNIT}){{0,2}})(?!{WORD_EDGE})")

# A parser can leave short inline equations in ordinary prose instead of
# producing a math token. Match explicit operators and short operands only.
# Keep the grammar bounded and on one line, outside identifiers and URLs.
_LETTER = r"[A-Za-zΑ-Ωα-ω]"
_INDEX = rf"(?:[₀-₉⁰¹²³⁴-⁹0-9]{{1,4}}|_(?:{_LETTER}|\d{{1,4}}))?"
_POWER = r"(?:\^[+−-]?\d{1,3})?"
_VAR = rf"{_LETTER}{{1,2}}{_INDEX}{_POWER}"
_MAGNITUDE = r"(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:[eE][+−-]?\d+)?"
_UNIT_EXPR = rf"[ \t\u00a0\u202f]*(?:{UNIT}(?:[ \t\u00a0\u202f]*[/·][ \t\u00a0\u202f]*{UNIT}){{0,2}}|%)(?!{WORD_EDGE})"
_SCALAR = rf"(?:{_MAGNITUDE}(?:{_UNIT_EXPR}|{_VAR})?|{_VAR})"
_OP = r"[ \t\u00a0\u202f]*[+−*/×·÷±-][ \t\u00a0\u202f]*"
_GROUP = rf"\([ \t\u00a0\u202f]*[+−-]?{_SCALAR}(?:{_OP}{_SCALAR}){{0,5}}[ \t\u00a0\u202f]*\){_POWER}"
_ATOM = rf"(?:(?:sin|cos|tan|exp|log|sqrt|{_LETTER})?{_GROUP}|{_SCALAR})"
_RELATION = r"[ \t\u00a0\u202f]*[=≤≥≈≠][ \t\u00a0\u202f]*[+−±-]?[ \t\u00a0\u202f]*"
# Atomic operands bound backtracking. Do not expose the tail of a decimal,
# exponent, unsupported operator or longer expression as ordinary prose.
_SIDE = rf"(?>{_ATOM})(?:{_OP}(?>{_ATOM})){{0,12}}+"
INLINE_EQUATION = re.compile(
    rf"(?<!{WORD_EDGE})(?<![./?&#%=_^])(?:{_LETTER}{_GROUP}|{_VAR})(?:{_OP}(?>{_ATOM})){{0,8}}+"
    rf"(?:{_RELATION}{_SIDE}){{1,4}}+"
    rf"(?!{WORD_EDGE})(?![(&#^]|[.,]\d|[ \t\u00a0\u202f]*[=≤≥≈≠+−*/×·÷±-])"
)


def normalized_number(value):
    return re.sub(r"\s+", "", value).replace("−", "-").replace(",", ".").lower()


def numeric_values(text):
    return Counter(map(normalized_number, NUMBER.findall(text)))


def measurements(text):
    return Counter((normalized_number(n), re.sub(r"\s+", "", unit).replace("µ", "μ"))
                   for n, unit in MEASUREMENT.findall(text))


def script_spellings(texts):
    """Recover only unambiguous spellings lost to compatibility normalization."""
    names = {}
    for text in texts:
        for word in INDEXED_NAME.findall(text):
            key = unicodedata.normalize("NFKC", word)
            if names.setdefault(key, word) != word:
                names[key] = None  # e.g. x₂, x² and x2 may all mean different things
    return {k: v for k, v in names.items() if v and v != k}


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
    prose = []
    for line in lines:
        spans = [span for span in line["spans"] if span["text"].strip()]
        if not spans:
            continue
        # The PDF extractor sometimes puts the number in the last span of
        # the equation itself. Do not split a prose reference ending in (n).
        label = spans[-1]["text"].strip()
        if EQUATION_NUMBER.fullmatch(label) and (len(spans) == 1 or
                any(MATH_FACE.search(s["font"]) for s in spans[:-1]) and
                all(MATH_FACE.search(s["font"]) or DISPLAY_FACE.search(s["font"]) for s in spans[:-1])):
            numbers.append((pymupdf.Rect(spans.pop()["bbox"]), label))
            if not spans:
                continue
        rect = pymupdf.Rect(spans[0]["bbox"])
        for span in spans[1:]:
            rect |= pymupdf.Rect(span["bbox"])
        words = [s for s in spans if not (MATH_FACE.search(s["font"]) or DISPLAY_FACE.search(s["font"]))]
        if not words or (len(words) == 1 and re.fullmatch(r"s\.t\.|\([A-Z]+(?:-[A-Z]+)*\)", words[0]["text"])) or (
                         any(MATH_FACE.search(s["font"]) for s in spans)
                         and all(s["text"].strip() in ("and", "or", "if", ",", ".") for s in words)):
            math.append(rect)
        else:
            prose.extend(s for s in words if PROSE.search(s["text"]))
    for number, label in numbers:
        # Limit search to the width of the column ending at this number.
        neighbor = [box.x1 for box, _ in numbers if box.x1 < number.x0 - 48]
        # On pages with equation numbers only on the right, text in the
        # opposite column still establishes a boundary.
        neighbor.extend(s["bbox"][2] for s in prose if s["bbox"][2] < number.x0 - 48
                        and number.y0 - 2 < s["origin"][1] < number.y1 + 2)
        left = max(neighbor, default=page.rect.x0)
        # A long equation may end flush right, with its label on the next
        # baseline. Bound expansion at prose so a nearby inline subscript
        # cannot pull the region up into the preceding paragraph.
        above = max((s["origin"][1] for s in prose if left < s["bbox"][2] and s["bbox"][0] < number.x1
                     and s["origin"][1] < number.y0), default=page.rect.y0)
        below = min((s["bbox"][1] for s in prose if left < s["bbox"][2] and s["bbox"][0] < number.x1
                     and s["bbox"][1] >= number.y1), default=page.rect.y1)
        candidates = [box for box in math if left + 3 < box.x0 < number.x0
                      and box.x1 <= number.x1 + 1 and abs(box.y0 - number.y0) < 58
                      and box.y0 >= above - 1 and box.y1 <= below + 1]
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
                        and box.x0 < region.x1 + 7 and box.x1 > region.x0 - 7):
                    region |= box
            if tuple(region) == before:
                break
        # Reject candidates intersecting a non-mathematical line by its baseline.
        region |= number
        if not any(region.x0 < s["bbox"][2] and s["bbox"][0] < region.x1
                   and region.y0 + 1 < s["origin"][1] < region.y1 - 1 for s in prose):
            yield label, region


def detached_label(line, lines, labels, box, baseline, gap):
    """Pair an isolated display with a separate label only across clear space."""
    options = []
    for other, number, label in labels:
        dy = other["spans"][0]["origin"][1] - baseline
        # An ordinary argument in f (2) stays close to the function.
        beside = abs(dy) < gap / 4 and number.x0 >= box.x1 + gap
        below = (gap / 2 < dy <= gap and box.width >= 5 * gap
                 and abs(number.x1 - box.x1) <= 2 * gap)
        if not (beside or below):
            continue
        band = box | number
        # Avoid swallowing the next column, a list item or a second expression.
        if any(row is not line and row is not other and
               band.x0 < row["bbox"][2] and row["bbox"][0] < band.x1 + gap and
               any(band.y0 + 1 < span["origin"][1] < band.y1 - 1 and span["text"].strip()
                   for span in row["spans"]) for row in lines):
            continue
        options.append((label, band))
    return options[0] if len(options) == 1 else ("", box)


def equation_strokes(drawings):
    """Thin line segments and filled rules, including zero-area PDF paths."""
    for path in drawings:
        for item in path["items"]:
            if item[0] == "l":
                box = pymupdf.Rect(item[1], item[2]).normalize()
            elif item[0] == "re":
                box = item[1]
            else:
                continue
            if min(box.width, box.height) <= 1.6 and max(box.width, box.height) >= 3:
                yield box


def stacked_display(number, labels, rows, strokes):
    """Recognize ordinary-font fractions, bracketed matrices and aligned systems."""
    mid = (number.y0 + number.y1) / 2
    height = number.height
    left = max((b.x1 for _, b, _ in labels if b.x1 < number.x0 and
                b.y0 - height < mid < b.y1 + height), default=0)
    pieces, blocked = [], []
    for rect, text in rows:
        if (rect.x1 <= left or rect.x0 >= number.x1 + height or rect == number or
                abs((rect.y0 + rect.y1) / 2 - mid) > 1.4 * height):
            continue
        if (left <= rect.x0 and rect.x1 < number.x0 - 1 and len(text) < 140
                and not re.search(r"[^\W\d_]{3,}|[:;{}<>]|==", text)
                and not EQUATION_NUMBER.fullmatch(text)):
            pieces.append((rect, text))
        else:
            blocked.append(rect)
    operators = [b for b, t in pieces if re.search(r"[=≤≥≈≠]", t)]
    if not operators or len(pieces) < 2:
        return
    # Both sides of the label's centre need actual operands, not an
    # inline expression with an adjacent page or list number.
    centres = [(b.y0 + b.y1) / 2 for b, t in pieces if any(c.isalnum() for c in t)]
    if not centres or min(centres) > mid - height * .27 or max(centres) < mid + height * .27:
        return
    region = pymupdf.Rect(number)
    for box, _ in pieces:
        region |= box
    nearby = region + (-height, -height * .4, 0, height * .4)
    rules = [r for r in strokes if nearby.contains(r.tl) and nearby.contains(r.br) and
             (r.height >= height or r.width >= height * .65 and abs(r.y0 - mid) < height * .4)]
    aligned = any(abs(a.x0 - b.x0) < height and abs(a.y0 - b.y0) > height * .6
                  for a in operators for b in operators)
    if not (rules or aligned):
        return
    for r in rules:
        region |= r + (-1, -1, 1, 1)
    if not any(region.intersects(b) for b in blocked):
        return region


def protected_equations(page):
    """Include isolated formula rows in ordinary text fonts, such as lecture notes."""
    numbered = list(numbered_equations(page))
    yield from numbered
    lines = list(line_rows(page))
    labels, rows = [], []
    for line in lines:
        text = "".join(s["text"] for s in line["spans"]).strip()
        rect = pymupdf.Rect(line["bbox"])
        rows.append((rect, text))
        if EQUATION_NUMBER.fullmatch(text):
            if not any(rect.intersects(other) for _, other in numbered):
                labels.append((line, rect, text))
    if labels:
        strokes = list(equation_strokes(page.get_drawings()))
        for _, number, text in labels:
            region = stacked_display(number, labels, rows, strokes)
            if (region and page.rect.contains(region) and
                    not any(region.intersects(other) for _, other in numbered)):
                numbered.append((text, region))
                yield text, region
        labels = [row for row in labels if not any(row[1].intersects(box) for _, box in numbered)]
    for line in lines:
        spans = line["spans"]
        text = "".join(span["text"] for span in spans).strip()
        if not 3 <= len(text) <= 150 or not re.search(r"[=≤≥≈≠∑∫]", text):
            continue
        if any(MATH_FACE.search(span["font"]) for span in spans):
            # Partial math rows in a TeX document can be parts of a matrix.
            continue
        words = re.findall(r"[^\W\d_]{3,}", text)
        if (any(word not in {"sin", "cos", "tan", "log", "exp", "lim", "max", "min", "sqrt"} for word in words)
                or not re.search(r"[^\W\d_]", text)
                or re.search(r"[:;{}<>]|==|://", text)):
            continue
        box = pymupdf.Rect(line["bbox"])
        if any(box.intersects(other) for _, other in numbered):
            continue
        # An inline expression can be extracted as its own "line". If a
        # neighbouring run shares that baseline, let the inline path handle it.
        baseline = spans[0]["origin"][1]
        gap = max(4, spans[0]["size"] * 1.5)
        if any(other is not line and other["bbox"][0] < box.x1 + gap
               and other["bbox"][2] > box.x0 - gap
               and any(abs(s["origin"][1] - baseline) < gap / 3 and s["text"].strip()
                       for s in other["spans"]) for other in lines):
            continue
        # In an ordinary font, f(2) and even f (2) may just be evaluations.
        # Require visual separation before interpreting a suffix as a label.
        label = re.search(r"(?<=\s\s)" + EQUATION_NUMBER.pattern + r"$", text)
        if label:
            yield label[0], box
        else:
            yield detached_label(line, lines, labels, box, baseline, gap)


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


def intact_prose_boxes(page, boxes):
    """Discard a duplicate detection only when its edge actually cuts a word."""
    prose = [(i, pymupdf.Rect([v for _, v in coords]))
             for i, (coords, _, label) in enumerate(boxes) if label == "plain text"]
    discarded = set()
    words = None
    for index, small in prose:
        for _, large in prose:
            if (large.width < small.width + 4 or small.is_empty
                    or abs(small.y0 - large.y0) > 2 or abs(small.y1 - large.y1) > 2
                    or (small & large).get_area() < .9 * small.get_area()):
                continue
            if words is None:
                words = page.get_text("words")
            # Distinct columns, list markers and captions can also have
            # nested detections. Keep them unless a prose word spans the cut.
            if any(small.y0 < (top + bottom) / 2 < small.y1 and word.isalpha()
                   and large.x0 - 1 <= left and right <= large.x1 + 1
                   and any(left + 1 < edge < right - 1 for edge in (small.x0, small.x1))
                   for left, top, right, bottom, word, *_ in words):
                discarded.add(index)
                break
    return [box for i, box in enumerate(boxes) if i not in discarded]


def complete_prose_edges(page, boxes, lines):
    """Recover a clipped first word or last punctuation in an isolated text line.

    A narrow detector box can send the opening article or final period to a
    separate fallback paragraph. Only extend to the ends of the same PDF span,
    and never take text from another region or across a column boundary.
    """
    regions = [pymupdf.Rect([v for _, v in coords]) for coords, _, _ in boxes]
    for pos, (coords, confidence, label) in enumerate(boxes):
        if label != "plain text":
            continue
        box = regions[pos]
        candidates = [line for line in lines if len(line["spans"]) == 1
                      and box.y0 < (line["bbox"][1] + line["bbox"][3]) / 2 < box.y1
                      and min(box.x1, line["bbox"][2]) > max(box.x0, line["bbox"][0])]
        if len(candidates) != 1:
            continue
        line = candidates[0]
        span = line["spans"][0]
        rect = pymupdf.Rect(line["bbox"])
        size = span["size"]
        if (span["flags"] & pymupdf.TEXT_FONT_MONOSPACED or MATH_FACE.search(span["font"])
                or len(span["text"]) < 36 or box.height > 2.5 * size
                or min(box.x1, rect.x1) - max(box.x0, rect.x0) < .84 * rect.width
                or max(box.x0 - rect.x0, rect.x1 - box.x1) > 5.5 * size
                or (box.x0 <= rect.x0 and box.x1 >= rect.x1)):
            continue
        new = pymupdf.Rect(min(box.x0, rect.x0 - .5), box.y0, max(box.x1, rect.x1 + .5), box.y1) & page.rect
        if any(other.intersects(new) for idx, other in enumerate(regions) if idx != pos):
            continue
        boxes[pos] = (native_box(new, label)[0], confidence, label)
        regions[pos] = new
    return boxes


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


def font_locale(code):
    """BabelDOC chooses its regional Han font from a territory, not the ISO language."""
    return {"zh": "zh-CN", "ko": "ko-KR"}.get(code.lower(), code)


def install_layout_runtime(spellings=None):
    from babeldoc.rust_layout_service import LayoutService
    from pdf_diagnostics import trace

    if getattr(LayoutService, "_dich_geometry", False):
        return

    # Resolve only the font lookup in the isolated worker. The translator,
    # validation, filenames and cache still see the requested language code.
    from babeldoc.assets import embedding_assets_metadata as fonts
    get_family = fonts.get_font_family
    fonts.get_font_family = lambda code: get_family(font_locale(code))

    original_begin = LayoutService.begin
    original_next = LayoutService.next_page

    def begin(self, inputs):
        self._dich_page_numbers = [item[0] for item in inputs]
        if spellings is not None:
            spellings.clear()
            spellings.update(script_spellings(self.pdf[i].get_text() for i in self._dich_page_numbers))
        return original_begin(self, inputs)

    def next_page(self):
        result = original_next(self)
        if result is None or result[0] is None:
            return result
        index, size, boxes = result
        page = self.pdf[self._dich_page_numbers[index]]
        if page.rotation:
            return result
        boxes = intact_prose_boxes(page, boxes)
        lines = list(line_rows(page))
        trace("detected_regions", page=page.number + 1, boxes=boxes)
        boxes = complete_prose_edges(page, boxes, lines)
        items = list(list_item_boxes(lines))
        equations = list(protected_equations(page))
        token_blocks = [
            pymupdf.Rect(block[:4])
            for block in page.get_text("blocks", flags=pymupdf.TEXTFLAGS_TEXT)
            if len(block) > 4 and MATH_TOKEN.search(block[4])
        ]
        if not (token_blocks or items or equations):
            return index, size, boxes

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
