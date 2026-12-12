"""Language and completeness checks independent of the provider and renderer."""

from collections import Counter
from itertools import groupby
import re
import unicodedata

from engine_runtime import is_code_listing

CONNECTIVES = frozenset("a an and are as at be been by can for from has have if in into is it its of on or our that the their these this to use used was we were when where which will with would you your".split())
MARKERS = re.compile(r"\{v\d+\}|ZXM[0-9A-Z]{3}Q|ZXQ(?:EL|TERM)\d+X*QXZ", re.I)
TAG = re.compile(r"</?style\b[^>]*>", re.I)
CODE = re.compile(r"(?s)```.*?```|(?<!`)`+[^`\n]*`+")
URL = re.compile(
    r"""(?i)\b(?:(?:[a-z][a-z0-9+.-]{1,20}://|www\.|mailto:)[^\s<>"']+"""
    r"""|(?:[a-z0-9-]+\.)+[a-z]{2,63}(?:/[^\s<>"']*)?)"""
)
WORDS = re.compile(r"[^\W\d_]+", re.UNICODE)
FORMULAS = re.compile(r"(?s)(?<!\\)\$\$.+?(?<!\\)\$\$|(?<!\\)\$[^$\n]+(?<!\\)\$|\\\(.+?\\\)|\\\[.+?\\\]")
SHORT_CLAUSE = re.compile(
    r"^(?:where(?: \w+){0,5} (?:is|are|denotes|represents)|"
    r"with(?: \w+){0,4} (?:defined|given|shown|specified) (?:in|by|as)|"
    r"(?:as |is |are )?(?:defined|given|shown|described) (?:in|by|above|below)|"
    r"(?:such|so) that \w+)\b"
)
ENGLISH_LABEL = re.compile(
    r"(?:chapter|part|section)(?: [ivxlcdm]+| \d+)?|"
    r"table of contents|introduction|preface|foreword|summary|appendix|references|bibliography|"
    r"conclusions?|acknowledg(?:e)?ments|glossary|index", re.I,
)
ENGLISH_WORDS = frozenset(
    "above additional based both called case closed computes condition considered control defined described "
    "determined each estimate evaluated following function given holds input model obtained only output "
    "previous problem provides result same shown system therefore training used value using".split()
)
VI_TONES = "\u0300\u0301\u0303\u0309\u0323"
VI_VOWEL_MARKS = {"a": "\u0302\u0306", "e": "\u0302", "o": "\u0302\u031b", "u": "\u031b"}


def has_vietnamese_diacritics(text):
    for char in unicodedata.normalize("NFC", text).casefold():
        if char == "đ":
            return True
        base, *marks = unicodedata.normalize("NFD", char)
        if base in "aeiouy" and marks and all(mark in VI_TONES + VI_VOWEL_MARKS.get(base, "") for mark in marks):
            return True
    return False


def prose_words(text):
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    text = re.sub(r"(?<=\w)-[ \t]*\n[ \t]*(?=\w)", "", text)
    text = URL.sub(" ", CODE.sub(" ", text))
    text = TAG.sub(" ", MARKERS.sub(" ", FORMULAS.sub(" ", text)))
    return [word.casefold() for word in WORDS.findall(text)
            if (word.isascii() or any("LATIN" in unicodedata.name(char, "") for char in word))
            and not (len(word) > 1 and word.isupper() and word.casefold() not in CONNECTIVES)]


def normalize(text):
    text = unicodedata.normalize("NFKC", text)
    text = CODE.sub(" ", text)
    text = URL.sub(" ", text)
    text = TAG.sub(" ", MARKERS.sub(" ", text)).casefold()
    text = text.replace("\u00ad", "")
    text = re.sub(r"(?<=\w)-[ \t]*\n[ \t]*(?=\w)", "", text)
    return " ".join(WORDS.findall(text))


def english_prose(text):
    if is_code_listing(text):
        return False
    words = prose_words(text)
    signals = set(words) & CONNECTIVES
    return bool(SHORT_CLAUSE.match(" ".join(words))) or (
        len(words) >= 5 and (len(signals) >= 2 or (len(words) >= 9 and bool(signals)))
    ) or (len(words) >= 3 and len(signals) >= 2 and bool(set(words) & ENGLISH_WORDS))


def mixed_english_prose(source, target):
    source_vocab = set(source)
    source_runs = {" ".join(source[i:i + 5]) for i in range(len(source) - 4)}
    for ascii_run, tokens in groupby(target, key=str.isascii):
        if not ascii_run:
            continue
        run = list(tokens)
        if any(SHORT_CLAUSE.match(" ".join(run[offset:offset + 8])) for offset in range(len(run))):
            return True
        for offset in range(len(run) - 4):
            words = run[offset:offset + 5]
            word_set = set(words)
            links = word_set & CONNECTIVES
            if not links:
                continue
            if " ".join(words) in source_runs or (
                    len(links) >= 2 and len(word_set & ENGLISH_WORDS) >= 2
                    and sum(word in source_vocab or word in CONNECTIVES or word in ENGLISH_WORDS
                            for word in words) >= 4):
                return True
    return False


def language_issue(source, target, lang_in="en", lang_out="vi", *, short_labels=False):
    before, after = normalize(source), normalize(target)
    if not target.strip():
        return "empty_translation"
    if lang_in != "en" or lang_out == "en":
        return None
    if short_labels and before == after and ENGLISH_LABEL.fullmatch(source.strip(" .:")):
        return "unchanged_prose"
    if not english_prose(source):
        return None
    source_prose, target_prose = prose_words(source), prose_words(target)
    if (before and before == after) or (source_prose and source_prose == target_prose):
        return "unchanged_prose"
    before_words, after_words = before.split(), after.split()
    if len(before_words) >= 35 and len(after_words) * 5 < len(before_words):
        return "likely_truncated"
    if len(after_words) >= 12 and len(after_words) % 2 == 0:
        half = len(after_words) // 2
        if after_words[:half] == after_words[half:] and before_words[:half] != before_words[half:]:
            return "duplicated_translation"
    has_vietnamese = has_vietnamese_diacritics(" ".join(target_prose))
    if len(target_prose) >= 3:
        shared = Counter(source_prose) & Counter(target_prose)
        if (len(set(target_prose) & CONNECTIVES) >= 2 and sum(shared.values()) >= .78 * len(target_prose)
                and sum(shared.values()) >= 3):
            return "mixed_english_prose" if has_vietnamese else "untranslated_prose"
    if SHORT_CLAUSE.match(" ".join(target_prose)) and not has_vietnamese:
        return "untranslated_prose"
    if mixed_english_prose(source_prose, target_prose):
        return "mixed_english_prose" if has_vietnamese else "untranslated_prose"
    return None


def coverage(translated, skipped, unresolved, placeholders=0, reviewed=False):
    total = translated + unresolved
    return {"translated": translated, "skipped": skipped, "untranslated": unresolved,
            "needs_retry": unresolved, "placeholder_errors": placeholders,
            "translated_fraction": translated / total if total else None,
            "needs_review": bool(unresolved or placeholders or reviewed)}


def pdf_source_residue(source, rendered):
    """Find source prose still present in its source column after typesetting."""
    import pymupdf

    text_blocks = [item for item in rendered.get_text("blocks") if item[6] == 0]
    residues = []
    for item in source.get_text("blocks"):
        if item[6] != 0:
            continue
        region = pymupdf.Rect(item[:4])
        original = item[4]
        if not english_prose(original):
            continue
        nearby = []
        for candidate in text_blocks:
            box = pymupdf.Rect(candidate[:4])
            if abs(box.y0 - region.y0) <= max(42, region.height) and (
                min(box.x1, region.x1) - max(box.x0, region.x0) > min(box.width, region.width) * .45
            ):
                nearby.append(candidate)
        output = " " + normalize(" ".join(row[4] for row in nearby)) + " "
        phrases = [original, *re.split(r"(?<=[.!?])\s+", original)]
        if any(english_prose(phrase) and " " + normalize(phrase) + " " in output for phrase in phrases):
            residues.append({"code": "source_prose_rendered", "bbox": list(region)})
    return residues


def epub_output_report(source, translated, archive_paths, mode, lang_in, lang_out):
    from html.entities import name2codepoint
    import zipfile
    from xml.etree.ElementTree import fromstring

    tags = {"p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "caption", "td", "th"}
    protected = {"pre", "code", "script", "math", "svg", "kbd", "samp"}

    def blocks(data):
        entries = []
        def entity(match):
            name = match[1].decode("ascii")
            if name in {"amp", "lt", "gt", "apos", "quot"} or name not in name2codepoint:
                return match[0]
            return f"&#{name2codepoint[name]};".encode("ascii")

        def walk(node, excluded=False, translated=False):
            tag = node.tag.split("}")[-1]
            excluded = excluded or tag in protected
            translated = translated or "dich-vi" in node.get("class", "").split()
            if tag in protected:
                if "".join(node.itertext()).strip():
                    entries.append(("", True, translated))
                return
            if tag in tags and not any(child.tag.split("}")[-1] in tags for child in node.iter() if child is not node):
                text = "".join(node.itertext()).strip()
                if text:
                    entries.append((text, excluded or is_code_listing(text), translated))
                return
            for child in node:
                walk(child, excluded, translated)
        walk(fromstring(re.sub(rb"&([A-Za-z][A-Za-z0-9]+);", entity, data)))
        return entries

    chapters = []
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(translated) as b:
        for path in dict.fromkeys(archive_paths):
            if "#" in path:
                # A virtual chapter can be a fragment of an XHTML item.
                continue
            try:
                originals = blocks(a.read(path))
                outputs = blocks(b.read(path))
            except (KeyError, ValueError, SyntaxError):
                chapters.append({"path": path, "problems": ["missing_or_invalid_xhtml"], **coverage(0, 0, 1)})
                continue
            tokens = [normalize(text) for text, excluded, _ in originals
                      if not excluded and (english_prose(text) if lang_in == "en" and lang_out != "en"
                                           else len(normalize(text).split()) >= 5)]
            count = Counter(tokens)
            out_count = Counter(normalize(text) for text, excluded, _ in outputs if not excluded)
            copied = sum(min(number, out_count[key]) for key, number in count.items())
            output_count = sum(not excluded and len(normalize(text).split()) >= 3
                               and (mode != "dual" or translated_flag)
                               for text, excluded, translated_flag in outputs)
            missing = max(0, len(tokens) - output_count,
                          copied if mode != "dual" and lang_in != lang_out else 0)
            problems = []
            if mode == "dual":
                normalized = [normalize(text) if not excluded else "" for text, excluded, _ in outputs]
                paired = Counter(normalized[index] for index in range(len(outputs) - 1)
                                 if normalized[index] in count and not outputs[index][2]
                                 and outputs[index + 1][2] and normalized[index + 1]
                                 and normalized[index + 1] != normalized[index])
                recognized = Counter(normalized[index] for index in range(len(outputs))
                                     if not outputs[index][2] and normalized[index] in count)
                missing = max(missing, sum(max(0, min(count[key], matches) - paired[key])
                                           for key, matches in recognized.items()))
                pos = {key: index for index, key in enumerate(tokens) if count[key] == 1}
                seen = [pos[key] for index, key in enumerate(normalized) if key in pos and not outputs[index][2]]
                if any(a > b for a, b in zip(seen, seen[1:])):
                    problems.append("possible_paragraph_reordering")
            leaked = sum(len(MARKERS.findall(text)) for text, excluded, _ in outputs if not excluded)
            records = coverage(max(0, len(tokens) - missing), sum(excluded for _, excluded, _ in originals),
                               missing, leaked, reviewed=bool(problems))
            chapters.append({"path": path, "problems": problems, **records})
    summary = coverage(sum(x["translated"] for x in chapters), sum(x["skipped"] for x in chapters),
                       sum(x["untranslated"] for x in chapters),
                       sum(x["placeholder_errors"] for x in chapters),
                       reviewed=any("#" in path for path in archive_paths) or any(x["needs_review"] for x in chapters))
    return {**summary, "chapters": chapters, "layout_errors": 0,
            "pages_to_review": [item["path"] for item in chapters if item["needs_review"]],
            "layout_scope": "xhtml_structure_only"}
