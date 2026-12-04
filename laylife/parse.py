"""Read official food-composition releases into the shared import contract.

SR Legacy and Foundation Foods are delegated to ``laylife.usda``. The TFDA
open-data table (dataset 8543, UTF-8 BOM member ``20_2.csv``) is parsed here.
Numbers are copied from the file. Missing cells stay missing.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path

_ROW_KEY_SEPARATOR = "|"

_ID_COLUMNS = ("整合編號", "整合编号")
_NAME_COLUMNS = ("樣品名稱", "样品名称")
_CATEGORY_COLUMNS = ("食品分類", "食品分类")
_SYNONYM_COLUMNS = ("俗名", "別名", "别名")
_DESCRIPTION_COLUMNS = ("內容物描述", "内容物描述")
_DISCARD_COLUMNS = (
    "廢棄率",
    "废弃率",
    "廢棄率(%)",
    "廢棄率(%)",
    "廢棄率（%）",
    "废弃率(%)",
    "废弃率（%）",
)
_STATUS_COLUMNS = ("樣品狀態", "样品状态")
_NUTRIENT_COLUMNS = ("分析項", "分析项")
_UNIT_COLUMNS = ("含量單位", "含量单位", "單位", "单位")
_VALUE_COLUMNS = (
    "每100克含量",
    "每100公克含量",
    "每百克含量",
    "每100g含量",
)
_ENGLISH_COLUMNS = (
    "英文名稱",
    "英文名称",
    "樣品英文名稱",
    "样品英文名称",
    "英文名",
)
_PORTION_COLUMNS = (
    "每份重量",
    "每單位重量",
    "每份單位重",
    "每單位重",
    "每份重量(克)",
    "每份重量(公克)",
    "每份重量（克）",
    "每份重量（公克）",
    "每單位重量(克)",
    "每單位重量(公克)",
    "每單位重量（克）",
    "每單位重量（公克）",
    "每份重",
)

_OBSERVATION_COLUMNS = frozenset(
    {
        "分析項分類",
        "分析项分类",
        "分析項",
        "分析项",
        "含量單位",
        "含量单位",
        "單位",
        "单位",
        "每100克含量",
        "每100公克含量",
        "每百克含量",
        "每100g含量",
        "樣本數",
        "样品数",
        "樣品數",
        "標準差",
        "标准差",
        "每份含量",
        "每單位含量",
        "每单位含量",
        "最小值",
        "最大值",
        "中位數",
        "中位数",
        "平均值",
    }
)

# Longest tokens first so「生鮮」is not reduced to「生」.
_STATE_PREFIXES = (
    "未加工",
    "生鮮",
    "新鮮",
    "冷凍",
    "冷藏",
    "乾燥",
    "脫水",
    "油炸",
    "水煮",
    "清蒸",
    "發酵",
    "醃漬",
    "腌漬",
    "罐製",
    "熟食",
    "生食",
    "半生",
    "半熟",
    "全生",
    "全熟",
    "加工",
    "生",
    "熟",
    "乾",
    "炸",
    "烤",
    "炒",
    "蒸",
    "煮",
    "煎",
    "滷",
    "燻",
    "熏",
    "燉",
)

_STATUS_BOUNDARIES = frozenset(" \t,，、;；:：/／|｜()（）[]【】-—–－")

_CALCULATED_NUTRIENTS = ("修正熱量", "熱量")

_UNIT_CANONICAL = {
    "mg": "mg",
    "Mg": "mg",
    "MG": "mg",
    "毫克": "mg",
    "g": "g",
    "G": "g",
    "公克": "g",
    "克": "g",
    "ug": "ug",
    "Ug": "ug",
    "UG": "ug",
    "mcg": "ug",
    "Mcg": "ug",
    "MCG": "ug",
    "微克": "ug",
    "\u00b5g": "ug",
    "\u03bcg": "ug",
    "I.U.": "I.U.",
    "I.U": "I.U.",
    "IU": "I.U.",
    "iu": "I.U.",
    "IU.": "I.U.",
    "國際單位": "I.U.",
    "kcal": "kcal",
    "Kcal": "kcal",
    "kCal": "kcal",
    "KCAL": "kcal",
    "大卡": "kcal",
    "千卡": "kcal",
    "kJ": "kJ",
    "KJ": "kJ",
    "kj": "kJ",
    "千焦": "kJ",
    "千焦耳": "kJ",
    "%": "%",
    "％": "%",
}

_DIGIT_TRANSLATION = str.maketrans(
    {
        "０": "0",
        "１": "1",
        "２": "2",
        "３": "3",
        "４": "4",
        "５": "5",
        "６": "6",
        "７": "7",
        "８": "8",
        "９": "9",
        "＋": "+",
        "－": "-",
        "．": ".",
        "Ｐ": "P",
        "Ｍ": "M",
        "Ｓ": "S",
        "ｐ": "p",
        "ｍ": "m",
        "ｓ": "s",
        "／": "/",
        "∕": "/",
    }
)

_DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_GRAM_EXACT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公克|克|[gG])")
_SYNONYM_SPLIT_RE = re.compile(r"[、,，;；|/／｜\n]+")

class _Stream:
    """Re-open the source on every iteration. Rows are not retained."""

    def __init__(self, producer, *args):
        self._producer = producer
        self._args = args

    def __iter__(self) -> Iterator[dict]:
        return self._producer(*self._args)

def read_dataset(code: str, path: str | Path, index_dir: str | Path) -> tuple:
    """Return ``(foods, nutrients, observations, portions, aliases)``.

    ``sr`` and ``foundation`` are read by ``laylife.usda.read_usda``. ``tfda``
    is read from the local CSV or from a zip that contains ``20_2.csv``.
    """
    if code in ("sr", "foundation"):
        from .usda import read_usda

        return read_usda(code, path, index_dir)
    if code != "tfda":
        raise ValueError(f"unsupported data source: {code}")
    location = Path(path)
    index = Path(index_dir)
    return (
        _Stream(_iter_foods, location, index),
        _Stream(_iter_nutrients, location),
        _Stream(_iter_observations, location),
        _Stream(_iter_portions, location),
        _Stream(_iter_aliases, location, index),
    )

@contextmanager
def _open_text(path: Path):
    if path.is_dir():
        with _find_dir_csv(path).open("r", encoding="utf-8-sig", newline="") as handle:
            yield handle
        return
    if not path.is_file():
        raise FileNotFoundError(path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            yield handle
        return
    if suffix == ".zip" or zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            with archive.open(_zip_csv_member(archive), "r") as raw:
                with io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as handle:
                    yield handle
        return
    raise ValueError(f"unsupported TFDA path: {path}")

def _find_dir_csv(folder: Path) -> Path:
    direct = folder / "20_2.csv"
    if direct.is_file():
        return direct
    matches = [item for item in folder.rglob("20_2.csv") if item.is_file()]
    if not matches:
        raise FileNotFoundError(f"no 20_2.csv under {folder}")
    matches.sort(key=lambda item: (len(item.parts), str(item)))
    return matches[0]

def _zip_csv_member(archive: zipfile.ZipFile) -> str:
    matches = [
        name
        for name in archive.namelist()
        if not name.endswith("/") and name.lower().endswith("20_2.csv")
    ]
    if not matches:
        raise FileNotFoundError("TFDA archive has no 20_2.csv member")
    matches.sort(key=lambda name: (name.count("/"), len(name), name))
    return matches[0]

def _header_names(header: list[str]) -> list[str | None]:
    seen: set[str] = set()
    names: list[str | None] = []
    for cell in header:
        name = cell.replace("\ufeff", "").strip()
        if not name or name in seen:
            names.append(None)
            continue
        seen.add(name)
        names.append(name)
    return names

def _require_columns(present: set[str]) -> None:
    required = (
        ("food key", _ID_COLUMNS),
        ("food name", _NAME_COLUMNS),
        ("nutrient", _NUTRIENT_COLUMNS),
    )
    missing = [label for label, options in required if not any(name in present for name in options)]
    if missing:
        raise ValueError("TFDA CSV missing required columns: " + ", ".join(missing))
    if not any(name in present for name in _VALUE_COLUMNS):
        raise ValueError("TFDA CSV missing the per-100g value column")

def _iter_rows(path: Path) -> Iterator[dict[str, str]]:
    with _open_text(path) as handle:
        reader = csv.reader(handle)
        try:
            header = next(reader)
        except StopIteration as exc:
            raise ValueError("TFDA CSV is empty") from exc
        names = _header_names(header)
        _require_columns({name for name in names if name})
        for record in reader:
            if not record or not any(cell.strip() for cell in record):
                continue
            row: dict[str, str] = {}
            for index, name in enumerate(names):
                if name is None:
                    continue
                row[name] = record[index] if index < len(record) else ""
            yield row

def _pick(row: dict[str, str], names: tuple[str, ...]) -> str:
    for name in names:
        if name in row:
            return row[name]
    return ""

def _first_column(row: dict[str, str], names: tuple[str, ...]) -> str | None:
    for name in names:
        if name in row:
            return name
    return None

def _clean(value: str) -> str | None:
    text = value.strip()
    return text or None

def _food_key(row: dict[str, str]) -> str | None:
    return _clean(_pick(row, _ID_COLUMNS))

def _normalize_digits(text: str) -> str:
    return text.translate(_DIGIT_TRANSLATION)

def _canonical_unit(raw_unit: str) -> str | None:
    text = raw_unit.strip()
    if text == "":
        return None
    return _UNIT_CANONICAL.get(text, text)

def _is_calculated(name: str) -> bool:
    for base in _CALCULATED_NUTRIENTS:
        if name == base:
            return True
        if not name.startswith(base):
            continue
        rest = name[len(base) :].strip()
        if len(rest) >= 2 and rest[0] in "(（" and rest[-1] in ")）":
            return True
    return False

def _is_pms_ratio(name: str, raw_unit: str) -> bool:
    if raw_unit.strip() != "":
        return False
    compact = re.sub(r"[\s　]+", "", _normalize_digits(name)).upper()
    if "P/M/S" in compact:
        return True
    return compact in {"P/S", "P/S比", "P/S比值"} or compact.endswith(("P/S", "P/S比", "P/S比值"))

def _basis(name: str, raw_unit: str) -> str:
    if _is_pms_ratio(name, raw_unit):
        return "ratio"
    return "per_100g_edible"

def _interpret(name: str, raw_unit: str, original_value: str) -> tuple[Decimal | None, str, str | None, str]:
    """Return amount, value_status, method, and basis for one source cell.

    Zeros keep the parsed source magnitude. They are never marked measured.
    A non-decimal cell, including a P/M/S ratio, has no scalar amount.
    Explicit trace and below tokens use adapters.tfda.classify_amount when
    that helper is available. Ordinary ratios stay non-scalar. A missing
    classifier method falls back to the source method.
    """
    basis = _basis(name, raw_unit)
    calculated = _is_calculated(name)
    if original_value.strip() == "":
        return None, "missing", None, basis
    normalized = _normalize_digits(original_value.strip())
    if _DECIMAL_RE.fullmatch(normalized):
        try:
            amount = Decimal(normalized)
        except InvalidOperation:
            amount = None
        else:
            if amount == 0:
                method = "calculated" if calculated else "unknown"
                return amount, "reported_zero", method, basis
            method = "calculated" if calculated else "source_reported"
            return amount, "reported", method, basis
    if basis != "ratio":
        try:
            from adapters.tfda import classify_amount
        except ImportError:
            classified = None
        else:
            classified = classify_amount(normalized)
        if isinstance(classified, str) and classified:
            method = "calculated" if calculated else "source_reported"
            return None, classified, method, basis
        if isinstance(classified, (tuple, list)) and len(classified) >= 2:
            amount, value_status = classified[0], classified[1]
            if isinstance(value_status, str) and value_status:
                supplied = classified[2] if len(classified) > 2 else None
                if isinstance(supplied, str) and supplied:
                    method = supplied
                else:
                    method = "calculated" if calculated else "source_reported"
                return amount, value_status, method, basis
    method = "calculated" if calculated else "source_reported"
    return None, "non_scalar", method, basis

def _edible_fraction(raw_discard: str) -> Decimal | None:
    text = _normalize_digits(raw_discard.strip())
    if text == "":
        return None
    if text[-1:] in {"%", "％"}:
        text = text[:-1].strip()
    if not _DECIMAL_RE.fullmatch(text):
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    if number < 0 or number > 100:
        return None
    return (Decimal("100") - number) / Decimal("100")

def _strip_boundaries(text: str) -> str:
    start = 0
    end = len(text)
    while start < end and text[start] in _STATUS_BOUNDARIES:
        start += 1
    while end > start and text[end - 1] in _STATUS_BOUNDARIES:
        end -= 1
    return text[start:end].strip()

def _split_status(status: str) -> tuple[str | None, str | None]:
    text = status.strip()
    if text == "":
        return None, None
    for prefix in _STATE_PREFIXES:
        if text == prefix:
            return prefix, None
        if text.startswith(prefix) and text[len(prefix)] in _STATUS_BOUNDARIES:
            rest = _strip_boundaries(text[len(prefix) :])
            return prefix, rest or None
    return None, text

_SAMPLE_STATE_RE = re.compile(
    r"樣品狀態\s*[:：]\s*(生|熟)(?=\s*(?:[,，;；、。]|$))"
)
_SAMPLE_STATE_VALUES = {"生": "raw", "熟": "cooked"}


def _explicit_sample_state(text: str | None) -> str | None:
    """Return raw/cooked for an explicit traditional ``樣品狀態`` marker only."""
    if not text:
        return None
    match = _SAMPLE_STATE_RE.search(text)
    if match is None:
        return None
    return _SAMPLE_STATE_VALUES[match.group(1)]


def _state_and_description(row: dict[str, str]) -> tuple[str | None, str | None]:
    content = _clean(_pick(row, _DESCRIPTION_COLUMNS))
    status_text = _pick(row, _STATUS_COLUMNS).strip()
    state = _explicit_sample_state(content)
    if state is None:
        state = _explicit_sample_state(status_text)
    if state is None and status_text in _SAMPLE_STATE_VALUES:
        state = _SAMPLE_STATE_VALUES[status_text]
    if content is not None:
        return state, content
    if status_text in _SAMPLE_STATE_VALUES:
        return state, None
    return state, _clean(status_text)

def _parse_grams(text: str) -> Decimal | None:
    """Accept only an entire cell that is a positive gram weight.

    Blank and ``0克`` are not portions. Prose and ranges are not inferred.
    """
    normalized = _normalize_digits(text.strip())
    if normalized == "":
        return None
    match = _GRAM_EXACT_RE.fullmatch(normalized)
    if match is None:
        return None
    try:
        grams = Decimal(match.group(1))
    except InvalidOperation:
        return None
    if grams <= 0:
        return None
    return grams

def _portion_cell(row: dict[str, str]) -> tuple[str, str] | None:
    column = _first_column(row, _PORTION_COLUMNS)
    if column is None:
        return None
    original = row[column]
    if _parse_grams(original) is None:
        return None
    return column, original

def _is_observation_column(name: str) -> bool:
    return name in _OBSERVATION_COLUMNS or name.startswith("每100") or name.startswith("每百")

def _food_raw(row: dict[str, str], portion: tuple[str, str] | None) -> dict[str, str]:
    raw = dict(row)
    if portion is not None:
        column, original = portion
        if raw.get(column, "").strip() == "":
            raw[column] = original
    return raw

def _split_synonyms(text: str) -> list[str]:
    if text.strip() == "":
        return []
    return [part.strip() for part in _SYNONYM_SPLIT_RE.split(text) if part.strip()]

_T2S = None


def _simplified(text: str) -> str:
    """Simplify Traditional Chinese with the module OpenCC t2s singleton."""
    global _T2S
    if text == "":
        return ""
    if _T2S is None:
        from opencc import OpenCC

        _T2S = OpenCC("t2s")
    converted = _T2S.convert(text).strip()
    return converted or text


def _identity(
    food_key: str,
    row: dict[str, str],
    index_dir: Path,
) -> tuple[str, str | None, str | None, list[str]]:
    from .searchnames import names_for

    original = _pick(row, _NAME_COLUMNS).strip()
    zh, extra = names_for("tfda", food_key, original, index_dir)
    zh_text: str | None
    if isinstance(zh, str) and zh.strip():
        zh_text = _simplified(zh.strip())
    elif original:
        zh_text = _simplified(original)
    else:
        zh_text = None
    if zh_text == "":
        zh_text = None
    english = _clean(_pick(row, _ENGLISH_COLUMNS))
    synonyms: list[str] = []
    seen: set[str] = set()
    extra_items: list[object]
    if isinstance(extra, str):
        extra_items = list(_split_synonyms(extra))
    else:
        extra_items = list(extra or ())
    for item in [*_split_synonyms(_pick(row, _SYNONYM_COLUMNS)), *extra_items]:
        alias = str(item).strip()
        if alias == "" or alias in seen:
            continue
        seen.add(alias)
        synonyms.append(alias)
        simplified = _simplified(alias)
        if simplified and simplified not in seen:
            seen.add(simplified)
            synonyms.append(simplified)
    if food_key == "A0550601" and original == "白飯":
        for alias in ("米饭", "熟米饭"):
            if alias not in seen:
                seen.add(alias)
                synonyms.append(alias)
    if food_key == "R5000101" and "豆浆" not in seen:
        seen.add("豆浆")
        synonyms.append("豆浆")
    return original, zh_text, english, synonyms

def _nutrient_fields(row: dict[str, str]) -> tuple[str, str, str, str | None]:
    name = _pick(row, _NUTRIENT_COLUMNS).strip()
    raw_unit = _pick(row, _UNIT_COLUMNS)
    unit_key = raw_unit.strip()
    code = f"tw:{name}:{unit_key}"
    return name, unit_key, code, _canonical_unit(unit_key)

def _iter_food_groups(
    path: Path,
) -> Iterator[tuple[str, dict[str, str], tuple[str, str] | None]]:
    """One scan keyed by every food id.

    Official rows are not sorted by food. The first row for a key is the
    core identity and its entire raw data is kept. A positive portion from
    any row of that food is retained. The map holds one entry per food
    (2,213) and each food is yielded once.
    """
    grouped: dict[str, tuple[dict[str, str], tuple[str, str] | None]] = {}
    for row in _iter_rows(path):
        key = _food_key(row)
        if key is None:
            continue
        found = _portion_cell(row)
        current = grouped.get(key)
        if current is None:
            grouped[key] = (dict(row), found)
            continue
        identity, portion = current
        if portion is None and found is not None:
            grouped[key] = (identity, found)
    for key, (identity, portion) in grouped.items():
        yield key, identity, portion

def _iter_foods(path: Path, index_dir: Path) -> Iterator[dict]:
    for food_key, row, portion in _iter_food_groups(path):
        original, zh_text, english, _synonyms = _identity(food_key, row, index_dir)
        state, description = _state_and_description(row)
        yield {
            "food_key": food_key,
            "name_original": original,
            "name_zh": zh_text,
            "name_en": english,
            "category": _clean(_pick(row, _CATEGORY_COLUMNS)),
            "state": state,
            "description": description,
            "edible_fraction": _edible_fraction(_pick(row, _DISCARD_COLUMNS)),
            "raw": _food_raw(row, portion),
        }

def _iter_nutrients(path: Path) -> Iterator[dict]:
    seen: set[str] = set()
    for row in _iter_rows(path):
        if _food_key(row) is None:
            continue
        name, unit_key, code, unit = _nutrient_fields(row)
        if code in seen:
            continue
        seen.add(code)
        yield {
            "source_nutrient_key": code,
            "nutrient_code": code,
            "name": name,
            "unit": unit,
            "source_name": name,
            "source_unit": unit_key,
        }

def _iter_observations(path: Path) -> Iterator[dict]:
    for row in _iter_rows(path):
        food_key = _food_key(row)
        if food_key is None:
            continue
        name, unit_key, code, unit = _nutrient_fields(row)
        original_value = _pick(row, _VALUE_COLUMNS)
        amount, value_status, method, basis = _interpret(name, unit_key, original_value)
        yield {
            "food_key": food_key,
            "row_key": f"{name}{_ROW_KEY_SEPARATOR}{unit_key}",
            "source_nutrient_key": code,
            "nutrient_code": code,
            "raw_value": original_value if original_value != "" else None,
            "raw_unit": unit_key,
            "amount": amount,
            "unit": unit,
            "value_status": value_status,
            "method": method,
            "basis": basis,
            "raw": dict(row),
        }

def _iter_portions(path: Path) -> Iterator[dict]:
    for food_key, _row, portion in _iter_food_groups(path):
        if portion is None:
            continue
        column, original = portion
        grams = _parse_grams(original)
        if grams is None:
            continue
        yield {
            "food_key": food_key,
            "portion_key": original.strip(),
            "label": original,
            "grams": grams,
            "raw": {column: original},
        }

def _iter_aliases(path: Path, index_dir: Path) -> Iterator[dict]:
    from .searchnames import aliases_for

    for food_key, row, _portion in _iter_food_groups(path):
        original, zh_text, english, synonyms = _identity(food_key, row, index_dir)
        for alias in aliases_for(food_key, original, zh_text, english, synonyms):
            emitted = dict(alias)
            emitted["food_key"] = str(emitted.get("food_key") or food_key)
            yield emitted

__all__ = ["read_dataset"]
