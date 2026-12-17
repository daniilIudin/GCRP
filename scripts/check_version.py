"""Fail if the release version is not consistent across the repository.

Checks pyproject.toml, src/gcrp/__init__.py, the newest CHANGELOG.md entry and
the version lines in README.md and README.ru.md. With --tag vX.Y.Z (used by the release workflow)
the tag must match too.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", help="git tag such as v1.1.1")
    tag = parser.parse_args().tag

    found = {
        "pyproject.toml": tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"],
    }
    init = (ROOT / "src/gcrp/__init__.py").read_text(encoding="utf-8")
    found["src/gcrp/__init__.py"] = re.search(r'__version__\s*=\s*"([^"]+)"', init).group(1)
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    found["CHANGELOG.md (top entry)"] = re.search(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.M).group(1)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    found["README.md"] = re.search(r"Source version on this branch: \*\*(\d+\.\d+\.\d+)\*\*", readme).group(1)
    readme_ru = (ROOT / "README.ru.md").read_text(encoding="utf-8")
    found["README.ru.md"] = re.search(r"Версия исходного кода в этой ветке: \*\*(\d+\.\d+\.\d+)\*\*", readme_ru).group(1)
    citation = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    found["CITATION.cff"] = re.search(r"^version:\s*(\d+\.\d+\.\d+)", citation, re.M).group(1)
    if tag:
        found["git tag"] = tag.removeprefix("v")

    for name, value in found.items():
        print(f"{name:28} {value}")
    if len(set(found.values())) != 1:
        print("Version mismatch.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
