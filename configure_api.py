#!/usr/bin/env python3
"""Add a cloud API without putting an API key in a command or an example file."""

import argparse
import fcntl
from getpass import getpass, GetPassWarning
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import tomllib
from uuid import uuid4
import warnings

from batch_translate import eligible_providers, valid_base_url


def read_settings(root):
    file = root / ".app-state" / "settings.json"
    if file.parent.is_symlink() or file.is_symlink():
        raise ValueError("Use a regular settings folder and file.")
    if not file.exists():
        # Distinguish a fresh CLI installation from a legacy macOS settings file.
        return {"interfaceLanguage": "en", "defaultSource": "auto", "defaultTarget": "en"}
    try:
        settings = json.loads(file.read_text(encoding="utf-8"))
    except ValueError:
        raise ValueError("Repair settings.json before adding a provider.") from None
    if (not isinstance(settings, dict) or not isinstance(settings.get("providers", []), list)
            or not all(isinstance(p, dict) for p in settings.get("providers", []))):
        raise ValueError("The saved provider list is invalid. Existing settings were preserved.")
    return settings


def save_provider(root, settings, name, url, model, cost, key):
    if not valid_base_url(url) or not name.strip() or not model.strip() or cost not in {"free", "paid"}:
        raise ValueError("Check the name, base URL, model and price.")
    if (not key.strip() or key.strip().startswith("YOUR_") or key.strip() == "ollama"
            or any(x in key for x in "\r\n")):
        raise ValueError("Enter a valid API key.")
    state, keys = root / ".app-state", root / "keys"
    for folder in (state, keys):
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.is_symlink() or folder.stat().st_uid != os.getuid():
            raise ValueError("The data folders must be local directories owned by your account.")
    if read_settings(root) != settings:
        raise ValueError("Settings changed. Run setup again.")
    identifier = "custom-" + uuid4().hex
    entry = dict(id=identifier, name=name.strip(), url=url, model=model.strip(), cost=cost, qps=2, enabled=True)
    others = [dict(provider, enabled=False) for provider in settings.get("providers", [])]
    updated = dict(settings, route="cloud", providers=[entry, *others], freeOnly=cost == "free",
                   allowPaidFallback=False)
    payload = json.dumps({"url": url, "key": key.strip()}, ensure_ascii=False).encode("utf-8")
    if len(payload) > 16384:
        raise ValueError("This API key or base URL is too long.")
    dest = keys / identifier
    pending = None
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        with NamedTemporaryFile("w", dir=state, delete=False, encoding="utf-8") as handle:
            pending = Path(handle.name)
            json.dump(updated, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        pending.replace(state / "settings.json")
    except (OSError, ValueError):
        if pending:
            pending.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)
        raise
    return identifier


def setup(root, check=False):
    settings = read_settings(root)
    if check:
        config = root / "config.toml"
        if not config.is_file():
            raise ValueError("Create config.toml from config.example.toml first.")
        try:
            raw = tomllib.loads(config.read_text(encoding="utf-8"))
        except ValueError:
            raise ValueError("Repair config.toml before checking providers.") from None
        providers = list(eligible_providers(root, settings, raw))
        print(f"Eligible cloud providers: {len(providers)}. Checked locally. No API request was sent.")
        return 0 if providers else 1
    if not sys.stdin.isatty():
        raise ValueError("Run this command in an interactive terminal to keep the key hidden.")
    print("Close PDF Translate before saving. Use an OpenAI-compatible Chat Completions endpoint.")
    print("The provider receives document content and may charge for translation and preview requests.")
    name = input("Display name: ").strip()
    url = input("Base URL from the provider (usually ends in /v1): ").strip()
    model = input("Exact model ID: ").strip()
    if not valid_base_url(url) or not name or not model:
        raise ValueError("Enter a name, a model and an HTTPS base URL without credentials, query or fragment.")
    print("This will make the new API the only enabled provider. Other saved providers and keys are kept.")
    print("Type FREE to confirm a free tier or PAID to authorize charges. Press Return to cancel.")
    cost = input("Pricing: ").strip().lower()
    if cost not in {"free", "paid"}:
        print("Canceled. No provider was saved.")
        return 1
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        key = getpass("API key (hidden): ")
    (root / "logs").mkdir(mode=0o700, exist_ok=True)
    with (root / "logs" / "batch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        saved = save_provider(root, settings, name, url, model, cost, key)
    print(f"Saved {saved}. No API request was sent. Use --check, then preview a short document.")
    return 0


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check provider eligibility without a network request")
    args = parser.parse_args()
    try:
        return setup(Path(__file__).resolve().parent, args.check)
    except (KeyboardInterrupt, EOFError, GetPassWarning):
        print("\nCanceled. Use a terminal that can hide your API key.", file=sys.stderr)
    except ValueError as error:
        print(error, file=sys.stderr)
    except BlockingIOError:
        print("Wait for the current translation to finish.", file=sys.stderr)
    except OSError:
        print("Check folder permissions, available space and the configuration files.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
