"""Reciter names, default place and description templates, editable in the page's Settings.

Saved in config/quran_presets.json. Until that file exists, DEFAULTS apply.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from suite.web import write_json

PATH = Path(__file__).resolve().parent.parent.parent / "config" / "quran_presets.json"

DESCRIPTION_FIELDS = (
    "title", "surah", "reciter", "prayer", "place", "date", "where", "on_date", "led_by", "notes", "hashtags",
)
HASHTAG_FIELDS = ("surah", "prayer", "place", "reciter")
# A line using one of these is left out when the value is missing.
OPTIONAL_FIELDS = {"reciter", "date", "notes", "hashtags"}

DEFAULTS: dict[str, Any] = {
    "default_place": "Makkah",
    "reciters": [
        {"name": "Sheikh Waleed Al Shamsaan", "aliases": ["Shamsaan", "Shamasan", "Waleed Al Shamasan"]},
        {"name": "Sheikh Abdul Rahman Al Sudais", "aliases": ["Sudais", "Abdur Rahman Al Sudais"]},
        {"name": "Sheikh Yasser Al Dosari", "aliases": ["Dosari", "Dossari", "Yasir Al Dosari"]},
        {"name": "Sheikh Bandar Baleela", "aliases": ["Baleela", "Baleelah"]},
        {"name": "Sheikh Maher Al Muaiqly", "aliases": ["Muaiqly", "Mueaqly", "Maher Al Mueaqly"]},
        {"name": "Sheikh Abdullah Al Juhany", "aliases": ["Juhany", "Juhani", "Abdullah Al Juhani"]},
    ],
    "description": (
        "{title}\n\n"
        "This clip is from the {prayer} at {where}{on_date}.\n\n"
        "Led by {reciter}.\n\n"
        "Recitation: {surah}.\n\n"
        "This clip contains only the Qur’an recitation — Adhan and Taslim are not included.\n\n"
        "{notes}\n\n"
        "Source: {prayer} — {place}{on_date}{led_by}.\n\n"
        "May Allah accept from us and you.\n\n"
        "{hashtags}"
    ),
    "hashtags": "#Quran {surah} {prayer} {place} {reciter} #IslamicReminder",
}

_FIELD = re.compile(r"\{([^{}]*)\}")
_cache: tuple[Any, dict[str, Any], dict[str, str]] | None = None


def reciter_key(name: str) -> str:
    """'Sheikh Dr. Al-Sudais', 'al sudais' and 'Sudais' are the same person."""
    s = re.sub(r"[-\s]+", " ", name).strip().lower()
    s = re.sub(r"^(?:(?:sheikh|shaikh|shaykh|imam|dr\.?)\s+)+", "", s)
    return re.sub(r"^al ", "", s)


def fill_line(template: str, values: dict[str, str]) -> str:
    return _FIELD.sub(lambda m: values[m.group(1)], template)


def fill(template: str, values: dict[str, str]) -> str:
    """Fill the description, leaving out lines whose optional value is missing."""
    lines = [
        line for line in template.split("\n")
        if not any(f in OPTIONAL_FIELDS and not values.get(f) for f in _FIELD.findall(line))
    ]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")
    return fill_line(text, values)


def _index(data: dict[str, Any]) -> dict[str, str]:
    index: dict[str, str] = {}
    for r in data["reciters"]:
        for alias in (r["name"], *r["aliases"]):
            key = reciter_key(alias)
            if index.setdefault(key, r["name"]) != r["name"]:
                raise ValueError(f"“{alias}” is listed for both {index[key]} and {r['name']}")
    return index


def clean(data: Any) -> dict[str, Any]:
    """Validate presets and return them in saved form. Raises ValueError in plain words."""
    if not isinstance(data, dict):
        raise ValueError("The settings are not in the expected form")

    def text(value: Any, what: str, limit: int) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{what} is empty")
        if len(value) > limit:
            raise ValueError(f"{what} is too long (up to {limit} characters)")
        if "<" in value or ">" in value:
            raise ValueError(f"{what}: YouTube does not allow < or >")
        return value.strip()

    def template(name: str, what: str, limit: int, allowed: tuple[str, ...]) -> str:
        value = text(data.get(name), what, limit).replace("\r\n", "\n")
        for field in _FIELD.findall(value):
            if field not in allowed:
                raise ValueError(f"{what}: {{{field}}} is not a known field. Use {', '.join('{%s}' % a for a in allowed)}")
        return value

    reciters = data.get("reciters")
    if not isinstance(reciters, list) or not all(isinstance(r, dict) for r in reciters):
        raise ValueError("The reciter list is not in the expected form")
    out = {
        "default_place": text(data.get("default_place"), "Default place", 60),
        "reciters": [
            {
                "name": text(r.get("name"), f"Reciter {n}: the full name", 60),
                "aliases": [text(a, f"Reciter {n}: a short name", 60) for a in r.get("aliases") or []],
            }
            for n, r in enumerate(reciters, 1)
        ],
        "description": template("description", "Description", 4000, DESCRIPTION_FIELDS),
        "hashtags": template("hashtags", "Hashtags", 500, HASHTAG_FIELDS),
    }
    _index(out)
    return out


def _current() -> tuple[Any, dict[str, Any], dict[str, str]]:
    global _cache
    try:
        st = PATH.stat()
        stamp: Any = (PATH, st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        stamp = None
    if _cache is None or _cache[0] != stamp:
        data = DEFAULTS
        if stamp:
            try:
                data = clean(json.loads(PATH.read_text(encoding="utf-8")))
            except ValueError as e:
                raise ValueError(f"{PATH.parent.name}/{PATH.name} could not be used: {e}") from None
        _cache = (stamp, data, _index(data))
    return _cache


def load() -> dict[str, Any]:
    return _current()[1]


def load_index() -> dict[str, str]:
    """Every known spelling → the full name."""
    return _current()[2]


def for_editor() -> dict[str, Any]:
    """For the Settings window. A broken file shows the defaults and says what is wrong."""
    error = None
    try:
        data = load()
    except ValueError as e:
        data, error = DEFAULTS, str(e)
    return {"presets": data, "defaults": DEFAULTS, "error": error}


def save(data: dict[str, Any]) -> None:
    PATH.parent.mkdir(exist_ok=True)
    write_json(PATH, data)
