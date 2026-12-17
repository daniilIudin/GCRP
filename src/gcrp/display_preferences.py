from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
from threading import Lock

from .storage import atomic_json


TIME_STYLES = {"numeric": "Числовой", "readable": "Читаемый", "short": "Короткий"}
REQUEST_COLUMNS = ("ID в GCRP", "Служба", "Статус", "ID в Gaia TAP", "ID в Data Delivery", "Обновлено")
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
          "октября", "ноября", "декабря")
_WRITE_LOCK = Lock()


def _load_preferences(root: Path) -> dict:
    try:
        data = json.loads((root / "display_preferences.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_preference(root: Path, key: str, value) -> None:
    with _WRITE_LOCK:
        contents = _load_preferences(root)
        contents[key] = value
        atomic_json(root / "display_preferences.json", contents)


def load_time_style(root: Path) -> str:
    style = _load_preferences(root).get("time_style")
    return style if isinstance(style, str) and style in TIME_STYLES else "numeric"


def save_time_style(root: Path, style: str) -> None:
    if style not in TIME_STYLES:
        raise ValueError("Unknown time style")
    _save_preference(root, "time_style", style)


def load_request_columns(root: Path) -> list[str]:
    columns = _load_preferences(root).get("request_columns")
    if not isinstance(columns, list):
        return list(REQUEST_COLUMNS)
    return [name for name in REQUEST_COLUMNS if name in columns]


def save_request_columns(root: Path, columns: list[str]) -> None:
    _save_preference(root, "request_columns", [name for name in REQUEST_COLUMNS if name in columns])


def format_display_time(value: str | None, style: str = "numeric", *, now: datetime | None = None) -> str:
    if not value:
        return "—"
    try:
        stamp = datetime.fromisoformat(value).astimezone(now.tzinfo if now else None)
    except ValueError:
        return value
    today = (now or datetime.now()).date()
    date = stamp.date()
    if style == "short":
        if date == today:
            return stamp.strftime("%H:%M")
        if stamp.year == today.year:
            return stamp.strftime("%d.%m · %H:%M")
    if style != "readable":
        return stamp.strftime("%d.%m.%Y · %H:%M")

    if date == today:
        day = "сегодня"
    elif date == today - timedelta(days=1):
        day = "вчера"
    else:
        day = f"{stamp.day} {MONTHS[stamp.month - 1]}"
        if stamp.year != today.year:
            day += f" {stamp.year}"
    return f"{day} в {stamp:%H:%M}"
