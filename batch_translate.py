#!/usr/bin/env python3
"""Translate PDF and EPUB files with a cloud provider or Ollama."""

import argparse
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
from hashlib import file_digest, sha256
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import random
import selectors
import shutil
import signal
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
from threading import Event, Thread
import time
import tomllib
import unicodedata
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import pymupdf
import tomlkit

from languages import LANGUAGES, language_pair, target_code, tr
from engine_runtime import ApiFailure, STOPPED, WORKER_EVENT

ROOT = Path(__file__).resolve().parent
MANIFEST = "completed.json"
PROGRESS_FILE = "progress.json"
PROOF_VERSION = 1
OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "translategemma:12b"
OLLAMA_MODELS = ("translategemma:12b", "translategemma:4b", "translategemma:27b")
FREE_PRESETS = {
    "siliconflow-free": ("SiliconFlow Free", "", "server-default", "siliconflow", ""),
}
DEFAULT_CHUNK_PAGES = 50
MAX_TOC_CHAPTER_PAGES = 80
RETRY_DELAYS = (4, 12, 36)
FAILBACK_INTERVAL = 600
MODES = {"mono": {"mono"}, "dual": {"dual"}, "both": {"mono", "dual"}}
FAILURES = {
    "access": tr("Access denied (HTTP 403/412). Check permissions or try another provider."),
    "content": tr("The reply changed the structure, terms or placeholders. Try another provider or model."),
    "offline": tr("Local PDF translation failed. Check the model and prepare PDF resources in Ollama settings."),
    "auth": tr("API key rejected. Update the key in Cloud API settings and resume."),
    "context": tr("Text exceeds the context limit. Choose a model with a larger context and resume."),
    "quota": tr("API quota or credit exhausted. Choose another provider or wait for a reset, then resume."),
    "temporary": tr("The API is busy or offline. Check your connection or choose another provider and resume."),
    "request": tr("Request rejected. Check the URL, model and permissions in Cloud API settings."),
    "local": tr("PDF output is incomplete. Check the installation and use a PDF with selectable text."),
}
CAUSES = {
    "timeout": tr("Request timed out"),
    "network": tr("Connection, TLS or DNS error"),
    "upstream": tr("Invalid response from the upstream server"),
    "upstream_timeout": tr("Upstream server timed out"),
    "unavailable": tr("Service temporarily unavailable"),
    "rate_limit": tr("Rate limit exceeded"),
    "authentication": tr("API key rejected"),
    "permissions": tr("Access denied"),
    "endpoint_or_model": tr("Endpoint or model not found"),
    "invalid_request": tr("Invalid request"),
    "context_limit": tr("Context limit exceeded"),
    "empty_completion": tr("Empty API response"),
    "invalid_vision_page": tr("Vision returned an empty page or missing images"),
}
STAGE_LABELS = {
    "preparing": tr("Preparing"),
    "analyzing_layout": tr("Analyzing the layout"),
    "extracting_glossary": tr("Extracting terms"),
    "translating": tr("Translating text"),
    "rendering": tr("Creating output files"),
}
telemetry = None


class TranslationIssue(Exception):
    pass


def document_languages(translation, source, target):
    try:
        return language_pair(source or translation.get("lang_in", "en"),
                             target or translation.get("lang_out", "vi"))
    except ValueError:
        raise TranslationIssue(tr("Choose different source and target languages.")) from None


@dataclass(frozen=True)
class Provider:
    name: str
    url: str
    model: str
    qps: int
    key: str = field(repr=False)
    engine: str = "openai"
    is_free: bool = True
    workers: int | None = None


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def emit(event, **fields):
    if telemetry and event in ("done", "paused", "cancelled", "error"):
        telemetry.publish_stats(force=True)
        telemetry.log("ERROR" if event == "error" else "INFO",
                      fields.get("message") or {"done": tr("Translation complete"), "paused": tr("Paused"),
                                                "cancelled": tr("Translation canceled")}[event])
    print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


class TaskTelemetry:
    def __init__(self, log_dir, task_id):
        self.task_id = task_id
        self.logger = logging.getLogger("dich_tai_lieu.task")
        self.logger.propagate = False
        self.logger.setLevel(logging.DEBUG)
        self.logger.addHandler(RotatingFileHandler(
            log_dir / "translation.jsonl", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8",
        ))
        self.started = time.monotonic()
        self.last_emit = 0
        self.last_debug = 0
        self.context = {}
        self.stage = "preparing"
        self.stats = dict(request_ok=0, request_failed=0, active=0)

    def log(self, level, message, *, display=True, **fields):
        entry = dict(timestamp=now_iso(), task_id=self.task_id, stage=self.stage, **self.context)
        entry.update(level=level, message=message, **fields)
        self.logger.log(getattr(logging, level), json.dumps(entry, ensure_ascii=False))
        if display:
            emit("log", **entry)

    def handle(self, event):
        kind = event["event"]
        if kind == "engine_stage":
            stage, label = pdf_stage(event.get("stage"))
            self.set_stage(stage, label, event.get("stage_current"), event.get("stage_total"))
        elif kind == "engine_notice":
            self.log("INFO", event["message"])
        elif kind == "request_start":
            self.stats["active"] = event["active"]
            self.log("DEBUG", tr("Sending request"), display=False, prompt_chars=event["prompt_chars"])
            self.publish_stats()
        elif kind == "request_end":
            self.stats["active"] = event["active"]
            key = "request_ok" if event["ok"] else "request_failed"
            self.stats[key] += 1
            for token in ("input_tokens", "output_tokens", "cached_tokens"):
                if event.get(token) is not None:
                    self.stats[token] = self.stats.get(token, 0) + event[token]
            failure = CAUSES.get(event.get("cause"), event.get("cause"))
            message = tr("API response received") if event["ok"] else tr("API error · {0}", failure or tr("Invalid response"))
            now = time.monotonic()
            display = not event["ok"] or now - self.last_debug >= 1
            if display:
                self.last_debug = now
            self.log("DEBUG" if event["ok"] else "WARNING", message, display=display,
                     **{k: event[k] for k in ("http_status", "duration_ms") if event.get(k) is not None})
            self.publish_stats(force=not event["ok"])

    def publish_stats(self, force=False):
        if force or time.monotonic() - self.last_emit >= 0.35:
            self.last_emit = time.monotonic()
            emit("metrics", **self.stats, timestamp=now_iso(),
                 elapsed_seconds=round(self.last_emit - self.started, 1))

    def set_stage(self, stage, label=None, current=None, total=None):
        changed = stage != self.stage
        self.stage = stage
        label = label or STAGE_LABELS.get(stage, stage)
        if changed:
            self.log("INFO", label)
        emit("stage", stage=stage, message=label, stage_current=current, stage_total=total,
             timestamp=now_iso(), **self.context)


def pdf_stage(label):
    name = (label or "").lower()
    if "term extraction" in name:
        return "extracting_glossary", tr("Extracting terms")
    if "translate paragraphs" in name:
        return "translating", tr("Translating paragraphs")
    if any(word in name for word in ("typesetting", "drawing", "font", "save pdf", "write pdf")):
        return "rendering", tr("Creating the PDF")
    return "analyzing_layout", tr("Analyzing the PDF layout")


def emit_stage(stage):
    if telemetry:
        telemetry.set_stage(stage)


def stop_event(stop):
    try:
        raw = stop.read_bytes()
    except FileNotFoundError:
        return "paused"
    if not raw:
        return "paused"
    if raw.startswith(b"skip:"):
        return "skip"
    return "cancelled"


def watch_ui_owner(owner, stop, finished):
    while not finished.wait(0.2):
        if os.getppid() != owner:
            # The app crashed or was killed. Ask the surviving batch to checkpoint and stop.
            stop.touch(mode=0o600, exist_ok=True)
            return


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def identity(obj):
    return sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_receipt(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".json-", dir=path.parent) as temp:
        stage = Path(temp) / path.name
        with stage.open("w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        stage.replace(path)
    if hasattr(os, "chflags") and hasattr(stat, "UF_HIDDEN") and path.name in (MANIFEST, PROGRESS_FILE):
        with suppress(OSError):
            os.chflags(path, stat.UF_HIDDEN)


def atomic_copy(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".copy-", dir=dst.parent) as temp:
        stage = Path(temp) / dst.name
        shutil.copyfile(src, stage)
        with stage.open("rb") as stream:
            os.fsync(stream.fileno())
        stage.replace(dst)


def valid_base_url(value):
    """Use HTTPS for cloud keys and permit plain HTTP only on this machine."""
    if not isinstance(value, str) or re.search(r"[\s\\?#\x00-\x1f\x7f]", value):
        return False
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        return False
    return bool(host and url.username is None and url.password is None
                and not url.netloc.endswith(":") and port != 0
                and (url.scheme == "https" or
                     (url.scheme == "http" and host in ("localhost", "127.0.0.1", "::1"))))


def secret(root, entry, legacy):
    provider_id = entry.get("id")
    if not isinstance(provider_id, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", provider_id):
        return "", tr("Could not read the key file")
    folder = root / "keys"
    path = folder / provider_id
    try:
        if folder.is_symlink():
            return "", tr("Could not read the key file")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid() or info.st_size > 16384):
                return "", tr("The key file must belong to your account and have permissions set to 600")
            stored = json.load(stream)
            if stored["url"] != entry["url"]:
                return "", tr("The URL changed. Save a key for the new URL.")
            value = stored["key"].strip()
    except FileNotFoundError:
        legacy_url = legacy.get("openai_compatible_base_url", "")
        use_legacy = entry["id"] == "deepinfra" and entry["url"].rstrip("/") == legacy_url.rstrip("/")
        value = (legacy.get("openai_compatible_api_key") or "").strip() if use_legacy else ""
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return "", tr("Could not read the key file")
    if not value or value.startswith("YOUR_") or value == "ollama" or "\r" in value or "\n" in value:
        return "", tr("No key saved")
    return value, ""


def preset_provider(provider_id, qps=4):
    name, url, model, engine, key = FREE_PRESETS[provider_id]
    return Provider(name, url, model, qps, key, engine, workers=4)


def checks_path(root):
    return root / ".app-state" / "source-checks.json"


def check_record(root, name, fingerprint, passed):
    path = checks_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    records = read_json(path)
    records[name] = {"stamp": fingerprint, "passed": passed}
    write_receipt(path, records)


def preset_stamp(provider):
    return f"{PROOF_VERSION}:{provider.model}"


def ollama_binary():
    for candidate in (
        shutil.which("ollama"),
        "/opt/homebrew/bin/ollama",
        "/usr/local/bin/ollama",
        str(Path.home() / ".local/bin/ollama"),
    ):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    return None


def status_models():
    with httpx.Client(timeout=4, trust_env=False) as client:
        response = client.get(f"{OLLAMA_HOST}/api/tags")
        response.raise_for_status()
        return response.json().get("models", [])


def running_ollama_models():
    try:
        with httpx.Client(timeout=4, trust_env=False) as client:
            response = client.get(f"{OLLAMA_HOST}/api/ps")
            response.raise_for_status()
            items = response.json().get("models", [])
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return [], 0
    names = [str(item["name"]) for item in items if item.get("name")]
    total_bytes = sum(int(item.get("size_vram") or item.get("size") or 0) for item in items)
    return names, round(total_bytes / (1024 * 1024))


def ollama_model_entry(model, models):
    # Require an explicit local tag and reject any remote-backed model.
    return next((item for item in models if item.get("name") == model
                 and item.get("digest") and not item.get("remote_host")
                 and not item.get("remote_model")), None)


def ollama_provider(model, workers=1):
    if model not in OLLAMA_MODELS:
        raise TranslationIssue(tr("Select a TranslateGemma model in Ollama settings."))
    try:
        entry = ollama_model_entry(model, status_models())
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise TranslationIssue(tr("Could not connect to Ollama. Start the service and refresh its status.")) from None
    if entry is None:
        raise TranslationIssue(tr("Download {0} in Ollama settings and try again.", model))
    safe_workers = max(1, min(2, int(workers)))
    return Provider(
        "Ollama · Mac",
        f"{OLLAMA_HOST}/v1",
        model,
        safe_workers,
        "ollama",
        "ollama",
        workers=safe_workers,
    ), str(entry["digest"])


def provider_failure(provider, outcome):
    failure = outcome if isinstance(outcome, ApiFailure) else ApiFailure(outcome)
    detail = FAILURES[failure.kind]
    if failure.status is not None:
        detail = f"HTTP {failure.status} · {CAUSES.get(failure.cause, failure.cause or detail)}. {detail}"
    elif failure.cause:
        detail = f"{CAUSES.get(failure.cause, failure.cause)}. {detail}"
    return f"{provider.name} · {provider.model} | {detail}"


def eligible_providers(root, settings, config):
    legacy = config.get("openaicompatible_detail", {})
    verified = read_json(checks_path(root))
    providers = settings.get("providers")
    if providers is None:
        providers = [{"id": "siliconflow-free", "name": "SiliconFlow Free", "enabled": True, "qps": 4, "cost": "free"}]
    seen = set()
    for entry in providers:
        if not isinstance(entry, dict) or entry.get("enabled") is not True:
            continue
        provider_id = entry.get("id")
        if (not isinstance(provider_id, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", provider_id)
                or provider_id == "bilibili-free" or provider_id in seen):
            continue
        seen.add(provider_id)
        name = entry.get("name") or provider_id
        if provider_id in FREE_PRESETS:
            provider = preset_provider(provider_id, max(1, min(4, int(entry.get("qps", 4)))))
            expected = {"stamp": preset_stamp(provider), "passed": True}
            if verified.get(provider_id) != expected:
                emit("skip", message=tr("{0} · Run the English to Vietnamese check in Cloud API settings.", provider.name))
                continue
            yield provider
            continue
        if settings.get("freeOnly", True):
            allowed = entry.get("cost") == "free" and provider_id != "gemini-pro"
        else:
            allowed = entry.get("cost") in {"free", "paid"} and (provider_id != "gemini-pro" or entry["cost"] == "paid")
        if not allowed:
            emit("skip", message=tr("{0} · Pricing not confirmed for this mode", name))
            continue
        try:
            qps = int(entry.get("qps", 4))
        except (ValueError, TypeError):
            qps = 0
        if (not valid_base_url(entry.get("url")) or not isinstance(entry.get("model"), str)
                or not entry["model"].strip() or not 1 <= qps <= 100):
            emit("skip", message=tr("{0} · Check the URL, model and rate limit in Cloud API settings", name))
            continue
        key, reason = secret(root, entry, legacy)
        if reason:
            emit("skip", message=f"{name} | {reason}")
            continue
        base_url = entry["url"].rstrip("/").removesuffix("/chat/completions")
        yield Provider(name, base_url, entry["model"].strip(), qps, key,
                       is_free=entry.get("cost") == "free", workers=settings.get("workers", 4))


def pdf_pages(path):
    try:
        with path.open("rb") as stream:
            if b"%PDF-" not in stream.read(1024):
                return 0
            stream.seek(max(0, path.stat().st_size - 2048))
            if b"%%EOF" not in stream.read():
                return 0
        with pymupdf.open(path) as doc:
            return doc.page_count if doc.is_pdf and not doc.is_repaired and not doc.needs_pass else 0
    except (OSError, RuntimeError, ValueError):
        return 0


def book_slug(source):
    stem = unicodedata.normalize("NFC", source.stem)
    stem = re.sub(r"\s*--\s*Anna[’']s Archive\s*$", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"\s*--\s*[0-9a-fA-F]{16,64}\s*$", "", stem)
    cleaned = re.sub(r'[\\/\x00-\x1f\x7f]+', "_", stem).strip(" ._")
    cleaned = cleaned.encode("utf-8")[:100].decode("utf-8", errors="ignore").strip(" ._,-")
    return cleaned or "sach-pdf"


def sanitize_chapter_token(title):
    normalized = unicodedata.normalize("NFC", title).strip()
    token = re.sub(r"[^\w\-]+", "_", normalized, flags=re.UNICODE).strip("_")
    token = token.encode("utf-8")[:64].decode("utf-8", errors="ignore").strip("_")
    return token or "Chapter"


def parse_page_ranges(spec, max_page):
    """Phân tích dải trang kiểu '1-50, 120-150' thành danh sách (start, end) hợp lệ không chồng chéo."""
    raw = str(spec or "").strip()
    if not raw:
        raise TranslationIssue(tr("Enter a page range."))
    intervals = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        match = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", token)
        if not match:
            raise TranslationIssue(tr("Invalid range “{0}”. Try 1-50 or 1-50, 120-150.", token))
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) is not None else start
        if start < 1 or end < start or end > max_page:
            raise TranslationIssue(tr("Page range “{0}” is outside pages 1–{1}.", token, max_page))
        intervals.append((start, end))
    if not intervals:
        raise TranslationIssue(tr("Select at least one valid page."))
    intervals.sort()
    merged = [intervals[0]]
    for start, end in intervals[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + 1:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def parse_chapter_selection(spec, max_chap):
    """Phân tích danh sách chương được chọn kiểu '1,3-5'."""
    selected = []
    seen = set()
    for start, end in parse_page_ranges(spec, max_chap):
        for idx in range(start, end + 1):
            if idx not in seen:
                seen.add(idx)
                selected.append(idx)
    return selected


def build_chapter_plan_for_ranges(doc, ranges, chunk_size=DEFAULT_CHUNK_PAGES, max_chapter_pages=MAX_TOC_CHAPTER_PAGES):
    """Tạo danh sách chương chỉ bao gồm các dải trang được người dùng chọn."""
    chunk_size = max(1, min(DEFAULT_CHUNK_PAGES, int(chunk_size)))
    max_chapter_pages = max(chunk_size, int(max_chapter_pages))
    full_plan = build_chapter_plan(doc, doc.page_count, chunk_size=chunk_size, max_chapter_pages=max_chapter_pages)
    if len(ranges) == 1 and ranges[0] == (1, doc.page_count):
        return full_plan
    plan = []
    for r_start, r_end in ranges:
        # Cắt giao từng chương trong mục lục/cụm theo dải trang đã chọn
        covered = False
        for chap in full_plan:
            c_start, c_end = chap["range"]
            inter_start = max(r_start, c_start)
            inter_end = min(r_end, c_end)
            if inter_start > inter_end:
                continue
            covered = True
            for sub_first in range(inter_start, inter_end + 1, chunk_size):
                sub_last = min(sub_first + chunk_size - 1, inter_end)
                idx = len(plan) + 1
                base_title = chap["title"] if chap.get("source_kind") != "chunk" else ""
                title = (
                    f"{base_title} (" + tr("Pages {0}–{1}", sub_first, sub_last) + ")"
                    if base_title
                    else tr("Part {0} (pages {1}–{2})", idx, sub_first, sub_last)
                )
                token = sanitize_chapter_token(base_title) if base_title else "Part"
                plan.append({
                    "index": idx,
                    "id": f"{idx:02d}_{token}_p{sub_first}-{sub_last}",
                    "title": title,
                    "range": [sub_first, sub_last],
                    "pages": sub_last - sub_first + 1,
                    "source_kind": "range",
                })
        if not covered:
            for sub_first in range(r_start, r_end + 1, chunk_size):
                sub_last = min(sub_first + chunk_size - 1, r_end)
                idx = len(plan) + 1
                plan.append({
                    "index": idx,
                    "id": f"Part_{idx:02d}_p{sub_first}-{sub_last}",
                    "title": tr("Part {0} (pages {1}–{2})", idx, sub_first, sub_last),
                    "range": [sub_first, sub_last],
                    "pages": sub_last - sub_first + 1,
                    "source_kind": "range",
                })
    return plan


def build_chapter_plan(doc, target_pages, chunk_size=DEFAULT_CHUNK_PAGES, max_chapter_pages=MAX_TOC_CHAPTER_PAGES):
    chunk_size = max(1, min(DEFAULT_CHUNK_PAGES, int(chunk_size)))
    max_chapter_pages = max(chunk_size, int(max_chapter_pages))
    raw_toc = [
        (int(level), str(title or "").strip(), int(page))
        for level, title, page in doc.get_toc(simple=True)
        if 1 <= int(page) <= target_pages
    ]
    top_level = min((level for level, _, _ in raw_toc), default=1)
    level1 = []
    for idx, (level, title, page) in enumerate(raw_toc):
        if level != top_level:
            continue
        label = title or f"Chapter {idx + 1}"
        if level1 and page < level1[-1][1]:
            continue
        if level1 and page == level1[-1][1]:
            level1[-1] = (label, page)
        else:
            level1.append((label, page))

    plan = []
    if not level1:
        part_num = 1
        for first in range(1, target_pages + 1, chunk_size):
            last = min(first + chunk_size - 1, target_pages)
            plan.append({
                "index": part_num,
                "id": f"Part_{part_num:02d}_p{first}-{last}",
                "title": tr("Part {0} (pages {1}–{2})", part_num, first, last),
                "range": [first, last],
                "pages": last - first + 1,
                "source_kind": "chunk",
            })
            part_num += 1
        return plan

    sections = []
    if level1[0][1] > 1:
        sections.append(("Front Matter", 1, level1[0][1] - 1))
    for i, (title, start) in enumerate(level1):
        end = (level1[i + 1][1] - 1) if i + 1 < len(level1) else target_pages
        if start <= end:
            sections.append((title, start, end))

    index = 1
    for title, start, end in sections:
        span = end - start + 1
        token = sanitize_chapter_token(title)
        if span <= max_chapter_pages:
            plan.append({
                "index": index,
                "id": f"{index:02d}_{token}",
                "title": title,
                "range": [start, end],
                "pages": span,
                "source_kind": "toc",
            })
            index += 1
        else:
            part_num = 1
            for sub_first in range(start, end + 1, chunk_size):
                sub_last = min(sub_first + chunk_size - 1, end)
                if len(sections) == 1:
                    chap_id = f"Part_{part_num:02d}_p{sub_first}-{sub_last}"
                else:
                    chap_id = f"{index:02d}_{token}_Part_{part_num:02d}_p{sub_first}-{sub_last}"
                plan.append({
                    "index": index,
                    "id": chap_id,
                    "title": tr("{0} · Part {1} (pages {2}–{3})", title, part_num, sub_first, sub_last),
                    "range": [sub_first, sub_last],
                    "pages": sub_last - sub_first + 1,
                    "source_kind": "toc-chunk",
                })
                index += 1
                part_num += 1
    return plan


def output_groups(files, lang_out="vi"):
    groups = set()
    for name in files:
        if name.endswith((".mono.pdf", f"-{target_code(lang_out)}-full.pdf")):
            groups.add("mono")
        elif name.endswith((".dual.pdf", "-dual-full.pdf")):
            groups.add("dual")
    return groups


def expected_page_count(name, pages, alternating):
    is_dual = name.endswith((".dual.pdf", "-dual-full.pdf", "-dual.pdf"))
    return pages * (2 if alternating and is_dual else 1)


def valid_stage_outputs(folder, files, mode, pages, alternating, hashes=None, *, lang_out="vi"):
    if (not isinstance(files, list) or not files
            or any(not isinstance(name, str) or Path(name).name != name for name in files)
            or len(files) != len(MODES[mode]) or output_groups(files, lang_out) != MODES[mode]):
        return False
    for name in files:
        if not name.endswith((".mono.pdf", ".dual.pdf", f"-{target_code(lang_out)}-full.pdf", "-dual-full.pdf")):
            return False
        expected = expected_page_count(name, pages, alternating)
        path = folder / name
        if pdf_pages(path) != expected or (hashes is not None and digest(path) != hashes.get(name)):
            return False
    return True


def validate_receipt(folder, metadata, mode, pages, alternating):
    data = read_json(folder / MANIFEST)
    try:
        if not all(data.get(key) == value for key, value in metadata.items()):
            return None
        if not valid_stage_outputs(folder, data["files"], mode, pages, alternating, data["hashes"]):
            return None
        glossary = data.get("glossary", {})
        if not isinstance(glossary, dict) or any(
            Path(name).name != name or not name.endswith(".glossary.csv")
            or digest(folder / name) != checksum for name, checksum in glossary.items()
        ):
            return None
        return data
    except (KeyError, OSError, TypeError, AttributeError):
        return None


def chapter_export_targets(chapter_id, mode):
    targets = []
    if mode in ("mono", "both"):
        targets.append(("mono", f"chapters/{chapter_id}.pdf"))
    if mode in ("dual", "both"):
        targets.append(("dual", f"chapters/{chapter_id}-dual.pdf"))
    return targets


def full_export_targets(slug, mode, lang_out="vi"):
    targets = []
    if mode in ("mono", "both"):
        targets.append(("mono", f"{slug}-{target_code(lang_out)}-full.pdf"))
    if mode in ("dual", "both"):
        targets.append(("dual", f"{slug}-dual-full.pdf"))
    return targets


def export_chapter_files(work_folder, stage_files, book_dir, chapter_id, mode, pages, alternating):
    by_kind = {}
    for name in stage_files:
        if name.endswith(".mono.pdf"):
            by_kind["mono"] = work_folder / name
        elif name.endswith(".dual.pdf"):
            by_kind["dual"] = work_folder / name
    exported = []
    for kind, rel_path in chapter_export_targets(chapter_id, mode):
        src = by_kind.get(kind)
        dst = book_dir / rel_path
        if src is None:
            raise TranslationIssue(FAILURES["local"])
        expected = expected_page_count(rel_path, pages, alternating)
        if pdf_pages(dst) != expected or digest(dst) != digest(src):
            atomic_copy(src, dst)
        exported.append(rel_path)
    return exported


def pdf_translation_coverage(pages, records):
    from translation_quality import coverage

    outcomes = {}
    deep = any("deep_qa" in page for page in pages)
    for row in records:
        if row.get("kind") != "result":
            continue
        key = (row.get("chapter_id"), row["source_sha256"]) if deep else row["source_sha256"]
        # Each result is final for one occurrence, after retries. A successful
        # occurrence must not hide a fallback elsewhere in the same book.
        if key not in outcomes or row["status"] == "unresolved" or outcomes[key] == "skipped":
            outcomes[key] = row["status"]
    residue = sum(len(page.get("source_prose", [])) for page in pages)
    misses = sum(value == "unresolved" for value in outcomes.values())
    issues = [issue for page in pages for issue in page.get("after", [])]
    protected_fallback = any(action["action"].startswith("retain_source")
                             for page in pages for action in page.get("actions", []))
    return {
        **coverage(sum(value == "translated" for value in outcomes.values()),
                   sum(value == "skipped" for value in outcomes.values()), max(residue, misses),
                   sum(row.get("code") == "invalid_placeholders" for row in records)
                   + sum(issue["code"] == "placeholder_leaked" for issue in issues),
                   reviewed=protected_fallback or bool(issues)
                   or any(page.get("deep_qa", {}).get("issues") for page in pages)),
        "layout_errors": len(issues),
        "font_errors": sum(issue["code"] in ("small_font", "excessive_shrink", "invalid_glyph") for issue in issues),
        "pages_to_review": [page["page"] for page in pages if page["status"] != "PASS"],
        "rendered_source_blocks": residue,
        **({"unresolved_segments": misses} if not deep else {}),
        "response_structure_repairs": sum(row.get("kind") == "structure" for row in records),
        "count_scope": "deep_pages" if deep else "distinct_worker_source_segments_and_visible_source_residue",
    }


def run_cli(root, source, output, config, provider, mode, glossaries, stop=None, *,
            pdf_engine="fast", deep_cache=None, parse_provider=None):
    from pdf_layout import prepare_pdf, restore_pdf, write_pdf_modes
    from pdf_layout_runtime import restore_citation_links
    from pdf_quality import quality_gate, quality_status
    from pdf_diagnostics import dump_geometry

    deep = pdf_engine == "deep"
    if deep and deep_cache is None:
        return ApiFailure("local", cause="Missing deep PDF cache directory")
    with TemporaryDirectory(prefix=".layout-", dir=source.parent) as temporary:
        folder = Path(temporary)
        prepared = folder / source.name
        inline_text = {}
        changed, regions = (False, []) if deep else prepare_pdf(source, prepared, stop, inline_text=inline_text)
        if stop is not None and stop.exists():
            return STOPPED
        diagnostics = None
        if trace_path := os.environ.get("DICH_PDF_TRACE_DIR"):
            diagnostic_root = Path(trace_path).expanduser().resolve()
            diagnostic_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            diagnostics = Path(mkdtemp(prefix="chapter-", dir=diagnostic_root))
            dump_geometry(source, diagnostics / "source.jsonl")
            if changed:
                dump_geometry(prepared, diagnostics / "prepared.jsonl")
        rendered = folder / "rendered"
        rendered.mkdir()
        if deep:
            reason = run_pdf_deep_worker(root, source, rendered, config, provider, glossaries,
                                         deep_cache, parse_provider or provider, stop)
        else:
            reason = run_pdf_worker(root, prepared if changed else source, rendered, config, provider,
                                    "mono", glossaries, stop, diagnostics, inline_text=inline_text)
        if reason is not None:
            return reason
        names = [path.name for path in rendered.glob("*.pdf")]
        if not valid_stage_outputs(rendered, names, "mono", pdf_pages(source), False):
            return ApiFailure("local", cause="invalid PDF layout output")
        staged = rendered / names[0]
        if diagnostics:
            dump_geometry(staged, diagnostics / "native-render.jsonl", include_glyphs=True)
        summary = rendered / "segments.jsonl"
        segments = [json.loads(line) for line in summary.read_text().splitlines()] if summary.is_file() else []
        fingerprints = {row.pop("target_fingerprint") for row in segments if "target_fingerprint" in row}
        alternating = config["pdf"].get("use_alternating_pages_dual", False)
        translated_first = config["pdf"].get("dual_translate_first", False)
        try:
            retained = []
            shaping = {}
            target = config["translation"].get("lang_out", "vi")
            if not deep and target in ("hi", "th"):
                from pdf_shaping import shape_fast_pdf

                shaped = folder / "shaped" / staged.name
                shaped.parent.mkdir()
                shaping = shape_fast_pdf(staged, shaped, target, stop)
                if stop is not None and stop.exists():
                    return STOPPED
                if shaped.is_file():
                    staged = shaped
            if changed:
                restored = folder / "restored"
                restored.mkdir()
                retained = restore_pdf(source, staged, restored, regions, "mono", False, False,
                                       config["pdf"].get("translate_table_text", True)
                                       and config["translation"].get("lang_out", "vi") == "vi",
                                       allow_source_fallback=True)
                staged = restored / staged.name
            checked = folder / "checked.pdf"
            report = quality_gate(source, staged, checked, stop=stop, source_retained=retained,
                                  fingerprints=fingerprints,
                                  compare_prose=config["translation"].get("lang_in", "en") == "en"
                                  and config["translation"].get("lang_out", "vi") != "en",
                                  **({"reflow": True} if deep else {}))
            if report is None or (stop is not None and stop.exists()):
                return STOPPED
            for index, runs in shaping.items():
                entry = report[index]
                if runs:
                    entry["actions"].append({"action": "shape_script", "runs": runs})
                else:
                    entry["after"] = [*entry["after"], {"code": "script_shaping_unverified", "severity": "WARNING"}]
                    if entry["status"] == "PASS":
                        entry["status"] = "WARNING"
            if deep:
                page_qa = read_json(rendered / "deep-qa.json")
                for entry in report:
                    qa = page_qa[str(entry["page"])]
                    entry["deep_qa"] = qa
                    if qa.get("source_retained"):
                        entry["actions"].append({"action": "retain_source_page"})
                    if qa["issues"] and entry["status"] == "PASS":
                        entry["status"] = "WARNING"
            status = quality_status(report, [row for row in segments if row.get("kind") != "result"])
            write_receipt(output / "quality.json", {"status": status, "pages": report, "segments": segments,
                                                   **pdf_translation_coverage(report, segments)})
            if diagnostics:
                dump_geometry(checked, diagnostics / "checked-render.jsonl", include_glyphs=True)
            if status == "FAILED":
                return ApiFailure("local", cause="PDF quality validation failed")
            with pymupdf.open(source) as original, pymupdf.open(checked) as result:
                restore_citation_links(original, result)
                write_pdf_modes(original, result, output, staged.name.removesuffix(".mono.pdf"),
                                mode, alternating, translated_first)
            if mode != "mono" and not alternating:
                with pymupdf.open(source) as original:
                    for path in output.glob("*.dual.pdf"):
                        with pymupdf.open(path) as result:
                            if restore_citation_links(original, result, dual=True, translated_first=translated_first):
                                result.saveIncr()
        except (ValueError, RuntimeError) as error:
            return ApiFailure("local", cause=str(error) if isinstance(error, ValueError) else "PDF layout")
        for glossary in rendered.glob("*.glossary.csv"):
            atomic_copy(glossary, output / glossary.name)
        return None


def run_pdf_worker(root, source, output, config, provider, mode, glossaries, stop=None, diagnostics=None,
                   *, inline_text=None):
    isolated = deepcopy(config)
    silicon = provider.engine == "siliconflow"
    local = provider.engine == "ollama"
    if not silicon:
        isolated["openaicompatible_detail"].update(
            openai_compatible_base_url=provider.url,
            openai_compatible_model=provider.model,
        )
    if silicon:
        isolated["translation"]["pool_max_workers"] = 4
    elif local:
        local_workers = max(1, min(2, int(provider.workers or 1)))
        isolated["translation"]["pool_max_workers"] = local_workers
        isolated["openaicompatible_detail"]["openai_compatible_timeout"] = str(
            max(120, int(isolated["openaicompatible_detail"].get("openai_compatible_timeout", 180)))
        )
    if local:
        # Single-turn TranslateGemma uses plain text + formula placeholders and project glossary directly.
        isolated["translation"].update(no_auto_extract_glossary=True, save_auto_extracted_glossary=False)
        isolated["translation"].pop("rpc_doclayout", None)
    concurrency = min(4, max(1, int(isolated["translation"].get("pool_max_workers", 4))))
    isolated["translation"]["pool_max_workers"] = concurrency
    isolated["translation"]["term_pool_max_workers"] = concurrency
    isolated["translation"]["qps"] = provider.qps
    isolated["translation"]["term_qps"] = provider.qps
    if glossaries:
        isolated["translation"]["glossaries"] = ",".join(map(str, glossaries))
    staged_config = source.parent / "cli.toml"
    staged_config.write_text(tomlkit.dumps(isolated), encoding="utf-8")
    command = [sys.executable, str(ROOT / "pdf2zh_worker.py"), str(source),
               "--config-file", str(staged_config), "--output", str(output),
               "--siliconflowfree" if silicon else "--openaicompatible"]
    command.extend({"mono": ["--no-dual"], "dual": ["--no-mono"], "both": []}[mode])
    # Prevent ambient engine flags and keys from overriding the explicit selection.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PDF2ZH_")}
    env.update(
        COLUMNS="240",
        NO_COLOR="1",
        DICH_PDF_ENGINE=provider.engine,
        PDF2ZH_LANG_IN=str(isolated["translation"].get("lang_in", "en")),
        PDF2ZH_LANG_OUT=str(isolated["translation"].get("lang_out", "vi")),
    )
    env.update(DICH_QPS=str(provider.qps), DICH_CONCURRENCY=str(concurrency), DICH_PARENT_PID=str(os.getpid()))
    env["DICH_PDF_SUMMARY"] = str(output / "segments.jsonl")
    env.pop("DICH_PDF_EQUATIONS", None)
    if inline_text:
        # This map lives only inside the per-chapter temporary directory.
        equations_file = output / "equations.json"
        write_receipt(equations_file, inline_text)
        env["DICH_PDF_EQUATIONS"] = str(equations_file)
    if diagnostics is not None:
        env["DICH_PDF_TRACE_FILE"] = str(diagnostics / "exchange.jsonl")
    if stop is not None:
        env["DICH_STOP"] = str(stop)
    if provider.key:
        env["PDF2ZH_OPENAI_COMPATIBLE_API_KEY"] = provider.key
    if local:
        url = urlsplit(provider.url)
        if url.hostname != "127.0.0.1" or url.scheme != "http" or not url.port:
            return "offline"
        sandbox = (f'(version 1)(allow default)(deny network*)'
                   f'(allow network-outbound (remote ip "localhost:{url.port}"))')
        command[:0] = ["/usr/bin/sandbox-exec", "-p", sandbox]
        env = {k: v for k, v in env.items() if not k.lower().endswith("_proxy")}
        env.update(OLLAMA_NO_CLOUD="1", HF_HUB_OFFLINE="1")

    return run_pdf_subprocess(root, command, env, stop, local)


def run_pdf_deep_worker(root, source, output, config, provider, glossaries, cache_dir, vision, stop):
    local = provider.engine == "ollama"
    if local:
        url = urlsplit(provider.url)
        if url.hostname != "127.0.0.1" or url.scheme != "http" or not url.port or vision != provider:
            return "offline"
    staged_config = output / "deep.toml"
    isolated = {
        "pdf_deep": dict(config["pdf_deep"]),
        "translation": dict(config["translation"], glossaries=[str(path) for path in glossaries]),
        "provider": {"url": provider.url, "model": provider.model, "qps": provider.qps},
        "vision": {"url": vision.url, "model": vision.model, "qps": vision.qps},
        "timeout": int(config["openaicompatible_detail"].get("openai_compatible_timeout", 90)),
    }
    staged_config.write_text(tomlkit.dumps(isolated), encoding="utf-8")
    command = [sys.executable, str(ROOT / "pdf_deep_worker.py"), str(source), "--config-file",
               str(staged_config), "--output", str(output), "--cache-dir", str(cache_dir)]
    env = dict(os.environ, DICH_DEEP_API_KEY=provider.key, DICH_DEEP_VISION_KEY=vision.key,
               DICH_STOP=str(stop) if stop is not None else "", DICH_PARENT_PID=str(os.getpid()))
    if local:
        sandbox = (f'(version 1)(allow default)(deny network*)'
                   f'(allow network-outbound (remote ip "localhost:{url.port}"))')
        command[:0] = ["/usr/bin/sandbox-exec", "-p", sandbox]
    return run_pdf_subprocess(root, command, env, stop, local)


def run_pdf_subprocess(root, command, env, stop, local):
    finished = False
    failure = None
    engine_error = None
    stop_deadline = None
    failure_deadline = None
    buffered = b""
    with subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, env=env, start_new_session=True) as child:
        try:
            with selectors.DefaultSelector() as stream:
                stream.register(child.stdout, selectors.EVENT_READ)
                while True:
                    now = time.monotonic()
                    if stop is not None and stop.exists():
                        if stop_deadline is None:
                            stop_deadline = now + 12
                        if now >= stop_deadline:
                            break
                    if failure_deadline is not None and now >= failure_deadline:
                        break
                    if not stream.select(timeout=0.2):
                        continue
                    block = os.read(child.stdout.fileno(), 65536)
                    if not block:
                        break
                    lines = (buffered + block).split(b"\n")
                    buffered = lines.pop()[-65536:]
                    for line in lines:
                        if not line.startswith(WORKER_EVENT.encode()):
                            continue
                        try:
                            event = json.loads(line[len(WORKER_EVENT):])
                        except ValueError:
                            continue
                        kind = event["event"]
                        if kind == "engine_finished":
                            finished = True
                        elif kind == "engine_error":
                            engine_error = event["cause"]
                        elif kind == "api_failure" and failure is None:
                            failure = ApiFailure(**{k: v for k, v in event.items() if k != "event"})
                            failure_deadline = time.monotonic() + 5
                        if telemetry:
                            telemetry.handle(event)
            if finished and child.poll() in (None, 0) and failure is None:
                return None
            if stop is not None and stop.exists():
                return STOPPED
            if failure is not None:
                return failure
            return ApiFailure("offline" if local else "local", cause=engine_error)
        finally:
            if child.poll() is None:
                try:
                    child.wait(timeout=0.75)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(child.pid, signal.SIGTERM)
                    try:
                        child.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        with suppress(ProcessLookupError):
                            os.killpg(child.pid, signal.SIGKILL)
                        child.wait()
            # The process group belongs to this attempt, including any inherited worker.
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGTERM)
            if telemetry:
                telemetry.stats["active"] = 0
                telemetry.publish_stats(force=True)


def probe_provider(provider):
    """Check the translation route itself, with no document text or retries."""
    timeout = httpx.Timeout(5, connect=3)
    try:
        with httpx.Client(timeout=timeout) as client:
            if provider.engine == "siliconflow":
                from pdf2zh_next.translator.translator_impl.siliconflowfree import AVAILABLE_SERVER_ENDPOINTS

                # Use the preset's health API. The translator does its own
                # endpoint selection when a real chapter is assigned.
                response = client.post(f"{AVAILABLE_SERVER_ENDPOINTS[0]}/check")
                return response.is_success and response.json().get("status") == "ok"
            response = client.post(
                f"{provider.url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {provider.key}"},
                json={"model": provider.model,
                      "messages": [{"role": "user", "content": "Reply with only: OK"}]},
            )
            if not response.is_success:
                return False
            reply = response.json()["choices"][0]["message"]["content"]
            return reply.strip(" \t\r\n.!\"'`").casefold() == "ok"
    except (httpx.HTTPError, KeyError, IndexError, ValueError, AttributeError, TypeError):
        return False


class ProviderSession:
    def __init__(self, root, settings, config, route, *, deep_options=None):
        self.root = root
        self.settings = settings
        self.config = config
        self.route = route
        self.providers = None
        self.active = None
        self.active_index = 0
        self.next_failback_check = None
        self.switches = 0
        self.retries = max(0, min(len(RETRY_DELAYS), int(settings.get("maxRetries", len(RETRY_DELAYS)))))
        self.unattended = bool(settings.get("unattendedMode", False))
        self.unattended_max_wait = max(60, int(settings.get("unattendedMaxWaitSeconds", 3600)))
        self.completed_sources = set()
        self.announced_source = None
        self.deep_options = deep_options
        self.deep_vision = None

    def _next_fallback_index(self):
        if not self.providers or self.switches >= self.settings.get("maxSwitches", 2):
            return None
        paid_fallback = self.settings.get("allowPaidFallback", False)
        allow_paid = paid_fallback or (self.active is not None and not self.active.is_free)
        return next(
            (i for i in range(self.active_index + 1, len(self.providers))
             if self.providers[i].is_free or allow_paid),
            None,
        )

    def check_higher_priorities(self, stop):
        if self.next_failback_check is None or time.monotonic() < self.next_failback_check:
            return
        for index, provider in enumerate(self.providers[:self.active_index]):
            if stop.exists():
                break
            if probe_provider(provider):
                self.active_index = index
                self.active = provider
                message = tr("{0} · {1} responded. Returning to the preferred provider.", provider.name, provider.model)
                emit("notice", message=message)
                if telemetry:
                    telemetry.log("INFO", message, provider=provider.name, model=provider.model)
                break
        self.next_failback_check = time.monotonic() + FAILBACK_INTERVAL if self.active_index else None

    def run_task(self, execute_fn, progress, stop, cleanup_fn=None):
        if self.providers is None:
            if self.route == "ollama":
                model = self.settings.get("ollamaModel") or DEFAULT_OLLAMA_MODEL
                workers = max(1, min(2, int(self.settings.get("ollamaWorkers", 1))))
                provider, _ = ollama_provider(model, workers=workers)
                self.providers = [provider]
            else:
                self.providers = list(eligible_providers(self.root, self.settings, self.config))
            if self.deep_options is not None:
                from pdf_deep_worker import parser_choice

                self.providers = [provider for provider in self.providers if provider.url]
                parser_choice(self.deep_options)
                parse_id = self.deep_options.get("parse_provider", "").strip()
                if parse_id:
                    if self.route == "ollama":
                        raise TranslationIssue(tr("For Ollama, leave the parser provider blank and choose a model with image support."))
                    entries = [entry for entry in self.settings.get("providers", [])
                               if entry.get("id") == parse_id]
                    vision_sources = eligible_providers(self.root, dict(self.settings, providers=entries), self.config)
                    self.deep_vision = next((provider for provider in vision_sources if provider.url), None)
                    if self.deep_vision is None:
                        raise TranslationIssue(tr("Select an enabled OpenAI-compatible provider for page analysis."))
                if not self.providers:
                    raise TranslationIssue(tr("Deep requires an OpenAI-compatible provider and a vision model for page analysis."))
            if self.providers:
                self.active = self.providers[0]
        if self.active is None:
            raise TranslationIssue(tr("No eligible provider. Enable a provider and confirm its pricing in Cloud API settings."))
        if stop.exists():
            return None
        self.check_higher_priorities(stop)
        unattended_started = None
        cooldown_round = 0
        while True:
            has_backup = self._next_fallback_index() is not None
            max_attempts = min(self.retries, 1) if has_backup else self.retries
            for attempt in range(max_attempts + 1):
                provider = self.active
                if stop.exists():
                    return None
                active_source = (provider.name, provider.model)
                if active_source != self.announced_source:
                    if self.completed_sources - {active_source}:
                        emit("notice", message=tr("Saved chapters are unchanged. New chapters will use {0} · {1}.", provider.name, provider.model))
                    self.announced_source = active_source
                if telemetry:
                    telemetry.context = {"provider": provider.name, "model": provider.model,
                                         "chapter_index": progress.get("chapter_index")}
                emit("progress", **progress, provider=provider.name, model=provider.model)
                outcome = execute_fn(provider)
                if outcome is None:
                    return provider
                if cleanup_fn is not None:
                    cleanup_fn()
                if stop.exists() or outcome == STOPPED:
                    return None
                failure = outcome if isinstance(outcome, ApiFailure) else ApiFailure(outcome)
                if failure.kind != "temporary" or attempt >= max_attempts:
                    break
                if has_backup and failure.retry_after is not None and failure.retry_after > 15:
                    break
                raw_delay = RETRY_DELAYS[attempt] + random.uniform(0, 0.75)
                delay = max(min(raw_delay, 3.0) if has_backup else raw_delay, failure.retry_after or 0)
                if delay > 180:
                    break
                if telemetry:
                    telemetry.set_stage("retrying", tr("Retrying the API request"))
                    telemetry.log("WARNING", provider_failure(provider, failure), http_status=failure.status,
                                  retry=attempt + 1, retry_delay=round(delay, 2))
                emit("notice", message=tr("{0} Retrying in {1} seconds ({2}/{3}).", provider_failure(provider, failure), format(delay, '.1f'), attempt + 1, max_attempts))
                until = time.monotonic() + delay
                while time.monotonic() < until:
                    if stop.exists():
                        return None
                    time.sleep(min(0.25, max(0, until - time.monotonic())))
            kind = failure.kind
            can_switch = kind in ("quota", "temporary", "content", "auth", "access", "request")
            index = self._next_fallback_index() if can_switch else None
            if index is None:
                if self.unattended and kind == "temporary":
                    if unattended_started is None:
                        unattended_started = time.monotonic()
                    if time.monotonic() - unattended_started < self.unattended_max_wait:
                        cooldown_round += 1
                        base_wait = min(180, 30 * (2 ** min(cooldown_round - 1, 3)))
                        wait_seconds = min(
                            300.0,
                            max(float(base_wait), float(failure.retry_after or 0)) + random.uniform(0, 5.0),
                        )
                        self.active_index = 0
                        self.active = self.providers[0]
                        self.switches = 0
                        self.next_failback_check = None
                        if telemetry:
                            telemetry.set_stage("retrying", tr("Waiting for the API to recover"))
                            telemetry.log(
                                "WARNING",
                                tr("{0} Retrying in {1} seconds (attempt {2}).", provider_failure(provider, failure), format(wait_seconds, '.0f'), cooldown_round),
                                http_status=failure.status,
                                cooldown_round=cooldown_round,
                                retry_delay=round(wait_seconds, 2),
                            )
                        emit(
                            "notice",
                            message=tr("API unavailable. Retrying the preferred provider in {0} seconds (attempt {1}).", format(wait_seconds, '.0f'), cooldown_round),
                        )
                        until = time.monotonic() + wait_seconds
                        while time.monotonic() < until:
                            if stop.exists():
                                return None
                            time.sleep(min(0.25, max(0, until - time.monotonic())))
                        continue
                raise TranslationIssue(provider_failure(provider, outcome))
            self.switches += 1
            self.active_index = index
            self.active = alternative = self.providers[index]
            if self.next_failback_check is None:
                self.next_failback_check = time.monotonic() + FAILBACK_INTERVAL
            reason = {
                "quota": tr("has no quota or credit left"),
                "temporary": tr("is busy or offline"),
                "auth": tr("rejected the API key"),
                "access": tr("denied access"),
                "request": tr("rejected the request or model"),
                "content": tr("returned an invalid reply"),
            }.get(kind, tr("cannot handle this translation"))
            emit("notice", message=tr("{0} {1}. Switching to {2}.", provider.name, reason, alternative.name))

    def run(self, source, output, config, mode, glossaries, progress, stop, *, deep_cache=None):
        def cleanup():
            shutil.rmtree(output)
            output.mkdir()

        def execute(provider):
            options = {} if deep_cache is None else {
                "pdf_engine": "deep", "deep_cache": deep_cache, "parse_provider": self.deep_vision,
            }
            return run_cli(self.root, source, output, config, provider, mode, glossaries, stop, **options)

        return self.run_task(execute, progress, stop, cleanup_fn=cleanup)


def cli_config(raw, settings):
    engine = deepcopy(raw.get("openaicompatible_detail", {}))
    for key in ("openai_compatible_base_url", "openai_compatible_model", "openai_compatible_api_key"):
        engine.pop(key, None)
    engine.setdefault("openai_compatible_timeout", "90")
    translation = deepcopy(raw.get("translation", {}))
    for key in ("output", "glossaries", "qps", "term_qps", "term_pool_max_workers"):
        translation.pop(key, None)
    translation["pool_max_workers"] = settings.get("workers", 4)
    translation["save_auto_extracted_glossary"] = not translation.get("no_auto_extract_glossary", False)
    # Allow short connectors separated by an equation block to reach the
    # translator, while leaving an explicit project override intact.
    translation.setdefault("min_text_length", 3)
    pdf = deepcopy(raw.get("pdf", {}))
    for key in ("no_mono", "no_dual", "pages", "max_pages_per_part"):
        pdf.pop(key, None)
    # Avoid overlapping text layers emitted by BabelDOC's rich-text mode.
    pdf["disable_rich_text_translate"] = True
    # Recalculate inline formula glyph offsets when Vietnamese word order shifts
    # multi-fragment expressions such as \hat{V}_{\varepsilon,\theta}.
    pdf.setdefault("skip_formula_offset_calculation", False)
    return {"translation": translation, "pdf": pdf, "openaicompatible_detail": engine}


def snapshot_glossaries(root, raw):
    names = raw.get("translation", {}).get("glossaries", "glossary.csv")
    if not names or names == "null":
        return []
    return [(Path(name).name, (root / name).read_bytes())
            for name in map(str.strip, names.split(",")) if name]


def split_pdf(doc, path, first, last):
    if first == 1 and last == doc.page_count:
        doc.save(path)
    else:
        with pymupdf.open() as part:
            part.insert_pdf(doc, from_page=first - 1, to_page=last - 1)
            sub_toc = []
            for level, title, page in doc.get_toc():
                if first <= page <= last:
                    rel_page = page - first + 1
                    adj_level = min(level, sub_toc[-1][0] + 1) if sub_toc else 1
                    sub_toc.append([adj_level, title, rel_page])
            if sub_toc:
                part.set_toc(sub_toc)
            part.save(path, garbage=3, deflate=True)


def make_chapter(doc, folder, meta, chapter_info, progress_info, mode, alternating, config, glossaries, session, stop, verify_source):
    first, last = meta["range"]
    t0 = time.monotonic()
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".attempt-", dir=folder.parent) as temp:
        temp = Path(temp)
        source = temp / "book.pdf"
        stage = temp / "result"
        stage.mkdir()
        verify_source()
        emit_stage("preparing")
        split_pdf(doc, source, first, last)
        copies = []
        for index, (_, content) in enumerate(glossaries):
            copy = temp / f"glossary-{index:03}.csv"
            copy.write_bytes(content)
            copies.append(copy)
        if stop.exists():
            return None
        try:
            options = {"deep_cache": folder.parent / ".deep-cache" / folder.name} if "pdf_deep" in config else {}
            provider = session.run(source, stage, config, mode, copies, progress_info, stop, **options)
        except TranslationIssue:
            if (stage / "quality.json").is_file():
                atomic_copy(stage / "quality.json", folder.parent / f"{chapter_info['id']}.quality-failed.json")
            raise
        if provider is None:
            return None
        files = sorted(path.name for path in stage.glob("*.pdf"))
        if not valid_stage_outputs(stage, files, mode, last - first + 1, alternating):
            raise TranslationIssue(FAILURES["local"])
        duration = round(time.monotonic() - t0, 2)
        receipt = dict(
            meta,
            chapter_id=chapter_info["id"],
            chapter_title=chapter_info["title"],
            chapter_index=chapter_info["index"],
            files=files,
            provider=provider.name,
            model=provider.model,
            duration_seconds=duration,
            finished_at=now_iso(),
            glossary={path.name: digest(path) for path in stage.glob("*.glossary.csv")},
            hashes={name: digest(stage / name) for name in files},
        )
        write_receipt(stage / MANIFEST, receipt)
        verify_source()
        if folder.exists():
            folder.rename(folder.with_name(f".invalid-{folder.name}-{uuid4().hex[:8]}"))
        stage.rename(folder)
        return receipt


def build_toc_outline(doc, pages, alternating_dual, page_map=None):
    outline = []
    for level, title, page in doc.get_toc():
        if page_map is not None:
            mapped_orig = page_map.get(page)
            if mapped_orig is None:
                continue
            target_page = mapped_orig
        else:
            if not (0 < page <= pages):
                continue
            target_page = page
        norm_level = min(level, outline[-1][0] + 1) if outline else 1
        mapped_page = (2 * target_page - 1) if (alternating_dual and target_page > 0) else target_page
        outline.append([norm_level, title, mapped_page])
    return outline


def merge_chapters(doc, stage, slug, chapters, mode, alternating, pages, translated_first=False, *, lang_out="vi"):
    from pdf_layout_runtime import restore_citation_links

    names = chapters[0][1]["files"]
    prev_end = 0
    page_map = {}
    out_cursor = 1
    for _, receipt in chapters:
        start, end = receipt["range"]
        if start <= prev_end or end < start or receipt["files"] != names:
            raise TranslationIssue(tr("Chapter ranges or PDF output types do not match. Check the PDF settings."))
        for orig_p in range(start, end + 1):
            page_map[orig_p] = out_cursor
            out_cursor += 1
        prev_end = end
    merged_pages = out_cursor - 1
    if merged_pages < 1:
        raise TranslationIssue(tr("No valid pages to merge."))
    custom_map = None if (merged_pages == pages and prev_end == pages and page_map.get(1) == 1) else page_map

    by_kind = {}
    for name in names:
        if name.endswith(".mono.pdf"):
            by_kind["mono"] = name
        elif name.endswith(".dual.pdf"):
            by_kind["dual"] = name

    final_names = []
    for kind, final_name in full_export_targets(slug, mode, lang_out):
        part_name = by_kind.get(kind)
        if not part_name:
            raise TranslationIssue(tr("A chapter file is missing from the PDF merge."))
        is_alt_dual = alternating and kind == "dual"
        outline = build_toc_outline(doc, pages, is_alt_dual, page_map=custom_map)
        with pymupdf.open() as result:
            for folder, _ in chapters:
                with pymupdf.open(folder / part_name) as part:
                    result.insert_pdf(part)
            restore_citation_links(doc, result, {old - 1: new - 1 for old, new in page_map.items()},
                                   dual=kind == "dual", alternating=alternating,
                                   translated_first=translated_first)
            if outline:
                result.set_toc(outline)
            result.save(stage / final_name, garbage=3, deflate=True)
        final_names.append(final_name)

    if not valid_stage_outputs(stage, final_names, mode, merged_pages, alternating, lang_out=lang_out):
        raise TranslationIssue(tr("The merged PDF is missing pages."))
    return final_names, merged_pages


def chapter_ui_payload(entry, book_dir):
    primary_rel = entry["files"][0] if entry.get("files") else entry.get("file")
    return {
        "index": entry["index"],
        "id": entry["id"],
        "title": entry["title"],
        "startPage": entry["range"][0],
        "endPage": entry["range"][1],
        "pages": entry["pages"],
        "status": entry["status"],
        "durationSeconds": entry.get("duration_seconds"),
        "provider": entry.get("provider") or "",
        "file": str(book_dir / primary_rel) if primary_rel else nil_or_none(),
        "error": entry.get("error"),
    }


def nil_or_none():
    return None


def validate_completed_book(book_dir, slug, metadata, mode, pages, alternating, plan, *, lang_out="vi"):
    completed = read_json(book_dir / MANIFEST)
    mode_record = completed.get("modes", {}).get(mode)
    if not isinstance(mode_record, dict):
        if completed.get("mode") == mode:
            mode_record = completed
        else:
            return None
    if not all(mode_record.get(key) == value for key, value in metadata.items()) or mode_record.get("pages") != pages:
        return None
    files = mode_record.get("files", [])
    hashes = mode_record.get("hashes", {})
    expected_names = [name for _, name in full_export_targets(slug, mode, lang_out)]
    if files != expected_names or not valid_stage_outputs(book_dir, files, mode, pages, alternating, hashes, lang_out=lang_out):
        return None
    for chap in plan:
        for _, rel_path in chapter_export_targets(chap["id"], mode):
            expected = expected_page_count(rel_path, chap["pages"], alternating)
            if pdf_pages(book_dir / rel_path) != expected:
                return None
    return mode_record


def pdf_edition_dir(output, slug, metadata, mode):
    if metadata.get("pdf_engine") == "deep":
        edition = identity([metadata["sha256"], metadata["profile"]])[:12]
        return output / f"{slug} [deep-{edition}]"
    directory = output / slug
    receipt = read_json(directory / MANIFEST)
    progress = read_json(directory / PROGRESS_FILE)
    modes = receipt.get("modes", {})
    records = [receipt, progress, *(modes.values() if isinstance(modes, dict) else ())]
    for old in records:
        if not isinstance(old, dict) or old.get("mode") not in MODES:
            continue
        if not MODES[old["mode"]] & MODES[mode]:
            continue
        if any(old.get(k) != metadata[k] for k in ("sha256", "profile")):
            edition = identity([metadata["sha256"], metadata["profile"], mode])[:12]
            return output / f"{slug} [{edition}]"
    return directory


def epub_export_targets(slug, mode, lang_out="vi"):
    targets = []
    if mode in ("dual", "both"):
        targets.append(("dual", f"{slug}-dual.epub"))
    if mode in ("mono", "both"):
        targets.append(("mono", f"{slug}-{target_code(lang_out)}.epub"))
    return targets


def validate_completed_epub(book_dir, slug, metadata, mode, chapters_count, *, lang_out="vi"):
    from epub_worker import valid_epub_file

    completed = read_json(book_dir / MANIFEST)
    mode_record = completed.get("modes", {}).get(mode)
    if not isinstance(mode_record, dict):
        if completed.get("mode") == mode:
            mode_record = completed
        else:
            return None
    if (mode_record.get("sha256") != metadata["sha256"]
            or mode_record.get("profile") != metadata["profile"]
            or mode_record.get("chapters_count") != chapters_count):
        return None
    expected_names = [name for _, name in epub_export_targets(slug, mode, lang_out)]
    files = mode_record.get("files", [])
    hashes = mode_record.get("hashes", {})
    if files != expected_names:
        return None
    for name in files:
        fpath = book_dir / name
        if not valid_epub_file(fpath) or digest(fpath) != hashes.get(name):
            return None
    return mode_record


def _read_skip_tokens(stop, skip_chapters):
    tokens = {item.strip() for item in (skip_chapters or ()) if item and item.strip()}
    skip_file = Path(f"{stop}.skip")
    if skip_file.is_file():
        with suppress(OSError):
            for line in skip_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                tok = line.strip()
                if tok:
                    tokens.add(tok)
    if stop.exists():
        with suppress(OSError):
            raw = stop.read_bytes()
            if raw.startswith(b"skip:"):
                tok = raw[5:].decode("utf-8", errors="ignore").strip()
                if tok:
                    tokens.add(tok)
    return tokens


def archive_book_qa(book_dir, mode):
    legacy = book_dir / f"quality-{mode}.json"
    if legacy.is_file():
        work = book_dir / ".work"
        work.mkdir(exist_ok=True)
        with suppress(FileNotFoundError):
            legacy.replace(work / legacy.name)


def write_book_qa(book_dir, mode, report):
    archive_book_qa(book_dir, mode)
    write_receipt(book_dir / ".work" / f"quality-{mode}.json", report)


def pdf_review_summary(report):
    """Expose actionable page numbers without copying document text into the queue."""
    pages = report.get("pages", [])
    retained = [p["page"] for p in pages if any(
        action["action"].startswith("retain_source") for action in p.get("actions", []))]
    result = {"pages_to_review": report.get("pages_to_review", []), "source_retained_pages": retained}
    # Fast may keep a short label, number or sentence that the full-page
    # language check cannot locate. Segment IDs are local to one request.
    unresolved = report.get("unresolved_segments")
    if unresolved is None:
        unresolved = len({r["source_sha256"] for r in report.get("segments", [])
                          if r.get("kind") == "result" and r.get("status") == "unresolved"
                          and "segment_id" in r and r.get("source_sha256")})
    if unresolved:
        result["unresolved_segments"] = unresolved
    return result


def translate_epub(root, source, mode, settings, stop, preview=False, route="cloud",
                   lang_in=None, lang_out=None, chapters_spec=None, skip_chapters=None, qa_pass=None):
    from epub_worker import inspect_epub, translate_epub_with_library, valid_epub_file

    if mode not in MODES or not source.is_file():
        raise TranslationIssue(tr("Could not read the EPUB. Choose a valid file."))
    all_chapters = inspect_epub(source)
    if not all_chapters:
        raise TranslationIssue(tr("No readable EPUB chapters found. The book may be protected."))

    output = root / "output"
    selected_indices = None
    norm_chapters_spec = None
    if preview:
        output = output / "thu-5-trang"
        plan = all_chapters[:1]
    elif chapters_spec:
        picked = parse_chapter_selection(chapters_spec, len(all_chapters))
        selected_indices = set(picked)
        norm_chapters_spec = ",".join(map(str, picked))
        plan = [c for c in all_chapters if c["index"] in selected_indices]
    else:
        plan = all_chapters
    output.mkdir(parents=True, exist_ok=True)
    total_chaps = len(plan)

    raw = tomllib.loads((root / "config.toml").read_text(encoding="utf-8"))
    effective_lang_in, effective_lang_out = document_languages(raw.get("translation", {}), lang_in, lang_out)
    glossaries = snapshot_glossaries(root, raw) if effective_lang_out == "vi" else []
    source_stat = source.stat()
    source_hash = digest(source)

    def verify_source():
        info = source.stat()
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
            source_stat.st_dev, source_stat.st_ino, source_stat.st_size,
            source_stat.st_mtime_ns, source_stat.st_ctime_ns,
        ):
            raise TranslationIssue(tr("The EPUB changed during translation. Select the original again and restart."))

    verify_source()
    profile_parts = [
        "epub-translator-v4-quality",
        effective_lang_in,
        effective_lang_out,
        [(name, sha256(content).hexdigest()) for name, content in glossaries],
    ]
    if norm_chapters_spec:
        profile_parts.append({"chapters": norm_chapters_spec})
    base_profile = identity(profile_parts)
    profile_hash = identity([base_profile, qa_pass]) if qa_pass else base_profile
    metadata = {"sha256": source_hash, "mode": mode, "profile": profile_hash}
    slug = book_slug(source)
    # Keep the original English-to-Vietnamese directory for existing checkpoints.
    # Other language pairs need their own bilingual files and progress records.
    edition = slug if (effective_lang_in, effective_lang_out) == ("en", "vi") else (
        f"{slug} [{effective_lang_in}-{effective_lang_out}]")
    book_dir = output / f"{slug} [qa-{profile_hash[:12]}]" if qa_pass else output / edition
    book_dir.mkdir(parents=True, exist_ok=True)
    cache_tag = f"epub-cache-{source_hash[:16]}-{base_profile[:12]}"
    cache_dir = (root / "output" / ".epub-cache" / cache_tag)
    cache_dir.mkdir(parents=True, exist_ok=True)
    for legacy_cache in (
        book_dir / ".work" / cache_tag,
        root / "output" / "thu-5-trang" / slug / ".work" / cache_tag,
        root / "output" / slug / ".work" / cache_tag,
    ):
        if legacy_cache.is_dir():
            for cached_entry in legacy_cache.iterdir():
                if cached_entry.is_file():
                    dest_entry = cache_dir / cached_entry.name
                    if not dest_entry.exists():
                        with suppress(OSError):
                            shutil.copy2(cached_entry, dest_entry)

    reused_book = validate_completed_epub(book_dir, slug, metadata, mode, total_chaps,
                                         lang_out=effective_lang_out)
    if reused_book is not None:
        verify_source()
        archive_book_qa(book_dir, mode)
        progress_existing = read_json(book_dir / PROGRESS_FILE)
        if progress_existing.get("sha256") == source_hash and progress_existing.get("mode") == mode:
            ui_chaps = [chapter_ui_payload(item, book_dir) for item in progress_existing.get("chapters", [])]
        else:
            ui_chaps = []
        if ui_chaps:
            emit("plan", total=total_chaps, chapters_total=total_chaps, chapters_done=total_chaps,
                 book_dir=str(book_dir), chapters=ui_chaps)
        emit("done", done=total_chaps, total=total_chaps, chapters_done=total_chaps, chapters_total=total_chaps,
             path=str(book_dir), merged_files=reused_book["files"],
             primary_file=str(book_dir / reused_book["files"][0]), reused=True)
        return

    prev_progress = read_json(book_dir / PROGRESS_FILE)
    prev_by_id = {}
    if all(prev_progress.get(key) == value for key, value in metadata.items()):
        prev_by_id = {item["id"]: item for item in prev_progress.get("chapters", []) if isinstance(item, dict) and "id" in item}

    chapter_states = []
    cum_thresholds = []
    running_sum = 0
    for chap in plan:
        old = prev_by_id.get(chap["id"], {})
        prev_status = old.get("status", "pending")
        if prev_status == "running":
            prev_status = "pending"
        segs = max(1, int(chap.get("segments", 1)))
        running_sum += segs
        cum_thresholds.append(running_sum)
        chapter_states.append({
            "index": chap["index"],
            "id": chap["id"],
            "title": chap["title"],
            "archive_path": chap["archive_path"],
            "segments": segs,
            "range": chap["range"],
            "pages": 1,
            "status": prev_status if prev_status in ("pending", "done", "failed") else "pending",
            "duration_seconds": old.get("duration_seconds"),
            "started_at": old.get("started_at"),
            "finished_at": old.get("finished_at"),
            "provider": old.get("provider"),
            "model": old.get("model"),
            "file": old.get("file"),
            "files": old.get("files", []),
            "error": old.get("error"),
        })

    def save_progress(book_status, merged_files=None, fraction_val=None):
        done_chaps = sum(1 for item in chapter_states if item["status"] == "done")
        payload = {
            "format": "epub",
            "engine": "epub-translator",
            "book": slug,
            "source": source.name,
            "source_path": str(source),
            "sha256": source_hash,
            "mode": mode,
            "profile": profile_hash,
            "preview": preview,
            "total_pages": total_chaps,
            "done_pages": done_chaps,
            "total_chapters": total_chaps,
            "done_chapters": done_chaps,
            "fraction": round(fraction_val, 4) if fraction_val is not None else (done_chaps / max(1, total_chaps)),
            "status": book_status,
            "merged_files": merged_files or [],
            "updated_at": now_iso(),
            "chapters": chapter_states,
        }
        write_receipt(book_dir / PROGRESS_FILE, payload)
        return done_chaps

    done_chaps = save_progress("running", fraction_val=0.0)
    emit("plan", total=total_chaps, chapters_total=total_chaps, chapters_done=done_chaps,
         book_dir=str(book_dir), chapters=[chapter_ui_payload(c, book_dir) for c in chapter_states])

    session = ProviderSession(root, settings, raw, route)
    targets = epub_export_targets(slug, mode, effective_lang_out)
    target_names = [name for _, name in targets]
    primary_name = target_names[0]
    exported_files = []
    last_emit_clock = 0.0
    chap_clock = time.monotonic()

    for pass_idx, (kind, out_name) in enumerate(targets):
        is_primary_pass = pass_idx == 0
        final_epub = book_dir / out_name
        stage_epub = book_dir / f".building-{out_name}"
        stage_epub.unlink(missing_ok=True)
        chap_clock = time.monotonic()

        if is_primary_pass and chapter_states:
            first_pending = next((c for c in chapter_states if c["status"] != "done"), None)
            if first_pending is not None:
                first_pending.update(status="running", started_at=now_iso(), error=None)
                done_chaps = save_progress("running")
                emit("chapter", chapter_index=first_pending["index"], status="running",
                     chapters_done=done_chaps, chapters_total=total_chaps,
                     chapter=chapter_ui_payload(first_pending, book_dir))

        def handle_live_progress(frac: float, seg_done: int, seg_total: int):
            nonlocal last_emit_clock
            if telemetry and telemetry.stage != "translating":
                emit_stage("translating")
            if not is_primary_pass:
                return
            now_t = time.monotonic()
            prov = session.active
            if now_t - last_emit_clock >= 0.35 or seg_done >= seg_total:
                last_emit_clock = now_t
                dc = sum(1 for c in chapter_states if c["status"] == "done")
                cur_idx = min(total_chaps, dc + 1)
                cur_title = chapter_states[cur_idx - 1]["title"] if chapter_states else ""
                emit(
                    "progress",
                    done=dc,
                    total=total_chaps,
                    through=cur_idx,
                    chapter_index=cur_idx,
                    chapter_title=cur_title,
                    chapters_done=dc,
                    chapters_total=total_chaps,
                    segment_done=seg_done,
                    segment_total=seg_total,
                    fraction=round(frac, 4),
                    provider=prov.name if prov else "",
                    model=prov.model if prov else "",
                )

        def handle_chapter_skipped(chap_idx: int, cid: str):
            nonlocal chap_clock
            chap_clock = time.monotonic()
            if not is_primary_pass:
                return
            pos = next((i for i, item in enumerate(chapter_states) if item["id"] == cid or item["index"] == chap_idx), None)
            if pos is None:
                return
            st = chapter_states[pos]
            st.update(status="skipped", finished_at=now_iso(), duration_seconds=None, error=None)
            dc = save_progress("running")
            emit("chapter", chapter_index=st["index"], status="skipped",
                 chapters_done=dc, chapters_total=total_chaps,
                 chapter=chapter_ui_payload(st, book_dir))
            if pos + 1 < len(chapter_states) and not stop.exists():
                nxt = chapter_states[pos + 1]
                if nxt["status"] == "pending":
                    nxt.update(status="running", started_at=now_iso(), error=None)
                    dc = save_progress("running")
                    emit("chapter", chapter_index=nxt["index"], status="running",
                         chapters_done=dc, chapters_total=total_chaps,
                         chapter=chapter_ui_payload(nxt, book_dir))

        def handle_chapter_done(chap_idx: int, reported_rel: str, chap_reused: bool, provenance: dict | None):
            nonlocal chap_clock
            now_t = time.monotonic()
            dur = round(now_t - chap_clock, 2)
            chap_clock = now_t
            if telemetry:
                telemetry.context["chapter_index"] = chap_idx
                telemetry.log("INFO", tr("Chapter progress saved"), duration_ms=round(dur * 1000))
            prov = session.active
            provider_name = (provenance or {}).get("provider", prov.name if prov else "")
            model = (provenance or {}).get("model", prov.model if prov else "")
            if provenance and prov and (provider_name, model) != (prov.name, prov.model):
                saved_source = (provider_name, model)
                if saved_source not in session.completed_sources:
                    session.completed_sources.add(saved_source)
                    emit("notice", message=tr("Saved chapters keep {0} · {1}. New chapters will use {2} · {3}.", provider_name, model, prov.name, prov.model))

            pos = next((i for i, item in enumerate(chapter_states) if item["index"] == chap_idx), None)
            if pos is None:
                return
            st = chapter_states[pos]
            chap_rel = reported_rel if (book_dir / reported_rel).is_file() else primary_name
            if not is_primary_pass:
                existing_files = list(st.get("files") or [])
                if chap_rel not in existing_files:
                    existing_files.append(chap_rel)
                st["files"] = existing_files
                return

            st.update(
                status="done",
                duration_seconds=dur,
                finished_at=now_iso(),
                provider=provider_name,
                model=model,
                file=chap_rel,
                files=[chap_rel],
                error=None,
            )
            dc = save_progress("running", merged_files=[primary_name])
            emit(
                "checkpoint",
                done=dc,
                total=total_chaps,
                chapter_index=st["index"],
                chapters_done=dc,
                chapters_total=total_chaps,
                chapter=chapter_ui_payload(st, book_dir),
                primary_file=str(book_dir / primary_name),
                provider=st["provider"],
                model=st["model"],
                duration_seconds=dur,
                reused=chap_reused,
            )
            if pos + 1 < len(chapter_states) and not stop.exists():
                nxt = chapter_states[pos + 1]
                if nxt["status"] == "pending":
                    nxt.update(status="running", started_at=now_iso(), error=None)
                    dc = save_progress("running", merged_files=[primary_name])
                    emit("chapter", chapter_index=nxt["index"], status="running",
                         chapters_done=dc, chapters_total=total_chaps,
                         chapter=chapter_ui_payload(nxt, book_dir))

        paused_flag = False
        static_epub_skips = {s.strip() for s in (skip_chapters or ()) if s and s.strip()}
        static_epub_skips.update(st["id"] for st in chapter_states if st["status"] == "skipped")

        def execute_pass(provider):
            nonlocal paused_flag
            stage_epub.unlink(missing_ok=True)
            emit_stage("analyzing_layout")
            outcome = translate_epub_with_library(
                source_epub=source,
                target_epub=stage_epub,
                mode=kind,
                provider=provider,
                glossary_blobs=glossaries,
                cache_dir=cache_dir,
                stop_path=stop,
                progressive_target=final_epub if is_primary_pass else None,
                chapters_dir=book_dir / "chapters",
                max_chapters=(1 if preview else None),
                selected_chapters=selected_indices,
                checkpoint_scope=profile_hash[:12] if qa_pass else None,
                skip_chapter_ids=static_epub_skips,
                skip_file=Path(f"{stop}.skip"),
                lang_in=effective_lang_in,
                lang_out=effective_lang_out,
                on_progress=handle_live_progress,
                on_chapter_done=handle_chapter_done,
                on_chapter_skipped=handle_chapter_skipped,
                on_event=(lambda event, **fields: telemetry.handle({"event": event, **fields})) if telemetry else None,
            )
            if outcome == "paused":
                paused_flag = True
                return None
            return outcome

        init_progress = {
            "done": sum(1 for c in chapter_states if c["status"] == "done"),
            "total": total_chaps,
            "through": min(total_chaps, sum(1 for c in chapter_states if c["status"] == "done") + 1),
            "chapter_index": min(total_chaps, sum(1 for c in chapter_states if c["status"] == "done") + 1),
            "chapter_title": chapter_states[0]["title"] if chapter_states else "",
            "chapters_done": sum(1 for c in chapter_states if c["status"] == "done"),
            "chapters_total": total_chaps,
        }

        try:
            provider = session.run_task(execute_pass, init_progress, stop)
        except TranslationIssue as err:
            for st in chapter_states:
                if st["status"] == "running":
                    st.update(status="failed", finished_at=now_iso(), error=str(err))
                    dc = save_progress("failed")
                    emit("chapter", chapter_index=st["index"], status="failed",
                         chapters_done=dc, chapters_total=total_chaps,
                         chapter=chapter_ui_payload(st, book_dir))
                    break
            stage_epub.unlink(missing_ok=True)
            raise

        if paused_flag or provider is None:
            stage_epub.unlink(missing_ok=True)
            for st in chapter_states:
                if st["status"] == "running":
                    st.update(status="pending", duration_seconds=None)
            dc = save_progress(stop_event(stop))
            emit(stop_event(stop), done=dc, total=total_chaps, chapters_done=dc,
                 chapters_total=total_chaps, path=str(book_dir))
            return

        if not any(st["status"] == "done" for st in chapter_states):
            stage_epub.unlink(missing_ok=True)
            dc = save_progress("cancelled")
            emit("cancelled", done=dc, total=total_chaps, chapters_done=dc,
                 chapters_total=total_chaps, path=str(book_dir))
            return

        verify_source()
        if not valid_epub_file(stage_epub):
            stage_epub.unlink(missing_ok=True)
            raise TranslationIssue(tr("Invalid translated EPUB."))
        with stage_epub.open("rb") as stream:
            os.fsync(stream.fileno())
        stage_epub.replace(final_epub)
        exported_files.append(out_name)

    verify_source()
    if digest(source) != source_hash:
        raise TranslationIssue(tr("The EPUB changed during translation. Select the original again and restart."))

    for st in chapter_states:
        if st["status"] == "skipped":
            continue
        if not st.get("file") or not (book_dir / st["file"]).is_file():
            st["file"] = exported_files[0]
            st["files"] = exported_files
        if st["status"] != "done":
            st["status"] = "done"

    from translation_quality import epub_output_report

    representative = dict(targets).get("mono", exported_files[0])
    selected_paths = [st["archive_path"] for st in chapter_states if st["status"] == "done"]
    epub_qa = epub_output_report(source, book_dir / representative, selected_paths,
                                 "mono" if mode != "dual" else "dual",
                                 effective_lang_in, effective_lang_out)
    write_book_qa(book_dir, mode, epub_qa)

    existing_manifest = read_json(book_dir / MANIFEST)
    modes_map = existing_manifest.get("modes", {}) if existing_manifest.get("sha256") == source_hash else {}
    mode_entry = dict(
        metadata,
        format="epub",
        engine="epub-translator",
        source=source.name,
        chapters_count=total_chaps,
        preview=preview,
        files=exported_files,
        hashes={name: digest(book_dir / name) for name in exported_files},
        batches=[
            {
                "id": st["id"],
                "title": st["title"],
                "archive_path": st["archive_path"],
                "provider": st.get("provider") or "",
                "model": st.get("model") or "",
                "duration_seconds": st.get("duration_seconds") or 0.0,
            }
            for st in chapter_states
        ],
    )
    modes_map[mode] = mode_entry
    write_receipt(book_dir / MANIFEST, dict(mode_entry, modes=modes_map))
    save_progress("done", merged_files=exported_files, fraction_val=1.0)
    emit(
        "done",
        done=total_chaps,
        total=total_chaps,
        chapters_done=total_chaps,
        chapters_total=total_chaps,
        path=str(book_dir),
        merged_files=exported_files,
        primary_file=str(book_dir / exported_files[0]),
        reused=False,
    )


def translate(root, source, mode, settings, stop, preview=False, route="cloud",
              lang_in=None, lang_out=None, pages_spec=None, chapters_spec=None, skip_chapters=None, qa_pass=None,
              pdf_engine="fast"):
    if source.suffix.lower() == ".epub":
        translate_epub(root, source, mode, settings, stop, preview=preview, route=route,
                       lang_in=lang_in, lang_out=lang_out, chapters_spec=chapters_spec, skip_chapters=skip_chapters, qa_pass=qa_pass)
        return
    if mode not in MODES or (total_pdf_pages := pdf_pages(source)) < 1:
        raise TranslationIssue(tr("Could not read the PDF. Choose a complete file without a password."))
    if route == "ollama" and sys.platform != "darwin":
        raise TranslationIssue(tr("Local PDF translation requires macOS. Use the cloud route on Linux or WSL2."))
    output = root / "output"
    raw = tomllib.loads((root / "config.toml").read_text(encoding="utf-8"))
    config = cli_config(raw, settings)
    if pdf_engine == "deep":
        from pdf_deep_render import RENDER_STYLE_ID
        from pdf_deep_worker import RENDER_VERSION

        config["pdf_deep"] = dict(raw.get("pdf_deep", {}))
        config["pdf_deep"].pop("default_engine", None)
    eff_lang_in, eff_lang_out = document_languages(config["translation"], lang_in, lang_out)
    config["translation"].update(lang_in=eff_lang_in, lang_out=eff_lang_out)
    raw_lang_out = str(raw.get("translation", {}).get("lang_out", "vi")).strip().lower()
    if eff_lang_out == "vi":
        config["translation"].setdefault("primary_font_family", "serif")
    elif raw_lang_out == "vi" and config["translation"].get("primary_font_family") == "serif":
        config["translation"].pop("primary_font_family", None)
    glossaries = snapshot_glossaries(root, raw) if eff_lang_out == "vi" else []
    alternating = config["pdf"].get("use_alternating_pages_dual", False)
    profile = deepcopy(config)
    profile.pop("pdf_deep", None)
    profile["translation"].pop("pool_max_workers", None)
    profile["translation"].pop("ignore_cache", None)
    source_stat = source.stat()
    source_hash = digest(source)

    def verify_source():
        info = source.stat()
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
            source_stat.st_dev, source_stat.st_ino, source_stat.st_size,
            source_stat.st_mtime_ns, source_stat.st_ctime_ns,
        ):
            raise TranslationIssue(tr("The PDF changed during translation. Select the original again and restart."))

    verify_source()
    with pymupdf.open(source) as doc:
        ranges = None
        norm_pages_spec = None
        if preview:
            output = output / "thu-5-trang"
            pages = min(total_pdf_pages, 5)
        elif pages_spec:
            ranges = parse_page_ranges(pages_spec, total_pdf_pages)
            norm_pages_spec = ",".join(f"{a}-{b}" if a != b else str(a) for a, b in ranges)
            pages = sum(b - a + 1 for a, b in ranges)
        else:
            pages = total_pdf_pages
        output.mkdir(parents=True, exist_ok=True)

        profile_parts = [6, profile, [(name, sha256(content).hexdigest()) for name, content in glossaries]]
        if pdf_engine == "deep":
            profile_parts.append({"pdf_engine": pdf_engine, "options": config["pdf_deep"]})
        else:
            from pdf2zh_worker import FORMULA_SCHEMA, VI_PROMPT_VERSION

            profile_parts.append({"formula_schema": FORMULA_SCHEMA})
            if eff_lang_out == "vi":
                profile_parts.append({"vi_prompt": VI_PROMPT_VERSION})
        if norm_pages_spec:
            profile_parts.append({"pages": norm_pages_spec})
        if qa_pass:
            profile_parts.append({"qa_pass": qa_pass})
        profile_hash = identity(profile_parts)
        metadata = {"sha256": source_hash, "mode": mode, "profile": profile_hash}
        if pdf_engine == "deep":
            metadata["pdf_engine"] = pdf_engine
            # Invalidate rendered outputs while keeping the edition's OCR and translation cache paths.
            metadata.update(render_version=RENDER_VERSION, render_style=RENDER_STYLE_ID)
        slug = book_slug(source)
        book_dir = (output / f"{slug} [qa-{profile_hash[:12]}]" if qa_pass else
                    pdf_edition_dir(output, slug, metadata, mode))
        chapters_dir = book_dir / "chapters"
        chapters_dir.mkdir(parents=True, exist_ok=True)
        work = book_dir / ".work" / f"{source_hash[:16]}-{mode}-{profile_hash[:12]}"
        work.mkdir(parents=True, exist_ok=True)

        plan_file = work / "plan.json"
        saved_plan = read_json(plan_file)
        chunk_size = max(1, min(DEFAULT_CHUNK_PAGES, int(saved_plan.get("batch_size", settings.get("batchPages", DEFAULT_CHUNK_PAGES)))))

        plan = saved_plan.get("chapters")
        if not isinstance(plan, list) or not plan:
            if ranges is not None:
                plan = build_chapter_plan_for_ranges(doc, ranges, chunk_size=chunk_size, max_chapter_pages=MAX_TOC_CHAPTER_PAGES)
            else:
                plan = build_chapter_plan(doc, pages, chunk_size=chunk_size, max_chapter_pages=MAX_TOC_CHAPTER_PAGES)
            write_receipt(plan_file, {"batch_size": chunk_size, "chapters": plan})

        reused_book = validate_completed_book(book_dir, slug, metadata, mode, pages, alternating, plan,
                                             lang_out=eff_lang_out)
        if reused_book is not None:
            verify_source()
            archive_book_qa(book_dir, mode)
            progress_existing = read_json(book_dir / PROGRESS_FILE)
            details = {item["id"]: item for item in reused_book.get("batches", [])}
            if all(progress_existing.get(k) == v for k, v in metadata.items()):
                details.update({item["id"]: item for item in progress_existing.get("chapters", [])})
            ui_chaps = [chapter_ui_payload(
                dict(chap, **{k: details.get(chap["id"], {}).get(k) for k in ("provider", "duration_seconds")},
                     status="done", files=[name for _, name in chapter_export_targets(chap["id"], mode)]),
                book_dir,
            ) for chap in plan]
            emit("plan", total=pages, chapters_total=len(plan), chapters_done=len(plan),
                 book_dir=str(book_dir), chapters=ui_chaps)
            emit("done", done=pages, total=pages, chapters_done=len(plan), chapters_total=len(plan),
                 path=str(book_dir), merged_files=reused_book["files"],
                 primary_file=str(book_dir / reused_book["files"][0]), reused=True,
                 **pdf_review_summary(read_json(book_dir / ".work" / f"quality-{mode}.json")))
            return

        prev_progress = read_json(book_dir / PROGRESS_FILE)
        prev_by_id = {}
        if all(prev_progress.get(k) == v for k, v in metadata.items()):
            prev_by_id = {item["id"]: item for item in prev_progress.get("chapters", []) if isinstance(item, dict) and "id" in item}

        chapter_states = []
        for chap in plan:
            old = prev_by_id.get(chap["id"], {})
            prev_status = old.get("status", "pending")
            if prev_status == "running":
                prev_status = "pending"
            chapter_states.append({
                "index": chap["index"],
                "id": chap["id"],
                "title": chap["title"],
                "range": chap["range"],
                "pages": chap["pages"],
                "status": prev_status if prev_status in ("pending", "done", "failed", "skipped") else "pending",
                "duration_seconds": old.get("duration_seconds"),
                "started_at": old.get("started_at"),
                "finished_at": old.get("finished_at"),
                "provider": old.get("provider"),
                "model": old.get("model"),
                "file": old.get("file"),
                "files": old.get("files", []),
                "error": old.get("error"),
            })

        def save_progress(book_status, merged_files=None):
            done_chaps = sum(1 for item in chapter_states if item["status"] == "done")
            done_pgs = sum(item["pages"] for item in chapter_states if item["status"] == "done")
            payload = {
                **metadata,
                "book": slug,
                "source": source.name,
                "source_path": str(source),
                "preview": preview,
                "total_pages": pages,
                "done_pages": done_pgs,
                "total_chapters": len(plan),
                "done_chapters": done_chaps,
                "status": book_status,
                "merged_files": merged_files or [],
                "updated_at": now_iso(),
                "chapters": chapter_states,
            }
            write_receipt(book_dir / PROGRESS_FILE, payload)
            return done_chaps, done_pgs

        done_chaps, _ = save_progress("running")
        emit("plan", total=pages, chapters_total=len(plan), chapters_done=done_chaps,
             book_dir=str(book_dir), chapters=[chapter_ui_payload(c, book_dir) for c in chapter_states])

        session = ProviderSession(root, settings, raw, route, deep_options=config.get("pdf_deep"))
        completed_chapters = []
        shared = list(glossaries)
        skipped_ids = _read_skip_tokens(stop, skip_chapters)

        for idx, chap in enumerate(plan):
            state = chapter_states[idx]
            skipped_ids |= _read_skip_tokens(stop, None)
            if chap["id"] in skipped_ids:
                if stop.exists() and stop_event(stop) == "skip":
                    stop.unlink(missing_ok=True)
                state.update(status="skipped", duration_seconds=None, error=None)
                done_chaps, _ = save_progress("running")
                emit("chapter", chapter_index=chap["index"], status="skipped",
                     chapters_done=done_chaps, chapters_total=len(plan),
                     chapter=chapter_ui_payload(state, book_dir))
                continue
            first, last = chap["range"]
            folder = work / chap["id"]
            meta = dict(
                metadata,
                range=[first, last],
                glossary_input=identity([sha256(content).hexdigest() for _, content in shared]),
            )
            if preview:
                meta["target_pages"] = pages
            receipt = validate_receipt(folder, meta, mode, last - first + 1, alternating)
            reused = receipt is not None
            if reused:
                exported = export_chapter_files(folder, receipt["files"], book_dir, chap["id"], mode, chap["pages"], alternating)
                session.completed_sources.add((receipt["provider"], receipt["model"]))
                state.update(
                    status="done",
                    duration_seconds=receipt.get("duration_seconds", state.get("duration_seconds") or 0.0),
                    finished_at=receipt.get("finished_at") or state.get("finished_at") or now_iso(),
                    provider=receipt["provider"],
                    model=receipt["model"],
                    file=exported[0],
                    files=exported,
                    error=None,
                )
            else:
                if stop.exists():
                    kind_stop = stop_event(stop)
                    if kind_stop == "skip":
                        skipped_ids |= _read_skip_tokens(stop, None)
                        stop.unlink(missing_ok=True)
                        if chap["id"] in skipped_ids:
                            state.update(status="skipped", duration_seconds=None, error=None)
                            done_chaps, _ = save_progress("running")
                            emit("chapter", chapter_index=chap["index"], status="skipped",
                                 chapters_done=done_chaps, chapters_total=len(plan),
                                 chapter=chapter_ui_payload(state, book_dir))
                            continue
                    else:
                        done_chaps, done_pgs = save_progress(kind_stop)
                        emit(kind_stop, done=done_pgs, total=pages, chapters_done=done_chaps,
                             chapters_total=len(plan), path=str(book_dir))
                        return
                started_clock = time.monotonic()
                state.update(status="running", started_at=now_iso(), error=None)
                done_chaps, _ = save_progress("running")
                emit("chapter", chapter_index=chap["index"], status="running",
                     chapters_done=done_chaps, chapters_total=len(plan),
                     chapter=chapter_ui_payload(state, book_dir))
                progress_info = {
                    "done": first - 1,
                    "total": pages,
                    "through": last,
                    "chapter_index": chap["index"],
                    "chapter_title": chap["title"],
                    "chapters_done": done_chaps,
                    "chapters_total": len(plan),
                }
                try:
                    receipt = make_chapter(
                        doc, folder, meta, chap, progress_info, mode, alternating,
                        config, shared, session, stop, verify_source,
                    )
                except TranslationIssue as err:
                    state.update(
                        status="failed",
                        duration_seconds=round(time.monotonic() - started_clock, 2),
                        finished_at=now_iso(),
                        error=str(err),
                    )
                    done_chaps, _ = save_progress("failed")
                    emit("chapter", chapter_index=chap["index"], status="failed",
                         chapters_done=done_chaps, chapters_total=len(plan),
                         chapter=chapter_ui_payload(state, book_dir))
                    raise
                if receipt is None:
                    kind_stop = stop_event(stop)
                    if kind_stop == "skip":
                        skipped_ids |= _read_skip_tokens(stop, None)
                        skipped_ids.add(chap["id"])
                        stop.unlink(missing_ok=True)
                        state.update(status="skipped", duration_seconds=None, error=None)
                        done_chaps, _ = save_progress("running")
                        emit("chapter", chapter_index=chap["index"], status="skipped",
                             chapters_done=done_chaps, chapters_total=len(plan),
                             chapter=chapter_ui_payload(state, book_dir))
                        continue
                    state.update(status="pending", duration_seconds=None)
                    done_chaps, done_pgs = save_progress(kind_stop)
                    emit(kind_stop, done=done_pgs, total=pages, chapters_done=done_chaps,
                         chapters_total=len(plan), path=str(book_dir))
                    return
                exported = export_chapter_files(folder, receipt["files"], book_dir, chap["id"], mode, chap["pages"], alternating)
                state.update(
                    status="done",
                    duration_seconds=receipt.get("duration_seconds", 0.0),
                    finished_at=receipt.get("finished_at") or now_iso(),
                    provider=receipt["provider"],
                    model=receipt["model"],
                    file=exported[0],
                    files=exported,
                    error=None,
                )

            for name in sorted(receipt["glossary"]):
                shared.append((name, (folder / name).read_bytes()))
            completed_chapters.append((chap, folder, receipt))
            done_chaps, done_pgs = save_progress("running")
            emit(
                "checkpoint",
                done=done_pgs,
                total=pages,
                chapter_index=chap["index"],
                chapters_done=done_chaps,
                chapters_total=len(plan),
                chapter=chapter_ui_payload(state, book_dir),
                provider=receipt["provider"],
                model=receipt["model"],
                duration_seconds=state["duration_seconds"],
                reused=reused,
            )

        if stop.exists() and stop_event(stop) != "skip":
            done_chaps, done_pgs = save_progress(stop_event(stop))
            emit(stop_event(stop), done=done_pgs, total=pages, chapters_done=done_chaps,
                 chapters_total=len(plan), path=str(book_dir))
            return

        if not completed_chapters:
            done_chaps, done_pgs = save_progress("cancelled")
            emit("cancelled", done=done_pgs, total=pages, chapters_done=done_chaps,
                 chapters_total=len(plan), path=str(book_dir))
            return

        verify_source()
        if digest(source) != source_hash:
            raise TranslationIssue(tr("The PDF changed during translation. Select the original again and restart."))
        emit_stage("rendering")
        with TemporaryDirectory(prefix=".merge-", dir=book_dir) as temp:
            stage = Path(temp) / "result"
            stage.mkdir()
            merge_inputs = [(folder, receipt) for _, folder, receipt in completed_chapters]
            merged_files, merged_pages = merge_chapters(doc, stage, slug, merge_inputs, mode, alternating,
                                                       total_pdf_pages, config["pdf"].get("dual_translate_first", False),
                                                       lang_out=eff_lang_out)
            if digest(source) != source_hash:
                raise TranslationIssue(tr("The PDF changed during merging. Select the original again."))
            for name in merged_files:
                atomic_copy(stage / name, book_dir / name)

            qa_pages = []
            qa_segments = []
            for chapter, folder, _ in completed_chapters:
                start = chapter["range"][0]
                chapter_qa = read_json(folder / "quality.json")
                for item in chapter_qa.get("pages", []):
                    qa_pages.append({**item, "page": start + item["page"] - 1, "chapter_id": chapter["id"]})
                for item in chapter_qa.get("segments", []):
                    qa_segments.append({**item, "chapter_id": chapter["id"]})
            pdf_qa = pdf_translation_coverage(qa_pages, qa_segments)
            if qa_pages:
                from pdf_quality import quality_status

                write_book_qa(book_dir, mode, {
                    "status": quality_status(qa_pages, [r for r in qa_segments if r.get("kind") != "result"]),
                    "pages": qa_pages, "segments": qa_segments, **pdf_qa,
                })

            existing_manifest = read_json(book_dir / MANIFEST)
            modes_map = existing_manifest.get("modes", {}) if existing_manifest.get("sha256") == source_hash else {}
            mode_entry = dict(
                metadata,
                source=source.name,
                pages=merged_pages,
                preview=preview,
                files=merged_files,
                hashes={name: digest(book_dir / name) for name in merged_files},
                batches=[
                    {
                        "id": chap["id"],
                        "title": chap["title"],
                        "range": receipt["range"],
                        "provider": receipt["provider"],
                        "model": receipt["model"],
                        "duration_seconds": receipt.get("duration_seconds", 0.0),
                    }
                    for chap, _, receipt in completed_chapters
                ],
            )
            modes_map[mode] = mode_entry
            full_manifest = dict(mode_entry, modes=modes_map)
            write_receipt(book_dir / MANIFEST, full_manifest)
            done_chaps, done_pgs = save_progress("done", merged_files=merged_files)

    emit(
        "done",
        done=done_pgs,
        total=pages,
        chapters_done=done_chaps,
        chapters_total=len(plan),
        path=str(book_dir),
        merged_files=merged_files,
        primary_file=str(book_dir / merged_files[0]),
        reused=False,
        **pdf_review_summary({"pages": qa_pages, "segments": qa_segments, **pdf_qa}),
    )


def probe_pdf(root, provider):
    # Independent from all user PDFs, settings, glossary entries, and cached translations.
    with TemporaryDirectory(prefix="dich-pdf-probe-") as temporary:
        temp = Path(temporary)
        source = temp / "sample.pdf"
        output = temp / "result"
        output.mkdir()
        with pymupdf.open() as document:
            page = document.new_page()
            box = pymupdf.Rect(55, 110, 530, 200)
            page.insert_textbox(
                box,
                "When {{NODE_ID}} fails, the load balancer routes requests to the "
                "backup server. The test uses the equation E=mc^2.",
                fontsize=12,
            )
            document.save(source)
        glossary = temp / "technical.csv"
        glossary.write_text("source,target,tgt_lng\nload balancer,bộ cân bằng tải,vi\n", encoding="utf-8")
        config = cli_config(
            {
                "translation": {
                    "lang_in": "en",
                    "lang_out": "vi",
                    "no_auto_extract_glossary": True,
                    "ignore_cache": True,
                },
                "pdf": {"skip_scanned_detection": True},
            },
            {"workers": 1},
        )
        config["openaicompatible_detail"]["openai_compatible_timeout"] = (
            "120" if provider.engine == "ollama" else "45"
        )
        outcome = run_cli(root, source, output, config, provider, "mono", [glossary])
        if outcome:
            raise TranslationIssue(provider_failure(provider, outcome))
        files = list(output.glob("*.mono.pdf"))
        if len(files) != 1 or pdf_pages(files[0]) != 1:
            raise TranslationIssue(tr("The test did not produce a valid one-page PDF."))
        with pymupdf.open(files[0]) as document:
            translated = " ".join(document[0].get_text().split())
        normalized = unicodedata.normalize("NFC", translated).casefold()
        compact = re.sub(r"\s+", "", translated)
        if ("bộ cân bằng tải" not in normalized or "máy chủ" not in normalized
                or "{{NODE_ID}}" not in compact or "E=mc^2" not in compact):
            raise TranslationIssue(tr("PDF check failed. Verify the Vietnamese translation, terminology, placeholders and equations."))
        return translated


def offline_assets_ready():
    from babeldoc.assets.assets import generate_all_assets_file_list
    from babeldoc.const import CACHE_FOLDER

    return all((CACHE_FOLDER / folder / item["name"]).is_file()
               for folder, items in generate_all_assets_file_list().items() for item in items)


def stop_ollama_models(requested_model=""):
    loaded, _ = running_ollama_models()
    targets = [requested_model] if requested_model else [name for name in loaded if name in OLLAMA_MODELS]

    cli_bin = ollama_binary()
    stopped = []
    for model in targets:
        ok = False
        if cli_bin:
            proc = subprocess.run(
                [cli_bin, "stop", model],
                capture_output=True,
                text=True,
                timeout=15,
            )
            ok = proc.returncode == 0
        if not ok:
            with suppress(httpx.HTTPError):
                with httpx.Client(timeout=10, trust_env=False) as client:
                    resp = client.post(
                        f"{OLLAMA_HOST}/api/generate",
                        json={"model": model, "keep_alive": 0},
                    )
                    ok = resp.status_code < 400
        if ok:
            stopped.append(model)
    return stopped


def start_ollama_service():
    try:
        status_models()
        return
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        pass
    cli_bin = ollama_binary()
    if not cli_bin:
        raise TranslationIssue(tr("Install Ollama on this Mac first."))
    plist = Path.home() / "Library" / "LaunchAgents" / "local.ollama.serve.plist"
    uid = os.getuid()
    if plist.is_file():
        subprocess.run(["/bin/launchctl", "bootstrap", f"gui/{uid}", str(plist)],
                       capture_output=True, text=True, timeout=10)
        subprocess.run(["/bin/launchctl", "kickstart", f"gui/{uid}/local.ollama.serve"],
                       capture_output=True, text=True, timeout=10)
    else:
        env = dict(os.environ)
        env.setdefault("OLLAMA_HOST", "127.0.0.1:11434")
        env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
        env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
        subprocess.Popen(
            [cli_bin, "serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        try:
            status_models()
            return
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            time.sleep(0.4)
    raise TranslationIssue(tr("Ollama started but has not responded on the local port."))


def manage_sources(root, action, value):
    if action == "ollama-status":
        try:
            models = status_models()
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            emit("ollama-status", connected=False, models=[], verified=[], loaded=[], ram_mb=0)
            return
        checks = read_json(checks_path(root))
        installed = [item for model in OLLAMA_MODELS if (item := ollama_model_entry(model, models))]
        verified = [item["name"] for item in installed if checks.get(item["name"]) ==
                    {"stamp": f"{PROOF_VERSION}:{item['digest']}", "passed": True}]
        loaded, ram_mb = running_ollama_models()
        emit(
            "ollama-status",
            connected=True,
            models=[item["name"] for item in installed],
            verified=verified if verified and offline_assets_ready() else [],
            loaded=loaded,
            ram_mb=ram_mb,
        )
        return
    if action == "ollama-start":
        start_ollama_service()
        emit("management-done", message=tr("Ollama is running."))
        return
    if action == "ollama-stop":
        stopped = stop_ollama_models(value.strip())
        emit("management-done", message=tr("Unloaded {0} from Ollama.", ', '.join(stopped)))
        return
    if action == "prepare-assets":
        from babeldoc.assets.assets import warmup
        warmup()
        emit("management-done", message=tr("PDF resources are ready."))
        return
    if action == "ollama-pull":
        if value not in OLLAMA_MODELS:
            raise TranslationIssue(tr("Select a model in Ollama settings before downloading."))
        try:
            with httpx.Client(timeout=httpx.Timeout(120, connect=4), trust_env=False) as client:
                with client.stream("POST", f"{OLLAMA_HOST}/api/pull", json={"model": value}) as response:
                    response.raise_for_status()
                    for line in response.iter_lines():
                        item = json.loads(line)
                        if item.get("error"):
                            raise TranslationIssue(tr("Ollama could not download the model. Check your connection and free disk space."))
                        total, done = item.get("total"), item.get("completed")
                        if total and done is not None:
                            emit("management-progress", message=tr("Downloading model…"), fraction=done / total)
                        if item.get("status") == "success":
                            emit("management-done", message=tr("Downloaded {0}.", value))
                            return
            raise TranslationIssue(tr("Model download incomplete. Check Ollama and try again."))
        except (httpx.HTTPError, ValueError, KeyError):
            raise TranslationIssue(tr("Download failed. Open Ollama, check the connection and try again.")) from None

    provider, stamp = (ollama_provider(value) if action == "ollama-check" else
                       (preset_provider(value), None))
    fingerprint = f"{PROOF_VERSION}:{stamp}" if stamp else preset_stamp(provider)
    try:
        translated = probe_pdf(root, provider)
    except TranslationIssue:
        check_record(root, value, fingerprint, False)
        raise
    check_record(root, value, fingerprint, True)
    status = tr("Ready for offline use") if action == "ollama-check" else tr("English to Vietnamese verified")
    emit("management-done", message=f"{status}. {translated}")


def inspect_document(file_path: Path):
    if not file_path or not file_path.is_file():
        raise TranslationIssue(tr("Document not found."))
    if file_path.suffix.lower() == ".epub":
        from epub_worker import inspect_epub
        chaps = inspect_epub(file_path)
        if not chaps:
            raise TranslationIssue(tr("Could not read EPUB chapters. The book may be protected."))
        ui_chaps = [
            {
                "index": c["index"],
                "id": c["id"],
                "title": c["title"],
                "startPage": c["range"][0],
                "endPage": c["range"][1],
                "pages": c["pages"],
                "status": "pending",
                "provider": "",
            }
            for c in chaps
        ]
        emit("inspect-doc", format="epub", pages=len(ui_chaps), chapters=ui_chaps, path=str(file_path))
        return
    if (total := pdf_pages(file_path)) < 1:
        raise TranslationIssue(tr("Could not read the PDF. Choose a complete file without a password."))
    with pymupdf.open(file_path) as doc:
        plan = build_chapter_plan(doc, total, chunk_size=DEFAULT_CHUNK_PAGES, max_chapter_pages=MAX_TOC_CHAPTER_PAGES)
    ui_chaps = [
        {
            "index": c["index"],
            "id": c["id"],
            "title": c["title"],
            "startPage": c["range"][0],
            "endPage": c["range"][1],
            "pages": c["pages"],
            "status": "pending",
            "provider": "",
        }
        for c in plan
    ]
    emit("inspect-doc", format="pdf", pages=total, chapters=ui_chaps, path=str(file_path))


def main():
    global telemetry
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--output-mode", choices=MODES)
    parser.add_argument("--pdf-engine", choices=("fast", "deep"), default="fast")
    parser.add_argument("--stop", type=Path)
    parser.add_argument("--task-id", type=UUID)
    parser.add_argument("--ui-owner", type=int)
    parser.add_argument("--route", choices=("cloud", "ollama"), default="cloud")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--list-languages", action="store_true", help="List supported document and interface languages")
    parser.add_argument("--lang-in", default="", metavar="CODE", help="Source language code or auto")
    parser.add_argument("--lang-out", default="", metavar="CODE", help="Target language code, e.g. en, zh, hi, ja, ru")
    parser.add_argument("--pages", default="")
    parser.add_argument("--chapters", default="")
    parser.add_argument("--qa-pass", default="")
    parser.add_argument("--skip-chapters", default="")
    parser.add_argument(
        "--action",
        choices=(
            "check-preset",
            "ollama-status",
            "ollama-start",
            "ollama-stop",
            "ollama-check",
            "ollama-pull",
            "prepare-assets",
            "inspect-doc",
        ),
    )
    parser.add_argument("--value", default="")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    if args.list_languages:
        print("auto\tDetect automatically (source only)")
        for code, name in LANGUAGES.items():
            print(f"{code}\t{name}")
        return 0
    if not args.action and not (args.file and args.output_mode and args.stop):
        parser.error(tr("Specify the input, output mode and stop file for PDF translation."))
    if args.qa_pass and (args.action or args.preview or not args.file or
                         not (args.chapters if args.file.suffix.lower() == ".epub" else args.pages)):
        parser.error("--qa-pass requires --pages for PDF or --chapters for EPUB, with no preview")
    if args.action == "check-preset" and args.value not in FREE_PRESETS:
        parser.error(tr("Invalid test preset."))
    root = args.root.resolve()
    settings = read_json(root / ".app-state" / "settings.json")
    output = root / "output"
    output.mkdir(exist_ok=True)
    logs = root / "logs"
    logs.mkdir(exist_ok=True)
    try:
        if args.action == "inspect-doc":
            target = Path(args.value) if args.value else args.file
            inspect_document(target)
            return 0
        if args.action in ("ollama-status", "ollama-start", "ollama-stop", "ollama-pull"):
            manage_sources(root, args.action, args.value)
            return 0
        with (logs / "batch.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise TranslationIssue(tr("Another translation is running. Wait for it to stop and select Resume.")) from None
            if args.action:
                manage_sources(root, args.action, args.value)
            else:
                telemetry = TaskTelemetry(logs, str(args.task_id or uuid4()))
                telemetry.log("INFO", tr("Starting translation"))
                emit_stage("preparing")
                finished = Event()
                if args.ui_owner:
                    Thread(target=watch_ui_owner, args=(args.ui_owner, args.stop, finished),
                           daemon=True, name="ui-owner").start()
                try:
                    skip_list = [s.strip() for s in args.skip_chapters.split(",") if s.strip()] if args.skip_chapters else None
                    translate(
                        root,
                        args.file,
                        args.output_mode,
                        settings,
                        args.stop,
                        args.preview,
                        args.route,
                        lang_in=(args.lang_in.strip() or None),
                        lang_out=(args.lang_out.strip() or None),
                        pages_spec=(args.pages.strip() or None),
                        chapters_spec=(args.chapters.strip() or None),
                        skip_chapters=skip_list,
                        qa_pass=args.qa_pass.strip() or None,
                        pdf_engine=args.pdf_engine,
                    )
                finally:
                    finished.set()
        return 0
    except TranslationIssue as error:
        emit("error", message=str(error))
    except FileNotFoundError:
        emit("error", message=tr("Source document, configuration or glossary missing. Check the files and try again."))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
        if telemetry:
            telemetry.log("ERROR", tr("Translation stopped at {0} ({1}).", telemetry.stage, type(error).__name__))
        emit("error", message=tr("Could not read or write project data. Check the installation, permissions and disk space."))
    return 1


if __name__ == "__main__":
    sys.exit(main())
