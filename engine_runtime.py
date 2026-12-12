"""Provider diagnostics and admission control shared by the PDF and EPUB workers."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
from pathlib import Path
import re
from threading import Condition
import time

WORKER_EVENT = "DICH_WORKER_EVENT="
STOPPED = "stopped"

CODE_LINE_RE = re.compile(
    r"""^(?:
        (?:>>>|\.\.\.|\$\s+|[\w.-]+@[\w.-]+:[^\n]*\$\s+).*
        |import\s+\w+(?:\.\w+)*(?:\s+as\s+\w+)?(?:,\s*\w+(?:\.\w+)*(?:\s+as\s+\w+)?)*
        |from\s+[\w.]+\s+import\s+\(?[\w*]+(?:\s+as\s+\w+)?(?:,\s*[\w*]+(?:\s+as\s+\w+)?)*,?\)?
        |(?:async\s+)?def\s+\w+\s*\(.*\)\s*(?:->\s*[^:]+)?\s*:\s*(?:\#.*)?
        |class\s+\w+(?:\(.*\))?\s*:\s*(?:\#.*)?
        |(?:if|elif|while)\s+[^\n:]+:\s*
        |return(?:\s+(?:\S+|.*[+*/()[\]{}=].*))?
        |(?:print\s+["'].*|\#\s*(?:include|define)\b.*)
        |(?:pip3?|conda|python3?|npm|git|sudo)\s+
            (?:-\S+.*|\S+\.py(?:\s+.*)?|(?:install|uninstall|create|activate|list|show|run|clone|status)\b.*)
        |(?:[\w.-]+\s*:\s*|Python\s+)?v?\d+(?:\.\d+){2,}(?:[-+\w.]*)?(?:\s+\([^)]*\))?
        |\[GCC\b[^\]]*\](?:\s+on\s+\S+)?
        |[\w.]+\s*\(.*\)\s*;?
        |["'].*["']\.format\(.*\)\s*;?
        |[\w.]+\.__version__
        |[\w.]+\s*(?:==|!=|=>|=(?!=))\s*\S.*
    )$""",
    flags=re.VERBOSE,
)


def is_code_listing(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return bool(lines and len(text.strip()) <= 240 and all(CODE_LINE_RE.fullmatch(line) for line in lines))


class WorkStopped(Exception):
    pass


@dataclass(frozen=True)
class ApiFailure:
    kind: str
    status: int | None = None
    cause: str | None = None
    retry_after: float | None = None

    @classmethod
    def from_error(cls, kind, error):
        response = getattr(error, "response", None)
        if response is not None:
            return cls.from_response(kind, response.status_code, response.headers,
                                     getattr(error, "param", None))
        current = error
        while current is not None:
            if "Timeout" in type(current).__name__:
                return cls(kind, cause="timeout")
            current = current.__cause__
        return cls(kind, cause="network")

    @classmethod
    def from_response(cls, kind, status, headers, param=None):
        cause = {
            400: "invalid_request", 401: "authentication", 402: "quota",
            403: "permissions", 404: "endpoint_or_model", 408: "timeout",
            413: "context_limit", 429: "rate_limit", 502: "upstream",
            503: "unavailable", 504: "upstream_timeout",
        }.get(status, "http")
        # Upstream messages can contain prompts or credentials. Only report recognized field names.
        if status == 400 and param in ("temperature", "reasoning_effort", "response_format", "model",
                                       "max_tokens", "max_completion_tokens", "top_p", "messages"):
            cause = param
        return cls(kind, status, cause, retry_after_seconds(headers.get("retry-after")))


def retry_after_seconds(value):
    if not value:
        return None
    try:
        seconds = float(value)
    except (ValueError, TypeError):
        try:
            when = parsedate_to_datetime(value)
            seconds = (when - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    return max(0, seconds) if math.isfinite(seconds) else None


def worker_event(event, **fields):
    payload = json.dumps({"event": event, **fields}, ensure_ascii=False, separators=(",", ":"))
    os.write(1, f"\n{WORKER_EVENT}{payload}\n".encode())


def usage_fields(response):
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    details = getattr(usage, "prompt_tokens_details", None)
    counts = {
        "input_tokens": getattr(usage, "prompt_tokens", None),
        "output_tokens": getattr(usage, "completion_tokens", None),
        "cached_tokens": getattr(details, "cached_tokens", None),
    }
    if counts["cached_tokens"] is None:
        counts["cached_tokens"] = getattr(usage, "prompt_cache_hit_tokens", None)
    return {k: v for k, v in counts.items() if isinstance(v, int) and v >= 0}


class RequestGate:
    """Limit request starts across translation and glossary, even with separate translators."""

    def __init__(self, stop: Path | None, qps: int, concurrency: int,
                 emit: Callable, abandoned=lambda: False):
        self.stop = stop
        self.interval = 1 / max(1, qps)
        self.limit = max(1, concurrency)
        self.emit = emit
        self.abandoned = abandoned
        self.condition = Condition()
        self.next_start = 0.0
        self.active = 0
        self.failure = None
        self.requests = 0

    def stopped(self):
        return self.abandoned() or (self.stop is not None and self.stop.exists())

    def begin(self, characters):
        with self.condition:
            while True:
                if self.stopped():
                    raise WorkStopped()
                if self.failure is not None:
                    raise WorkStopped()
                now = time.monotonic()
                if self.active < self.limit and now >= self.next_start:
                    self.active += 1
                    self.requests += 1
                    self.next_start = now + self.interval
                    self.emit("request_start", active=self.active, prompt_chars=characters)
                    return now
                self.condition.wait(timeout=min(0.1, max(0.01, self.next_start - now))
                                    if self.active < self.limit else 0.1)

    def end(self, started, *, failure=None, response=None, status=None, retry_delay=None):
        with self.condition:
            self.active -= 1
            if retry_delay is not None:
                self.next_start = max(self.next_start, time.monotonic() + retry_delay)
            elif failure is not None and self.failure is None:
                self.failure = failure
            self.emit(
                "request_end", active=self.active, ok=failure is None,
                duration_ms=round((time.monotonic() - started) * 1000),
                http_status=failure.status if failure else status,
                cause=failure.cause if failure else None,
                **usage_fields(response),
            )
            self.condition.notify_all()


def fault_fields(failure):
    return {k: v for k, v in asdict(failure).items() if v is not None}
