"""Explicit, private PDF diagnostics and text-free paragraph quality events."""

import fcntl
import json
import os
import re

SECRET = re.compile(r"(?i)(?:bearer\s+|(?:api[_ -]?key|authorization)\s*[:=]\s*)[^\s,;]+")


def redact(value):
    key = os.getenv("PDF2ZH_OPENAI_COMPATIBLE_API_KEY")
    if key and len(key) > 6:
        value = value.replace(key, "[redacted]")
    return SECRET.sub("[redacted]", value)


def append_record(path, record):
    if not path:
        return
    line = json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n"
    fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "ab", buffering=0) as output:
        fcntl.flock(output, fcntl.LOCK_EX)
        output.write(line)


def trace(stage, **fields):
    destination = os.getenv("DICH_PDF_TRACE_FILE")
    if destination:
        append_record(destination, {"stage": stage, **{
            key: redact(value) if isinstance(value, str) else value
            for key, value in fields.items()
        }})


def segment_issue(code, segment_id, source):
    append_record(os.getenv("DICH_PDF_SUMMARY"), {
        "code": code, "segment_id": segment_id, "source_sha256": paragraph_fingerprint(source),
    })
    trace("segment_issue", code=code, segment_id=segment_id, source=source)


def dump_geometry(pdf, destination, include_glyphs=False):
    import pymupdf

    with pymupdf.open(pdf) as doc:
        for page in doc:
            flags = pymupdf.TEXTFLAGS_RAWDICT if include_glyphs else pymupdf.TEXTFLAGS_DICT
            flags &= ~pymupdf.TEXT_PRESERVE_IMAGES
            kind = "rawdict" if include_glyphs else "dict"
            data = page.get_text(kind, flags=flags)
            for block in data["blocks"]:
                for line in block.get("lines", []):
                    for span in line["spans"]:
                        if "text" in span:
                            span["text"] = redact(span["text"])
                        elif "chars" in span:
                            glyph_text = "".join(char["c"] for char in span["chars"])
                            if redact(glyph_text) != glyph_text:
                                span.pop("chars")
                                span["text"] = "[redacted]"
            append_record(destination, {"page": page.number + 1, **data})


def paragraph_fingerprint(text):
    """Retain exact word boundaries, without retaining the words in QA logs."""
    from hashlib import sha256

    return sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def segment_result(status, segment_id, source, target):
    # Language detection strips digits and operators. Coverage must distinguish
    # headers 01/02 and equations that differ only by a sign or subscript.
    digest = paragraph_fingerprint(source)
    append_record(os.getenv("DICH_PDF_SUMMARY"), {
        "kind": "result", "status": status, "segment_id": segment_id, "source_sha256": digest,
        **({"target_fingerprint": paragraph_fingerprint(target)} if target and status == "translated" else {}),
    })
    trace("paragraph_result", status=status, segment_id=segment_id, source=source, target=target)
