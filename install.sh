#!/usr/bin/env bash
# Amber installer bootstrap. Safe to re-run; update with: git pull --ff-only && ./install.sh
# Everything real happens in `python -m amber.installer` (see src/amber/installer/).
set -euo pipefail

cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

if [ "$(id -u)" -eq 0 ]; then
    echo "install.sh: run as your normal user, not root (sudo is used where needed)" >&2
    exit 1
fi

check_only=0
for arg in "$@"; do
    [ "$arg" = "--check" ] && check_only=1
done

export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"

# python3-venv, plus what pip needs to build evdev (no aarch64 wheel)
bootstrap_pkgs=(python3-venv python3-dev build-essential git)
missing=()
for pkg in "${bootstrap_pkgs[@]}"; do
    dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q "install ok installed" || missing+=("$pkg")
done

if [ "$check_only" -eq 1 ] && { [ ! -x .venv/bin/python ] || [ "${#missing[@]}" -gt 0 ]; }; then
    echo "bootstrap: would install ${missing[*]:-nothing} and create .venv (skipped by --check)"
    exec python3 -m amber.installer "$@"
fi

if [ "${#missing[@]}" -gt 0 ]; then
    echo "bootstrap: installing ${missing[*]}"
    sudo apt-get update
    sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${missing[@]}"
fi

[ -x .venv/bin/python ] || python3 -m venv .venv

want=$(sha256sum deps/requirements.txt | cut -d' ' -f1)
have=$(cat .venv/.requirements.sha256 2>/dev/null || true)
if [ "$want" != "$have" ]; then
    echo "bootstrap: installing Python requirements"
    .venv/bin/pip install --quiet --disable-pip-version-check -r deps/requirements.txt
    echo "$want" > .venv/.requirements.sha256
    export AMBER_REQUIREMENTS_CHANGED=1     # the installer restarts the backend so it loads them
fi

exec .venv/bin/python -m amber.installer "$@"
