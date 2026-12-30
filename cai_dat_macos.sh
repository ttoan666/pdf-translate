#!/bin/bash
set -euo pipefail
umask 077

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
target="$HOME/pdf-translate"
sync_only=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --target) target="${2:?Specify a folder after --target}"; shift 2 ;;
        --sync-only) sync_only=1; shift ;;
        --help|-h)
            echo "Usage: bash cai_dat_macos.sh [--target DIRECTORY] [--sync-only]"
            echo "Close PDF Translate before upgrading. --sync-only copies project files without downloading tools or building."
            exit 0 ;;
        *) printf 'Unknown option %s\n' "$1" >&2; exit 1 ;;
    esac
done

fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ -n "$target" && ! -L "$target" ]] || fail "Choose a regular installation folder."
mkdir -p -- "$target"
target="$(cd -- "$target" && pwd -P)"
[[ "$target" != / && "$target" != "$HOME" ]] || fail "Choose a dedicated application folder."
if [[ "$source_dir" != "$target" && -e "$target/.git" ]]; then
    fail "That folder is a Git checkout. Update it with Git and run its own installer, or choose --target."
fi

# Validate the whole copy list before an upgrade. Never walk through a linked
# subfolder or copy credentials, app state, input files, logs or translations.
files=(README.md HUONG_DAN_CAI_DAT.md HUONG_DAN_SU_DUNG.md config.example.toml requirements-cli.txt
       languages.py configure_api.py batch_translate.py pdf2zh_worker.py pdf_deep_worker.py
       pdf_deep_render.py epub_worker.py engine_runtime.py pdf_layout.py pdf_layout_runtime.py
       pdf_quality.py pdf_shaping.py pdf_diagnostics.py translation_quality.py
       DichPDF.swift build_app.sh cai_dat_macos.sh)
for path in "$source_dir"/locales/*.json "$source_dir"/tests/test_*.py "$source_dir"/tests/DropTest.swift; do
    [[ -f "$path" ]] || fail "Incomplete installation source."
    files+=("${path#"$source_dir"/}")
done
preserve=(glossary.csv glossaries/signal-processing-en-vi.csv .gitignore)
for sub in locales glossaries tests input output logs assets assets/katex assets/katex/contrib assets/katex/fonts .install-backups; do
    [[ ! -L "$target/$sub" ]] || fail "Refusing to install through a symlink at $sub."
done
for name in "${files[@]}" "${preserve[@]}" config.toml; do
    if [[ "$name" != config.toml ]]; then
        [[ -f "$source_dir/$name" && ! -L "$source_dir/$name" ]] || fail "Missing source file $name."
    fi
    [[ ! -L "$target/$name" && ( ! -e "$target/$name" || -f "$target/$name" ) ]] || fail "Unsafe destination $name."
done
mkdir -p "$target"/{input,output,logs,locales,glossaries,tests}
stage="$(mktemp -d "$target/.sync.XXXXXX")"
trap 'rm -rf -- "$stage"' EXIT
backup=""
if [[ "$source_dir" != "$target" ]]; then
    for name in "${files[@]}" "${preserve[@]}"; do
        src="$source_dir/$name"
        dst="$target/$name"
        if [[ -e "$dst" ]]; then
            case "$name" in glossary.csv|glossaries/*|.gitignore) continue ;; esac
            if cmp -s "$src" "$dst"; then continue; fi
            if [[ -z "$backup" ]]; then
                mkdir -p "$target/.install-backups"
                backup="$(mktemp -d "$target/.install-backups/$(date +%Y%m%d-%H%M%S).XXXXXX")"
                printf 'Backing up replaced files in %s\n' "$backup"
            fi
            mkdir -p "$(dirname -- "$backup/$name")"
            cp -p -- "$dst" "$backup/$name"
        fi
        cp -- "$src" "$stage/next"
        mv -f -- "$stage/next" "$dst"
    done
fi
if [[ ! -e "$target/config.toml" ]]; then
    cp -- "$target/config.example.toml" "$target/config.toml"
    chmod 600 "$target/config.toml"
fi
printf 'Application files ready in %s\n' "$target"
if [[ "$sync_only" == 1 ]]; then exit 0; fi

export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"

if ! command -v uv >/dev/null 2>&1; then
    if command -v brew >/dev/null 2>&1; then
        brew install uv
    else
        installer="$stage/uv-install"
        curl -fsSL https://astral.sh/uv/install.sh -o "$installer"
        /bin/sh "$installer"
    fi
    export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
fi

if ! command -v ollama >/dev/null 2>&1 && command -v brew >/dev/null 2>&1; then
    # Use the official binary for TranslateGemma support.
    brew install --cask ollama-binary
fi

# Install the same runtime for PDF, EPUB and Deep.
uv tool install --python 3.12 --with-requirements "$source_dir/requirements-cli.txt" 'pdf2zh-next==2.10.2'
"$(uv tool dir)/pdf2zh-next/bin/python" -c 'import uharfbuzz, fontTools, pymupdf, playwright'
uv tool install marker-pdf
"$(uv tool dir)/pdf2zh-next/bin/python" -m playwright install chromium

katex_version=0.19.1
katex_dir="$target/assets/katex"
if [[ ! -f "$katex_dir/VERSION" || "$(cat "$katex_dir/VERSION")" != "$katex_version" \
    || ! -f "$katex_dir/katex.min.css" || ! -f "$katex_dir/katex.min.js" \
    || ! -f "$katex_dir/contrib/auto-render.min.js" || ! -f "$katex_dir/fonts/KaTeX_Main-Regular.woff2" ]]; then
    katex_stage="$(mktemp -d -t dich-katex)"
    (
        trap 'rm -rf -- "$katex_stage"' EXIT
        curl -fsSL "https://registry.npmjs.org/katex/-/katex-$katex_version.tgz" -o "$katex_stage/katex.tgz"
        katex_hash="$(openssl dgst -sha512 -binary "$katex_stage/katex.tgz" | openssl base64 -A)"
        [[ "$katex_hash" == 'jG8uKntjSEcm2EpQOh0XturpPuuC9r3Sq5HLHdsFdWZT27E672SF19QEi+of0/YeOy15lDgRhKvr5614uRrEfA==' ]]
        tar -xzf "$katex_stage/katex.tgz" -C "$katex_stage" \
            package/dist/katex.min.css package/dist/katex.min.js package/dist/contrib/auto-render.min.js \
            package/dist/fonts package/LICENSE
        mkdir -p "$katex_dir/contrib"
        cp -- "$katex_stage/package/dist/katex.min.css" "$katex_stage/package/dist/katex.min.js" "$katex_dir/"
        cp -- "$katex_stage/package/dist/contrib/auto-render.min.js" "$katex_dir/contrib/"
        cp -R -- "$katex_stage/package/dist/fonts" "$katex_dir/"
        cp -- "$katex_stage/package/LICENSE" "$katex_dir/"
        printf '%s\n' "$katex_version" > "$katex_dir/VERSION"
    )
fi
uv tool update-shell
export PATH="$(uv tool dir --bin):$PATH"
command -v pdf2zh_next
pdf2zh_next --version
pdf2zh_next --help > "$target/logs/pdf2zh_next-help.txt"
printf '\nSaved --help output to %s/logs/pdf2zh_next-help.txt\n' "$target"

bash "$target/build_app.sh"
printf 'Open "%s/Dịch tài liệu.app" and choose Set up an API or Ollama.\n' "$target"
