#!/bin/zsh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3.11 -m venv .venv
fi
install_stamp=$(.venv/bin/python -c 'import hashlib; from pathlib import Path; print(hashlib.sha256(Path("requirements.lock.txt").read_bytes()+Path("pyproject.toml").read_bytes()).hexdigest())')
saved_stamp=""
if [ -f .venv/gcrp-install-stamp.txt ]; then
  saved_stamp=$(<.venv/gcrp-install-stamp.txt)
fi
if [ "$saved_stamp" != "$install_stamp" ]; then
  .venv/bin/python -m pip install -r requirements.lock.txt
  .venv/bin/python -m pip install --no-deps -e .
  print -r -- "$install_stamp" > .venv/gcrp-install-stamp.txt
fi
export OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 LOKY_MAX_CPU_COUNT=2
exec .venv/bin/python -m streamlit run src/gcrp/ui.py --server.address 127.0.0.1 --server.headless false
