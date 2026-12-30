"""Supported document languages and presentation-only worker messages."""

from functools import lru_cache
import json
import os
from pathlib import Path
import re

LANGUAGES = {
    "en": "English",
    "vi": "Vietnamese",
    "zh": "Simplified Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "ru": "Russian",
    "hi": "Hindi",
    "es": "Spanish",
    "pt": "Portuguese",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "nl": "Dutch",
    "pl": "Polish",
    "uk": "Ukrainian",
    "tr": "Turkish",
    "id": "Indonesian",
    "ms": "Malay",
    "th": "Thai",
    "el": "Greek",
    "sv": "Swedish",
    "da": "Danish",
    "cs": "Czech",
    "ro": "Romanian",
    "hu": "Hungarian"
}
LANGUAGE_NAMES = {code: f"{name} ({code})" for code, name in LANGUAGES.items()}
LANGUAGE_NAMES["auto"] = "the detected source language"


def target_code(value):
    """Validate before using a language code in any file or cache path."""
    if isinstance(value, str) and (code := value.strip().lower()) in LANGUAGES:
        return code
    raise ValueError("Unsupported target language")


def language_pair(source, target):
    source = source.strip().lower() if isinstance(source, str) else ""
    target = target_code(target)
    if source not in LANGUAGE_NAMES or source == target:
        raise ValueError("Invalid source and target combination")
    return source, target


@lru_cache(maxsize=len(LANGUAGES))
def _catalog(code):
    if code == "en" or code not in LANGUAGES:
        return {}
    path = Path(__file__).with_name("locales") / f"{code}.json"
    try:
        messages = json.loads(path.read_text(encoding="utf-8"))
        return messages if isinstance(messages, dict) else {}
    except (OSError, ValueError):
        return {}


_SLOT = re.compile(r"\{([0-9]+)\}")


def tr(english, *values, locale=None):
    """Expand indexed slots once. Names, file paths and API details are plain data."""
    code = locale or os.environ.get("DICH_UI_LANGUAGE", "en")
    text = _catalog(code).get(english, english)
    if not isinstance(text, str) or not text or sorted(_SLOT.findall(text)) != sorted(_SLOT.findall(english)):
        text = english
    if not values:
        return text
    return _SLOT.sub(lambda m: str(values[int(m[1])]), text)
