import json
from pathlib import Path

from .storage import atomic_json


def load_parallel_download(root: Path) -> bool:
    for filename in ("download_preferences.json", "gaia_account_groups.json"):
        try:
            data = json.loads((root / filename).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("parallel"), bool):
            return data["parallel"]
    return False


def save_parallel_download(root: Path, enabled: bool) -> None:
    atomic_json(root / "download_preferences.json", {"parallel": enabled})
