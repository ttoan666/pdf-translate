"""Print translated Markdown in an offline Chromium context."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from io import BytesIO
from math import ceil
from pathlib import Path
import re
from urllib.parse import urlsplit

import pymupdf
from markdown_it import MarkdownIt
from PIL import Image
from playwright.sync_api import sync_playwright

from pdf_layout_runtime import INLINE_EQUATION, MEASUREMENT
from pdf_quality import MATH_RENDER_FAILURE

ASSETS = Path(__file__).resolve().parent / "assets/katex"
ORIGIN = "https://dich-pdf.invalid"
FIGURE_CAPTION = re.compile(r"^\s*(?:[*_]{1,3})?(?:fig(?:ure)?\.?|hình)\s+\d+\b", re.I)
FIGURE = re.compile(r"\[\[FIGURE_\d+\]\]")
DISPLAY = r"(?<!\\)\$\$(?!\$)[\s\S]+?(?<!\\)\$\$(?!\$)"
MATH = rf"{DISPLAY}|(?<!\\)\$(?!\$)(?:\\[^\n]|[^\\$\n])+\$(?!\$)"
CODE = (r"(?ms:^[ \t]{0,3}(?P<fence>(?P<fence_char>\x60|~)(?P=fence_char){2,})[^\n]*\n"
        r".*?(?:^[ \t]{0,3}(?P=fence)(?P=fence_char)*[ \t]*$|\Z))")
INLINE_CODE = r"(?<!\x60)(?P<ticks>\x60+)(?!\x60)(?s:.*?)(?<!\x60)(?P=ticks)(?!\x60)"
TOKENS = re.compile(rf"(?P<code>{CODE}|{INLINE_CODE})|(?P<math>{MATH})|(?P<figure>{FIGURE.pattern})"
                    rf"|(?P<plain>{INLINE_EQUATION.pattern})")
MATH_DELIMITERS = re.compile(
    rf"{CODE}|{INLINE_CODE}|{MATH}"
    r"|(?<!\\)\\\[(?P<display>[\s\S]*?)(?<!\\)\\\]"
    r"|(?<!\\)\\\((?P<inline>[\s\S]*?)(?<!\\)\\\)"
)
MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable("table")

STYLE = """
@page { margin:0 }
body { box-sizing:border-box; margin:0; color:#202124; font-family:'Noto Serif',serif;
       overflow-wrap:anywhere; print-color-adjust:exact; }
html:lang(zh) body { font-family:'Noto Serif','Reader CN',serif }
html:lang(ja) body { font-family:'Noto Serif','Reader JP',serif }
html:lang(ko) body { font-family:'Noto Serif','Reader KR',serif }
:is(html:lang(hi),html:lang(th)) body { font-family:'Noto Serif','Reader Complex',sans-serif }
:is(html:lang(hi),html:lang(th)) :is(p,li,td,th,h1,h2,h3,h4,h5,h6,figcaption) {
    line-height:1.55; text-align:start;
}
main { column-fill:balance; column-gap:20pt; }
main.columns { column-count:2; }
main > h1:first-child, table:has(tr > :nth-child(5)), figure.wide { column-span:all; }
h1, h2, h3, h4, h5, h6 { line-height:1.18; margin:.55em 0 .28em; break-after:avoid; }
h1 {font-size:1.30em} h2 {font-size:1.14em} h3,h4 {font-size:1.03em}
.roman-heading { text-align:center; letter-spacing:.01em; margin-top:.72em; }
p { margin:0 0 var(--paragraph-space); text-align:justify; text-indent:1.25em;
    hyphens:none; orphans:2; widows:2 }
main > p:first-child, :is(h1,h2,h3,h4,h5,h6,.display-math,.lead-in,figure,table,ul,ol) + p,
p.lead-in { text-indent:0; }
p.lead-in, p:has(+ .display-math) { break-after:avoid; }
ul,ol { margin:.24em 0; padding-left:1.4em }
table { border-collapse:collapse; width:100%; table-layout:fixed; }
td,th { border:.5pt solid #aaa; padding:.2em }
pre,code { white-space:pre-wrap }
figure { text-align:center; margin:.35em 0; break-inside:avoid; }
figcaption { margin-top:.25em; font-size:.92em; text-align:center; }
img { max-width:100%; object-fit:contain; }
.display-math { margin:var(--math-space) 0; break-inside:avoid; text-indent:0; }
.display-math.wide { column-span:all; }
.display-math.wrap .katex-display > .katex { white-space:normal; }
.display-math.wrap .katex-display > .katex > .katex-html { padding-inline:var(--tag-space); }
.display-math.wrap :is(.katex-tag,.tag) { bottom:0; }
.katex-display { margin:0; }
.katex { font-size:1.06em; }
.math-error { color:#8a2626; }
.plain-equation { display:inline-block; max-width:100%; text-align:left; overflow-wrap:anywhere; }
"""

RENDER_STYLE_ID = sha256(STYLE.encode()).hexdigest()[:12]

TYPESET = r"""
failure => {
    let issues = 0;
    for (const node of document.querySelectorAll('.math-source')) {
        const displayMode = node.classList.contains('display-math');
        const n = displayMode ? 2 : 1;
        try {
            // The Markdown tokenizer already isolated a single expression.
            katex.render(node.textContent.slice(n, -n), node, {
                displayMode, output:'html', trust:false, throwOnError:true, strict:'ignore',
                maxSize: 20, maxExpand: 1000,
            });
        } catch {
            issues++;
            node.textContent = failure;
            node.classList.add('math-error');
        }
    }
    return issues;
}
"""

FIT_MATH = """
() => {
    // Measure the actual KaTeX atoms. The enclosing display is a full-width
    // block even when its contents already run into the adjacent column.
    const main = document.querySelector('main');
    const blocks = [...main.querySelectorAll('.math-source:not(.math-error)')];
    for (const block of blocks) {
        block.classList.remove('wide', 'wrap');
        block.querySelector('.katex').style.removeProperty('font-size');
    }
    let failures = 0;
    const bounds = root => [...root.querySelectorAll(':scope > .katex-html > :is(.katex-base,.base)')]
        .map(el => el.getBoundingClientRect());
    for (const block of blocks) {
        const display = block.querySelector('.katex-display > .katex');
        const root = display || block.querySelector('.katex');
        const tag = root.querySelector(':scope > .katex-html > :is(.katex-tag,.tag)');
        const reserve = () => tag ? tag.getBoundingClientRect().width + 5 : 0;
        const parts = bounds(root);
        const natural = parts.reduce((sum, part) => sum + part.width, 0);
        const biggest = Math.max(0, ...parts.map(part => part.width));
        if (!display) {
            // Inline math wraps between KaTeX atoms. A matrix or fraction
            // is one indivisible atom and must fit the paragraph or cell.
            const parent = block.closest('p,td,th,li,h1,h2,h3,h4,h5,h6,figcaption') || main;
            const css = getComputedStyle(parent);
            const width = parent.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight) - 2;
            if (biggest > width) {
                const scale = width / biggest;
                if (scale < .70) failures++;
                else root.style.fontSize = (1.06 * scale) + 'em';
            }
            continue;
        }
        if (natural + 2 * reserve() > block.clientWidth * 1.12 &&
                main.classList.contains('columns') && block.parentElement === main) {
            block.classList.add('wide');
        }
        const width = block.getBoundingClientRect().width - 3;
        const wrap = natural * .84 + 2 * reserve() > width && parts.length > 1;
        if (wrap) block.classList.add('wrap');
        const needed = wrap ? biggest : natural;
        let scale = Math.min(1, (width - 2 * reserve()) / Math.max(needed, 1));
        // Rounding and font hinting can change advances after resizing.
        for (let attempt = 0; attempt < 3; attempt++) {
            if (scale < .70) { failures++; break; }
            if (scale < 1) display.style.fontSize = (1.06 * scale) + 'em';
            const gap = reserve();
            if (wrap) block.style.setProperty('--tag-space', gap + 'px');
            const box = block.getBoundingClientRect();
            const fits = bounds(root).every(r => r.left >= box.left + gap - .5 &&
                                                  r.right <= box.right - gap + .5);
            if (fits && display.scrollWidth <= display.clientWidth + 1) break;
            if (attempt === 2) failures++;
            scale *= .975;
        }
    }
    return failures;
}
"""


def image_data(png):
    return "data:image/png;base64," + b64encode(png).decode("ascii")


def normalize_math_delimiters(markdown):
    def replace(match):
        if match["display"] is not None:
            return "$$\n" + match["display"].strip() + "\n$$"
        if match["inline"] is not None:
            return "$" + " ".join(match["inline"].strip().splitlines()) + "$"
        return match[0]

    return MATH_DELIMITERS.sub(replace, markdown)


MATH_CONNECTIVES_VI = {"and": "và", "where": "trong đó", "if": "nếu", "for all": "với mọi"}
MATH_TEXT = re.compile(r"(?<!\\)\\text\s*\{(?P<left>\s*)(?P<phrase>and|where|if|for\s+all)(?P<right>\s*)\}", re.I)


def localize_math_connectives(markdown):
    def replace(match):
        if match.lastgroup != "math":
            return match[0]
        # KaTeX \text draws some Vietnamese accents separately. \verb preserves Unicode glyphs.
        return MATH_TEXT.sub(
            lambda text: r"\verb|" + text["left"].replace("\n", " ").replace("\t", " ")
            + MATH_CONNECTIVES_VI[" ".join(text["phrase"].lower().split())]
            + text["right"].replace("\n", " ").replace("\t", " ") + "|", match[0],
        )

    return TOKENS.sub(replace, markdown)


def markdown_html(markdown, figures, page_width=None):
    markdown = normalize_math_delimiters(markdown)
    fragments = {}
    figure_markers = set()
    prefix = "DICHRENDER" + sha256(markdown.encode()).hexdigest().upper()

    def replace(match):
        token = match[0]
        if match.lastgroup == "code":
            return token
        marker = f"{prefix}{len(fragments)}END"
        if match.lastgroup == "figure":
            path = figures.get(token)
            if not path:
                return token
            png = path.read_bytes()
            with Image.open(BytesIO(png)) as image:
                dpi = image.info.get("dpi")
                width = 72 * image.width / dpi[0] if dpi and dpi[0] > 0 else None
                spans = (width >= .55 * page_width if width is not None and page_width is not None
                         else image.width >= 420 and image.width > 2.15 * image.height)
            wide = ' class="wide"' if spans else ""
            size = f' style="width:{width:.2f}pt"' if width is not None else ""
            figure_markers.add(marker)
            html = f'<figure{wide}><img alt=""{size} src="{image_data(png)}"></figure>'
            block = True
        elif match.lastgroup == "plain":
            # Keep short equations together without interpreting asterisks
            # or subscripts as Markdown. Allow long ones to wrap in cells.
            html = f'<span class="plain-equation">{escape(token)}</span>'
            block = False
        else:
            block = token.startswith("$$")
            tag, css = ("div", " display-math") if block else ("span", "")
            html = f'<{tag} class="math-source{css}">{escape(token)}</{tag}>'
        fragments[f"<p>{marker}</p>" if block else marker] = html
        return f"\n\n{marker}\n\n" if block else marker

    tokens = [token for token in MARKDOWN.parse(TOKENS.sub(replace, markdown)) if token.type != "hr"]
    # Keep values next to their units across narrow columns. Change only
    # prose tokens, leaving code spans, URLs, and the source Markdown intact.
    for token in tokens:
        for child in token.children or ():
            if child.type == "text":
                child.content = MEASUREMENT.sub(
                    lambda match: re.sub(r"[ \t\u202f]+", "\u00a0", match[0]), child.content)
    for idx, token in enumerate(tokens[:-1]):
        inline = tokens[idx + 1]
        if inline.type != "inline":
            continue
        if token.type == "heading_open" and re.match(r"^[IVXLCDM]+\.\s+", inline.content.strip()):
            token.attrJoin("class", "roman-heading")
        if token.type == "paragraph_open" and next(
                (child for child in inline.children if child.type != "text" or child.content.strip()),
                inline).type == "strong_open":
            token.attrJoin("class", "lead-in")
    # Pair only an explicitly labelled paragraph immediately after a figure.
    # Keeping the caption inside the figure makes it share the column span.
    idx = 0
    while idx + 5 < len(tokens):
        figure, caption = tokens[idx:idx + 3], tokens[idx + 3:idx + 6]
        if ([token.type for token in figure] == ["paragraph_open", "inline", "paragraph_close"]
                and figure[1].content in figure_markers
                and [token.type for token in caption] == ["paragraph_open", "inline", "paragraph_close"]
                and figure[0].level == caption[0].level == 0
                and FIGURE_CAPTION.match(caption[1].content)):
            key = f"<p>{figure[1].content}</p>"
            label = MARKDOWN.renderer.renderInline(caption[1].children, MARKDOWN.options, {})
            fragments[key] = fragments[key].removesuffix("</figure>") + f"<figcaption>{label}</figcaption></figure>"
            del tokens[idx + 3:idx + 6]
        idx += 1
    parsed = MARKDOWN.renderer.render(tokens, MARKDOWN.options, {})
    replacements = re.compile(rf"<p>{prefix}\d+END</p>|<[^>]*>|{prefix}\d+END")
    def expand(match):
        fragment = fragments.get(match[0])
        if fragment is None:
            # An inline expression can be the entire paragraph. The outer
            # match consumes the marker, so expand it here and retain the p.
            if match[0].startswith("<p>") and match[0][3:-4] in fragments:
                return "<p>" + fragments[match[0][3:-4]] + "</p>"
            return match[0]
        return replacements.sub(lambda part: fragments.get(part[0], part[0]), fragment)

    return replacements.sub(expand, parsed)


def layout_presets(rect, two_columns):
    margin_x = min(38, rect.width * .065)
    margin_y = min(40, rect.height * .055)
    base_size = 9 if two_columns else max(8.5, min(11, rect.width / 40))
    return (
        (base_size, 1.32, .38, .26, margin_x, margin_y),
        (base_size - .4, 1.26, .30, .20, min(32, margin_x), min(34, margin_y)),
        (max(7.5, base_size * .85), 1.18, .22, .12, min(27, margin_x), min(28, margin_y)),
    )


class PageLayoutError(ValueError):
    """The print engine could not keep one source page on one sheet."""


class ChromiumRenderer:
    def __init__(self, stack, font_dir):
        files = ("katex.min.css", "katex.min.js")
        self.assets = {f"/katex/{file}": ASSETS / file for file in files}
        if any(not path.is_file() for path in self.assets.values()) or not any((ASSETS / "fonts").glob("*.woff2")):
            raise ValueError("Offline KaTeX assets missing. Run cai_dat_macos.sh.")
        self.assets.update({f"/katex/fonts/{path.name}": path for path in (ASSETS / "fonts").iterdir() if path.is_file()})
        fonts = []
        for name, weight, style in (("Regular", 400, "normal"), ("Bold", 700, "normal"),
                                    ("Italic", 400, "italic"), ("BoldItalic", 700, "italic")):
            path = font_dir / f"NotoSerif-{name}.ttf"
            if path.is_file():
                url = f"/fonts/{path.name}"
                self.assets[url] = path
                fonts.append(f"@font-face {{font-family:'Noto Serif';src:url('{url}');font-weight:{weight};font-style:{style}}}")
        # Prefer installed offline assets for consistent results even on a
        # minimal Linux host. Load only the glyph ranges used by the page.
        for region, file, coverage in (
            ("CN", "SourceHanSerifCN", "U+2E80-9FFF,U+F900-FAFF,U+FF00-FFEF"),
            ("JP", "SourceHanSerifJP", "U+2E80-9FFF,U+F900-FAFF,U+FF00-FFEF"),
            ("KR", "SourceHanSerifKR", "U+1100-11FF,U+2E80-9FFF,U+AC00-D7AF,U+F900-FAFF,U+FF00-FFEF"),
            ("Complex", "GoNotoKurrent", "U+0900-097F,U+0E00-0E7F,U+A8E0-A8FF"),
        ):
            for name, weight in (("Regular", 400), ("Bold", 700)):
                path = font_dir / f"{file}-{name}.ttf"
                if path.is_file():
                    url = f"/fonts/{path.name}"
                    self.assets[url] = path
                    fonts.append(f"@font-face {{font-family:'Reader {region}';src:url('{url}');"
                                 f"font-weight:{weight};unicode-range:{coverage}}}")
        self.style = STYLE + "".join(fonts)
        playwright = stack.enter_context(sync_playwright())
        browser = playwright.chromium.launch(headless=True)
        stack.callback(browser.close)
        context = browser.new_context(offline=True, service_workers="block")
        stack.callback(context.close)
        context.route("**/*", self.serve)
        self.page = context.new_page()
        self.page.emulate_media(media="print")
        self.language = "en"
        self.html = ""

    def serve(self, route):
        url = urlsplit(route.request.url)
        if f"{url.scheme}://{url.netloc}" != ORIGIN or url.query:
            route.abort()
        elif url.path == "/":
            route.fulfill(body=self.html, content_type="text/html; charset=utf-8")
        elif file := self.assets.get(url.path):
            route.fulfill(path=file)
        else:
            route.abort()

    def render(self, markdown, figures, rect, *, two_columns=False):
        body = markdown_html(markdown, figures, rect.width)
        css_class = ' class="columns"' if two_columns else ""
        self.html = f"""<!doctype html><html lang="{escape(self.language)}"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy"
 content="default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src data:">
<link rel="stylesheet" href="/katex/katex.min.css"><style>{self.style}</style>
<script defer src="/katex/katex.min.js"></script>
</head><body><main{css_class}>{body}</main></body></html>"""
        self.page.goto(ORIGIN, wait_until="load")
        math_errors = self.page.evaluate(TYPESET, MATH_RENDER_FAILURE)
        tokens = list(TOKENS.finditer(normalize_math_delimiters(markdown)))
        for kind, selector in (("math", ".math-source"), ("plain", ".plain-equation")):
            expected = sum(m.lastgroup == kind for m in tokens)
            math_errors += abs(expected - self.page.locator(selector).count())
        self.page.evaluate("document.fonts.ready.then(() => true)")
        for size, leading, space, math_space, mx, my in layout_presets(rect, two_columns):
            chosen_my = my
            available_height = rect.height - my * 2
            self.page.evaluate("""([width, mx, my, size, leading, space, mathSpace, maxImage]) => {
                Object.assign(document.body.style, {width: width + 'pt', padding: my + 'pt ' + mx + 'pt',
                    fontSize: size + 'pt', lineHeight: leading});
                document.body.style.setProperty('--paragraph-space', space + 'em');
                document.body.style.setProperty('--math-space', mathSpace + 'em');
                document.querySelectorAll('img').forEach(img => img.style.maxHeight = maxImage + 'pt');
            }""", [rect.width, mx, my, size, leading, space, math_space, rect.height * .62])
            self.page.evaluate("document.fonts.ready.then(() => true)")
            fit_errors = self.page.evaluate(FIT_MATH)
            height = self.page.locator("main").evaluate("(main) => main.getBoundingClientRect().height * .75")
            if not fit_errors and height <= available_height - 1:
                break

        page_height = rect.height if height <= (rect.height - chosen_my * 2) - 1 else ceil(height + chosen_my * 2 + 2)
        for extra in (0, 4, 12):
            candidate = self.page.pdf(width=f"{rect.width / 72:.8f}in", height=f"{(page_height + extra) / 72:.8f}in",
                                      print_background=True, tagged=False)
            with pymupdf.open(stream=candidate, filetype="pdf") as rendered:
                if len(rendered) == 1:
                    return candidate, math_errors + fit_errors
        raise PageLayoutError("Chromium could not place the translated content on one PDF page")
