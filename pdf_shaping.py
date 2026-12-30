"""Shape the Devanagari and Thai runs that Fast emits one code point at a time.

Only accept BabelDOC's isolated, horizontal GoNoto text instructions, matched
one-for-one against the PDF text trace. Leave other page content untouched.
"""

from dataclasses import dataclass
from io import BytesIO
from itertools import groupby
from pathlib import Path
import re
import unicodedata

import pymupdf

RANGES = {"hi": (0x0900, 0x097F), "th": (0x0E00, 0x0E7F)}
# Accept exactly one two-byte CID, either hex or a literal with PDF escapes.
_NUMBER = rb"(-?(?:\d{1,7}(?:\.\d{0,8})?|\.\d{1,8}))"
_DRAW = re.compile(
    rb"(?<!\S)q\s+BT\s*/GoNotoKurrent-(Regular|Bold)\.ttf\s+" + _NUMBER +
    rb"\s+Tf\s+" + _NUMBER + rb"\s+" + _NUMBER +
    rb"\s+TD\s+(<[a-fA-F0-9]{4}>|\((?:\\[()\\]|[^\\()\r\n]){2}\))\s*Tj\s+ET\s+Q(?!\S)"
)


class Unverified(Exception):
    """The writer, font or geometry is different. Preserve the unmodified page."""


@dataclass
class Draw:
    start: int
    end: int
    style: str
    char: str
    size: float
    x: float
    y: float
    right: float


def _cid(raw):
    if raw.startswith(b"<"):
        return int(raw[1:-1], 16)
    return int.from_bytes(re.sub(rb"\\([()\\])", rb"\1", raw[1:-1]), "big")


def _draws(page, data, bounds):
    traces = {}
    for span in page.get_texttrace():
        if "Kurrent" not in span["font"] or span["dir"] != (1, 0) or span["type"] != 0:
            continue
        for char, gid, origin, box in span["chars"]:
            if bounds[0] <= char <= bounds[1]:
                x, y = pymupdf.Point(origin) / page.transformation_matrix
                key = (gid, round(x, 3), round(y, 3))
                if key in traces:
                    raise Unverified
                traces[key] = (chr(char), span["size"], box[2] - box[0])
    for match in _DRAW.finditer(data):
        style, size, x, y, encoded = match.groups()
        size, x, y = map(float, (size, x, y))
        hit = traces.pop((_cid(encoded), round(x, 3), round(y, 3)), None)
        if hit:
            char, pts, width = hit
            if not 1 < size < 200 or abs(pts - size) > .02:
                raise Unverified
            yield Draw(*match.span(), style.decode("ascii"), char, size, x, y, x + width)
    if traces:
        raise Unverified


def _words(page, stream, bounds):
    group = []
    for item in _draws(page, stream, bounds):
        if group:
            last = group[-1]
            if (stream[last.end:item.start].strip() or item.style != last.style
                    or item.size != last.size or abs(last.y - item.y) > .05
                    or abs(last.right - item.x) > max(.35, item.size * .08)):
                yield group
                group = []
        group.append(item)
    if group:
        yield group


class _Face:
    """One subset per style and chapter. One PDF character per shaped cluster."""

    def __init__(self, path, bounds, name):
        import uharfbuzz as hb
        from fontTools.ttLib import TTFont

        subset = hb.SubsetInput()
        subset.unicode_set.add_range(*bounds)
        subset.unicode_set.add(0x20)
        face = hb.subset(hb.Face(path.read_bytes()), subset)
        self.font = hb.Font(face)
        self.ttf = TTFont(BytesIO(face.blob.data), recalcTimestamp=False)
        self.units = face.upem
        self.name = name
        self.clusters = {}

    def cluster(self, text, glyphs):
        from fontTools.ttLib.tables._g_l_y_f import Glyph, GlyphComponent

        # A preposed vowel can paint before its consonant. Emit their outlines
        # together and map the result to the original logical Unicode sequence.
        key = (text, tuple(glyphs))
        if key in self.clusters:
            return self.clusters[key][0]
        glyf = self.ttf["glyf"]
        if not text or len(text) > 32 or len(glyf.glyphOrder) >= 65534:
            raise Unverified
        name = f"cluster{len(self.clusters)}"
        cluster = Glyph()
        cluster.numberOfContours = -1
        cluster.components = []
        cursor = 0
        for gid, dx, dy, advance in glyphs:
            if not gid or abs(cursor + dx) > 30000 or abs(dy) > 30000:
                raise Unverified
            comp = GlyphComponent()
            comp.glyphName = glyf.glyphOrder[gid]
            comp.x, comp.y, comp.flags = cursor + dx, dy, 4
            cluster.components.append(comp)
            cursor += advance
        if not 0 < cursor < 30000:
            raise Unverified
        glyf[name] = cluster
        cluster.recalcBounds(glyf)
        self.ttf["hmtx"][name] = (cursor, cluster.xMin)
        cid = len(glyf.glyphOrder) - 1
        self.clusters[key] = (cid, cursor)
        return cid

    def shape(self, word):
        import uharfbuzz as hb

        text = "".join(item.char for item in word)
        if unicodedata.category(text[0]).startswith("M") or text.endswith("\u094d"):
            raise Unverified
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(self.font, buf)
        starts = sorted({g.cluster for g in buf.glyph_infos}) + [len(text)]
        first = word[0]
        width = sum(p.x_advance for p in buf.glyph_positions) * first.size / self.units
        if starts[0] != 0 or width <= 0:
            raise Unverified
        scale = min(1, (word[-1].right - first.x) / width)
        if scale < .88:
            raise Unverified
        pairs = zip(buf.glyph_infos, buf.glyph_positions, strict=True)
        cids = []
        for i, (start, items) in enumerate(groupby(pairs, lambda pair: pair[0].cluster)):
            cluster = text[start:starts[i + 1]]
            specs = [(g.codepoint, p.x_offset, p.y_offset, p.x_advance) for g, p in items]
            cids.append(f"{self.cluster(cluster, specs):04x}")
        return (f"q BT /{self.name} {first.size:.6f} Tf {scale:.6f} 0 0 1 "
                f"{first.x:.5f} {first.y:.5f} Tm <{''.join(cids)}> Tj ET Q").encode("ascii")

    def build(self):
        buffer = BytesIO()
        self.ttf.setGlyphOrder(self.ttf["glyf"].glyphOrder)
        self.ttf.save(buffer)
        self.data = buffer.getvalue()

    def embed(self, page):
        doc = page.parent
        font_id = page.insert_font(fontname=self.name, fontbuffer=self.data)
        kind, value = doc.xref_get_key(font_id, "ToUnicode")
        if kind != "xref":
            raise Unverified
        cmap_id = int(value.split()[0])
        old = doc.xref_stream(cmap_id)
        if b"endcodespacerange" not in old or b"endcmap" not in old:
            raise Unverified
        parts = [old.partition(b"endcodespacerange")[0], b"endcodespacerange\n"]
        rows = [f'<{cid:04X}> <{text.encode("utf-16-be").hex().upper()}>\n'
                for (text, _), (cid, _) in self.clusters.items()]
        for i in range(0, len(rows), 100):
            chunk = rows[i:i + 100]
            parts.append((f"{len(chunk)} beginbfchar\n" + "".join(chunk) + "endbfchar\n").encode("ascii"))
        parts.extend([b"endcmap", old.partition(b"endcmap")[2]])
        doc.update_stream(cmap_id, b"".join(parts))


def _plan(page, fonts, bounds, folder):
    if page.rotation or len(page.get_contents()) != 1:
        raise Unverified
    stream = page.read_contents()
    used = set()
    replacements = []
    for word in _words(page, stream, bounds):
        style = word[0].style
        if style not in fonts:
            path = folder / f"GoNotoKurrent-{style}.ttf"
            fonts[style] = _Face(path, bounds, "DTShape" + style)
        used.add(style)
        replacements.append((word[0].start, word[-1].end, fonts[style].shape(word)))
    if not replacements or any(f[4].startswith("DTShape") for f in page.get_fonts()):
        raise Unverified
    return replacements, used


def shape_fast_pdf(source, destination, code, stop=None):
    """Publish only verified pages. Return a per-page status for the QA report."""
    from babeldoc.const import CACHE_FOLDER

    bounds, fonts, plans, status = RANGES[code], {}, {}, {}
    folder = Path(CACHE_FOLDER) / "fonts"
    with pymupdf.open(source) as doc:
        for index, page in enumerate(doc):
            if stop and stop.exists():
                return {}
            if not any(bounds[0] <= ord(c) <= bounds[1] for c in page.get_text()):
                continue
            status[index] = 0
            try:
                plans[index] = _plan(page, fonts, bounds, folder)
            except (Unverified, FileNotFoundError):
                continue
        for face in fonts.values():
            face.build()
        for index, (changes, styles) in plans.items():
            if stop and stop.exists():
                return {}
            page = doc[index]
            old = page.get_contents()[0]
            original = page.get_text()
            stream = page.read_contents()
            parts, cursor = [], 0
            for start, end, replacement in changes:
                parts.extend([stream[cursor:start], replacement])
                cursor = end
            parts.append(stream[cursor:])
            try:
                for style in sorted(styles):
                    fonts[style].embed(page)
            except Unverified:
                continue
            # Do not mutate an existing stream that other pages might share.
            new = doc.get_new_xref()
            doc.update_object(new, "<<>>")
            doc.update_stream(new, b"".join(parts))
            page.set_contents(new)
            if page.get_text() != original:
                page.set_contents(old)
                continue
            status[index] = len(changes)
        if any(status.values()):
            doc.save(destination, garbage=4, deflate=True)
    return status
