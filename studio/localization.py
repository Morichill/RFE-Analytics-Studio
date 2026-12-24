from functools import lru_cache
import json
from pathlib import Path
import re


LANGUAGES = ("ru", "en")
_language = "ru"
_cyrillic = re.compile(r"[А-Яа-яЁё]")
_placeholder = re.compile(r"(\{\d+\})")


def set_language(language):
    global _language
    if language not in LANGUAGES:
        raise ValueError(f"Unknown language: {language}")
    _language = language


def language():
    return _language


@lru_cache(maxsize=1)
def english():
    location = Path(__file__).with_name("i18n")
    base = json.loads((location / "en.json").read_text(encoding="utf-8"))
    glossary = location / "en-reviewed.json"
    if glossary.exists():
        base.update(json.loads(glossary.read_text(encoding="utf-8")))
    return base


@lru_cache(maxsize=1)
def templates():
    by_prefix = {}
    for source, target in english().items():
        parts = _placeholder.split(source)
        if len(parts) < 3:
            continue
        indices = [int(part[1:-1]) for part in parts[1::2]]
        target_indices = sorted(int(part[1:-1]) for part in _placeholder.findall(target))
        if len(set(indices)) != len(indices) or target_indices != sorted(indices):
            continue
        pattern = "".join("(.*?)" if index % 2 else re.escape(part) for index, part in enumerate(parts))
        weight = sum(map(len, parts[::2]))
        if weight < 6:
            continue
        prefix = parts[0][:2] if len(parts[0]) >= 2 else ""
        by_prefix.setdefault(prefix, []).append((weight, re.compile(pattern, re.DOTALL), target, indices))
    for group in by_prefix.values():
        group.sort(key=lambda item: item[0], reverse=True)
    return by_prefix


@lru_cache(maxsize=2048)
def _english_text(text):
    stripped = text.strip()
    exact = english().get(stripped)
    if exact:
        return text.replace(stripped, exact, 1)
    catalog = templates()
    for _, pattern, target, indices in (*catalog.get(stripped[:2], ()), *catalog.get("", ())):
        match = pattern.fullmatch(stripped)
        if match:
            arguments = dict(zip(indices, match.groups(), strict=True))
            translated = _placeholder.sub(lambda field: arguments[int(field[0][1:-1])], target)
            return text.replace(stripped, translated, 1)
    if "\n" in text:
        return "\n".join(tr(line) for line in text.split("\n"))
    if " · " in text:
        return " · ".join(tr(part) for part in text.split(" · "))
    return text


def tr(text):
    if _language != "en" or not isinstance(text, str) or not _cyrillic.search(text):
        return text
    try:
        return _english_text(text)
    except (ValueError, KeyError, IndexError):
        return text


def translate_filter(filters):
    return ";;".join(tr(part.partition(" (")[0]) + "".join(part.partition(" (")[1:])
                     for part in filters.split(";;"))
