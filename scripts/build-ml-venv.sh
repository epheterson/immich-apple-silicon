#!/bin/bash
# Build the Python venv the CLI, dashboard and Python ML engine run in, then
# check it has what they need. Run by the Homebrew formula after install:
#
#   build-ml-venv.sh <python3.13> <libexec>            build, then check
#   build-ml-venv.sh --verify <python3.13> <libexec>   check only (brew test)
#
# A script rather than formula Ruby because Homebrew 7 replaced post_install
# with declarative post_install_steps, which can run a command but not Ruby.
#
# The venv is built after install, not in it, to avoid Homebrew's dylib fixup
# on Rust-compiled extensions (pydantic_core, tokenizers). The CLI wrapper
# runs through this venv, so every subcommand depends on it, not just ML.
set -euo pipefail

verify_only=false
if [ "${1:-}" = "--verify" ]; then
    verify_only=true
    shift
fi
python=${1:?usage: build-ml-venv.sh [--verify] <python3.13> <libexec>}
libexec=${2:?usage: build-ml-venv.sh [--verify] <python3.13> <libexec>}
ml="$libexec/ml"
venv_py="$ml/venv/bin/python3"

if ! $verify_only; then
    "$python" -m venv "$ml/venv"
    # The ML deps are a large download (torch, for the open_clip fallback, is a
    # few hundred MB), so a flaky connection is the common install failure
    # (#17, #105). One retry lets a transient blip recover; a deterministic
    # failure still fails the second time.
    "$venv_py" -m pip install -r "$ml/requirements.txt" ||
        "$venv_py" -m pip install -r "$ml/requirements.txt"
fi

# Fail the install loudly if the venv lacks what the CLI, dashboard and ML
# service need, rather than shipping one that only errors at runtime with
# ModuleNotFoundError (#17, #105). Imports mlx.core, not bare mlx, which is
# an empty namespace that imports even when the compiled extension is missing.
"$venv_py" -c "import sys; sys.path.insert(0, '$libexec'); import fastapi, uvicorn; import mlx.core, mlx.nn; import mlx_clip; from immich_accelerator.dashboard import create_app; create_app({'version': 'test', 'immich_url': 'http://x', 'api_key': ''})"
