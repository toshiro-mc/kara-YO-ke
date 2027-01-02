#!/bin/bash
# Finder and Terminal use the same local runtime. Nothing is installed globally.
set -euo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
if [[ $(uname -s) != Darwin || $(uname -m) != arm64 ]]; then
    echo "Kara-YO-ke requires an Apple Silicon Mac running natively (arm64)." >&2
    exit 1
fi
cd -P -- "$(dirname -- "$0")"
launch=true
options=()
for arg in "$@"; do
    case "$arg" in
        --setup) launch=false ;;
        --repair) options+=(--repair) ;;
        --cpu) export KARAOKE_CPU=1 ;;
        *) echo "Usage: ./Karaoke.command [--setup] [--repair] [--cpu]" >&2; exit 2 ;;
    esac
done
if ! $launch; then options+=(--no-gui); fi

# Isolate this process and its children from other Python, uv and Qt installs.
unset ${!UV_@} ${!PYTHON@} VIRTUAL_ENV CONDA_PREFIX IMAGEIO_FFMPEG_EXE \
    TCL_LIBRARY TK_LIBRARY QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH
export PYTHONUTF8=1 PYTHONNOUSERSITE=1 UV_HTTP_TIMEOUT=180
export UV_CACHE_DIR="$PWD/.tools/cache" UV_PYTHON_INSTALL_DIR="$PWD/.tools/python"
uv="$PWD/.tools/bin/uv"
python="$PWD/.venv/bin/python"

verify() {
    [[ -f "$1" ]] && [[ $(shasum -a 256 < "$1") == "$2 "* ]]
}

# Verify the official PyPI wheel and the executable extracted from it.
uv_hash=3442c0f9e86bdf9bbbe8f8d4cabf52162716644c322886ef75235bc216882f6a
if [[ ! -x "$uv" ]] || ! verify "$uv" "$uv_hash"; then
    echo '[1/3] Downloading uv 0.14.0 ...'
    mkdir -p .tools/bin
    tmp=$(mktemp -d .tools/uv.XXXXXXXX)
    trap 'rm -f "$tmp/uv.whl" "$tmp/uv"; rmdir "$tmp"' EXIT
    curl -q -fSL --progress-bar --retry 3 --connect-timeout 30 --speed-time 90 --speed-limit 1000 \
        -o "$tmp/uv.whl" 'https://files.pythonhosted.org/packages/4f/b6/53273f03693939d28b735d44d37dadd578187efefab8f91e1b3fdfb5dbfe/uv-0.14.0-py3-none-macosx_11_0_arm64.whl'
    verify "$tmp/uv.whl" facb765f1064d5831935155ff350e181a691aeb57671edac3df03e4fc19c43ee || {
        echo 'Checksum mismatch for the uv wheel.' >&2; exit 1
    }
    unzip -p "$tmp/uv.whl" uv-0.14.0.data/scripts/uv > "$tmp/uv"
    verify "$tmp/uv" "$uv_hash" || { echo 'Checksum mismatch for uv.' >&2; exit 1; }
    chmod 755 "$tmp/uv"
    mv -f "$tmp/uv" "$uv"
    rm "$tmp/uv.whl"
    rmdir "$tmp"
    trap - EXIT
fi

if [[ ! -x "$python" ]] || ! "$python" -I -c '
import os, platform, sys
from pathlib import Path
sys.exit(not (sys.version_info[:3] == (3, 11, 18) and platform.machine() == "arm64"
              and Path(sys.base_prefix).is_relative_to(os.environ["UV_PYTHON_INSTALL_DIR"])))
'; then
    echo '[2/3] Installing local Python 3.11.18 ...'
    "$uv" venv --no-config --no-project --python 3.11.18 --managed-python --allow-existing .venv
fi

# Bash 3.2 treats an empty array as unbound under set -u.
"$python" -m karaoke.install ${options[@]+"${options[@]}"}
if $launch; then
    exec "$python" -m karaoke gui
fi
