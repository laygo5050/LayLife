"""Chinese search names and aliases for LayLife foods.

SR Legacy acceptance foods keep curated simplified labels and colloquial
aliases. Foundation labels are read from ``foundation-zh.tsv`` only when the
source is foundation and both the FDC id and the English name match a row.
English text is never stored as Chinese. Cooked-rice names are never attached
to raw rice.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import NamedTuple

from opencc import OpenCC
from pypinyin import Style, lazy_pinyin

_INDEX_FILENAME = "foundation-zh.tsv"
_INDEX_COLUMNS = frozenset({"fdc_id", "name_zh", "source_name", "method"})
_S2T = OpenCC("s2t")
_NO_ROWS: Mapping[tuple[str, str], tuple[str, ...]] = MappingProxyType({})

_RAW_RICE = "168877"
_COOKED_RICE = "168878"
_BLOCKED: dict[str, frozenset[str]] = {
    _RAW_RICE: frozenset(
        {
            "米饭",
            "米飯",
            "熟米饭",
            "熟米飯",
            "白饭",
            "白飯",
            "mifan",
            "mi fan",
            "shumifan",
            "shu mi fan",
            "baifan",
            "bai fan",
        }
    ),
    _COOKED_RICE: frozenset(
        {
            "生米",
            "大米",
            "白米",
            "shengmi",
            "sheng mi",
            "dami",
            "da mi",
            "baimi",
            "bai mi",
        }
    ),
}
_PINYIN_OVERRIDE: dict[str, tuple[str, ...]] = {
    "落花生": ("luo", "hua", "sheng"),
}


class _Curated(NamedTuple):
    english: str
    zh: str
    synonyms: tuple[str, ...]


_SR_SAMPLES: dict[str, _Curated] = {
    "168877": _Curated(
        "Rice, white, long-grain, regular, raw, enriched",
        "强化长粒白米，生",
        ("生米", "大米", "白米"),
    ),
    "168878": _Curated(
        "Rice, white, long-grain, regular, enriched, cooked",
        "强化长粒白米，熟",
        ("熟米饭", "米饭", "白饭"),
    ),
    "171287": _Curated(
        "Egg, whole, raw, fresh",
        "鸡蛋，全蛋，生",
        ("鸡蛋", "全蛋"),
    ),
    "171077": _Curated(
        "Chicken, broiler or fryers, breast, skinless, boneless, meat only, raw",
        "去皮去骨鸡胸肉，生",
        ("鸡胸肉",),
    ),
    "168249": _Curated(
        "Pork, fresh, loin, tenderloin, separable lean only, raw",
        "猪里脊，分离瘦肉，生",
        ("猪肉", "猪里脊"),
    ),
    "171790": _Curated(
        "Beef, ground, 95% lean meat / 5% fat, raw",
        "碎牛肉，95% 瘦肉，生",
        ("牛肉", "碎牛肉"),
    ),
    "171265": _Curated(
        "Milk, whole, 3.25% milkfat, with added vitamin D",
        "全脂牛奶，乳脂 3.25%，添加维生素 D",
        ("牛奶", "全脂牛奶"),
    ),
    "172449": _Curated(
        "Tofu, soft, prepared with calcium sulfate and magnesium chloride (nigari)",
        "软豆腐，硫酸钙与氯化镁凝固",
        ("豆腐", "软豆腐"),
    ),
    "170379": _Curated(
        "Broccoli, raw",
        "西兰花，生",
        ("西兰花", "青花菜"),
    ),
    "168462": _Curated(
        "Spinach, raw",
        "菠菜，生",
        ("菠菜",),
    ),
    "170457": _Curated(
        "Tomatoes, red, ripe, raw, year round average",
        "红色成熟番茄，生，全年均值",
        ("西红柿", "番茄"),
    ),
    "171688": _Curated(
        "Apples, raw, with skin (Includes foods for USDA's Food Distribution Program)",
        "苹果，带皮，生",
        ("苹果",),
    ),
    "173944": _Curated(
        "Bananas, raw",
        "香蕉，生",
        ("香蕉",),
    ),
    "168482": _Curated(
        "Sweet potato, raw, unprepared (Includes foods for USDA's Food Distribution Program)",
        "红薯，生，未加工",
        ("红薯", "甘薯", "地瓜"),
    ),
    "169705": _Curated(
        "Oats (Includes foods for USDA's Food Distribution Program)",
        "燕麦",
        (),
    ),
    "172430": _Curated(
        "Peanuts, all types, raw",
        "花生，生，各品种",
        ("花生", "落花生"),
    ),
    "170026": _Curated(
        "Potatoes, flesh and skin, raw",
        "马铃薯，肉和皮，生",
        ("马铃薯", "土豆", "洋芋"),
    ),
}


def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _has_cjk(text: str) -> bool:
    for char in text:
        code = ord(char)
        if (
            0x3400 <= code <= 0x4DBF
            or 0x4E00 <= code <= 0x9FFF
            or 0xF900 <= code <= 0xFAFF
        ):
            return True
    return False


def _blocked(food_key: str, alias: str) -> bool:
    banned = _BLOCKED.get(food_key)
    if not banned or not alias:
        return False
    folded = alias.casefold().strip()
    compact = "".join(folded.split())
    return folded in banned or compact in banned


def _items(values: object) -> list[object]:
    if values is None:
        return []
    if isinstance(values, str):
        text = values.strip()
        return [text] if text else []
    if isinstance(values, bytes):
        return []
    if isinstance(values, Iterable):
        return list(values)
    return [values]


def _unique_cjk(items: Iterable[object], primary: str, food_key: str) -> list[str]:
    seen = {primary} if primary else set()
    result: list[str] = []
    for item in items:
        text = _text(item)
        if not text or text in seen or not _has_cjk(text) or _blocked(food_key, text):
            continue
        seen.add(text)
        result.append(text)
    return result


@lru_cache(maxsize=4096)
def _to_traditional(text: str) -> str:
    return _S2T.convert(text).strip()


@lru_cache(maxsize=4096)
def _syllables(text: str) -> tuple[str, ...]:
    override = _PINYIN_OVERRIDE.get(text)
    if override is not None:
        return override
    syllables: list[str] = []
    for piece in lazy_pinyin(text, style=Style.NORMAL, errors="ignore"):
        token = "".join(ch for ch in piece.casefold() if "a" <= ch <= "z")
        if token:
            syllables.append(token)
    return tuple(syllables)


def _pinyin_forms(text: str) -> tuple[str, ...]:
    parts = _syllables(text)
    if not parts:
        return ()
    compact = "".join(parts)
    if not compact.isalpha():
        return ()
    spaced = " ".join(parts)
    if spaced == compact:
        return (compact,)
    return (spaced, compact)


@lru_cache(maxsize=16)
def _read_foundation_index(
    resolved: str, mtime_ns: int
) -> Mapping[tuple[str, str], tuple[str, ...]]:
    """Load one index snapshot. ``mtime_ns`` is the cache key, not a clock check."""
    if mtime_ns < 0 or not resolved:
        return _NO_ROWS
    grouped: dict[tuple[str, str], list[str]] = {}
    with Path(resolved).open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if reader.fieldnames is None:
            raise ValueError(f"{resolved} is missing a header")
        reader.fieldnames = [(name or "").strip() for name in reader.fieldnames]
        missing = _INDEX_COLUMNS.difference(reader.fieldnames)
        if missing:
            listed = ", ".join(sorted(missing))
            raise ValueError(f"{resolved} is missing columns: {listed}")
        for row in reader:
            fdc_id = _text(row.get("fdc_id"))
            source_name = _text(row.get("source_name"))
            name_zh = _text(row.get("name_zh"))
            if not fdc_id or not source_name or not name_zh or not _has_cjk(name_zh):
                continue
            names = grouped.setdefault((fdc_id, source_name), [])
            if name_zh not in names:
                names.append(name_zh)
    frozen = {key: tuple(names) for key, names in grouped.items()}
    return MappingProxyType(frozen)


def _foundation_index(index_dir: Path | str) -> Mapping[tuple[str, str], tuple[str, ...]]:
    path = Path(index_dir) / _INDEX_FILENAME
    try:
        resolved = path.resolve(strict=True)
    except FileNotFoundError:
        return _NO_ROWS
    if not resolved.is_file():
        return _NO_ROWS
    mtime_ns = resolved.stat().st_mtime_ns
    return _read_foundation_index(str(resolved), mtime_ns)


def names_for(
    code: object,
    food_key: object,
    original: object,
    index_dir: Path | str,
) -> tuple[str | None, list[str]]:
    """Return ``(simplified name or None, colloquial synonyms)``.

    SR samples match the curated FDC id and its exact English description.
    Foundation rows match ``fdc_id`` plus the exact ``source_name``. Any other
    source is left untranslated.
    """
    source = _text(code).lower()
    key = _text(food_key)
    english = _text(original)
    if source == "sr":
        sample = _SR_SAMPLES.get(key)
        if sample is None or english != sample.english:
            return None, []
        if not _has_cjk(sample.zh) or _blocked(key, sample.zh):
            return None, []
        return sample.zh, _unique_cjk(sample.synonyms, sample.zh, key)
    if source != "foundation" or not key or not english:
        return None, []
    matched = _foundation_index(index_dir).get((key, english))
    if not matched:
        return None, []
    primary = matched[0]
    if not _has_cjk(primary) or _blocked(key, primary):
        return None, []
    return primary, _unique_cjk(matched[1:], primary, key)


def aliases_for(
    food_key: object,
    original: object,
    zh: object,
    en: object,
    synonyms: object,
) -> list[dict[str, str]]:
    """Build deduplicated search aliases for one food.

    Kinds are ``original``, ``en``, ``zh``, ``zh-Hant``, ``pinyin``, and
    ``synonym``. Pinyin is lowercase, both spaced and compact. Traditional
    text is produced with OpenCC. A string with no Chinese characters is never
    given a Chinese kind.
    """
    key = _text(food_key)
    original_text = _text(original)
    en_text = _text(en)
    zh_text = _text(zh)
    if not _has_cjk(zh_text) or _blocked(key, zh_text):
        zh_text = ""
    if original_text and _blocked(key, original_text):
        original_text = ""
    if en_text and _blocked(key, en_text):
        en_text = ""

    seen_exact = {zh_text} if zh_text else set()
    if original_text and _has_cjk(original_text):
        seen_exact.add(original_text)
    seen_latin: set[str] = set()
    if original_text and not _has_cjk(original_text):
        seen_latin.add(original_text.casefold())
    if en_text and not _has_cjk(en_text):
        seen_latin.add(en_text.casefold())

    synonym_texts: list[str] = []
    for item in _items(synonyms):
        text = _text(item)
        if not text or text in seen_exact or _blocked(key, text):
            continue
        if _has_cjk(text):
            seen_exact.add(text)
        else:
            folded = text.casefold()
            if folded in seen_latin:
                continue
            seen_latin.add(folded)
        synonym_texts.append(text)

    rows: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(alias: str, kind: str) -> None:
        if not alias or _blocked(key, alias):
            return
        if kind in {"zh", "zh-Hant"} and not _has_cjk(alias):
            return
        stored = alias
        if kind == "pinyin":
            stored = " ".join(alias.casefold().split())
            if not stored or not all(part.isalpha() for part in stored.split()):
                return
        identity = stored.casefold() if not _has_cjk(stored) else stored
        marker = (kind, identity)
        if marker in seen:
            return
        seen.add(marker)
        rows.append({"food_key": key, "alias": stored, "kind": kind})

    if original_text:
        add(original_text, "original")
    if en_text:
        add(en_text, "en")
    if zh_text:
        add(zh_text, "zh")
    for text in synonym_texts:
        add(text, "synonym")

    chinese: list[str] = []
    seen_chinese: set[str] = set()
    for text in (original_text, zh_text, *synonym_texts):
        if text and _has_cjk(text) and text not in seen_chinese and not _blocked(key, text):
            seen_chinese.add(text)
            chinese.append(text)
    for text in chinese:
        traditional = _to_traditional(text)
        if traditional and _has_cjk(traditional):
            add(traditional, "zh-Hant")
    for text in chinese:
        for spelling in _pinyin_forms(text):
            add(spelling, "pinyin")
    return rows


__all__ = ["aliases_for", "names_for"]
