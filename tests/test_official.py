"""Official data/raw archives via stdlib csv and json, then the public readers."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pytest

from laylife.parse import read_dataset
from laylife.searchnames import aliases_for, names_for
from laylife.units import convert, per_100g

DATA = Path(__file__).resolve().parents[1] / "data"
RAW, INDEX = DATA / "raw", DATA / "index"
SR = RAW / "FoodData_Central_sr_legacy_food_csv_2018-04.zip"
FJSON = RAW / "FoodData_Central_foundation_food_json_2026-10-29.zip"
TFDA = RAW / "TFDA_8543_2026-12-04.zip"
SAMPLES = set("168877 168878 171287 171077 168249 171790 171265 172449 170379 168462 170457 171688 173944 168482 169705 172430".split())
RAW_RICE = "Rice, white, long-grain, regular, raw, enriched"
COOKED_RICE = "Rice, white, long-grain, regular, enriched, cooked"


@contextmanager
def _text(path, match):
    with zipfile.ZipFile(path) as bundle:
        names = [
            item.filename for item in bundle.infolist()
            if item.file_size and (
                Path(item.filename).name.lower().endswith(match) if match.startswith(".")
                else Path(item.filename).name.lower() == match
            )
        ]
        if len(names) != 1:
            raise AssertionError(f"{path.name} {match}: {names}")
        with bundle.open(names[0]) as raw:
            yield io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")


def _id(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Decimal):
        return str(int(value.to_integral_value()))
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return ""


def _lit(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        return format(Decimal(str(value)), "f")
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    return str(value).strip() or None


def _sample(value):
    token = "_".join(str(value or "").strip().lower().replace("-", " ").replace("_", " ").split())
    return token.startswith("sample") or "sub_sample" in token or token in {
        "agricultural_acquisition", "market_acquisition", "subsample",
    }


def _field(row, names):
    for name in names:
        if name in row and row[name] is not None:
            return str(row[name])
    return ""


def _parsed(code, path):
    foods, _nutrients, observations, _portions, _aliases = read_dataset(code, path, INDEX)
    return list(foods), list(observations)


def _sr_cells():
    cells = []
    with _text(SR, "food_nutrient.csv") as handle:
        for row in csv.DictReader(handle):
            food = _id(row.get("fdc_id"))
            if food in SAMPLES:
                cells.append((food, _id(row.get("nutrient_id")), _lit(row.get("amount"))))
    return cells


def _foundation_json():
    with _text(FJSON, ".json") as handle:
        payload = json.load(handle, parse_float=Decimal)
    foods, cells, seen = set(), [], set()
    for food in payload["FoundationFoods"]:
        if _sample(food.get("dataType")) or _sample(food.get("data_type")):
            continue
        key = _id(food.get("fdcId"))
        foods.add(key)
        for item in food.get("foodNutrients") or []:
            row_id = _id(item.get("id"))
            if row_id in seen:
                continue
            seen.add(row_id)
            nutrient = item.get("nutrient") or {}
            cells.append((row_id, key, _id(nutrient.get("id")), _lit(item.get("amount"))))
    return foods, cells


def test_sr_sample_nutrient_values():
    expected = _sr_cells()
    _foods, observations = _parsed("sr", SR)
    got = [(obs["food_key"], obs["source_nutrient_key"], _lit(obs["raw_value"])) for obs in observations if obs["food_key"] in SAMPLES]
    assert len(expected) == len(got) == 1686 and sorted(got) == sorted(expected)


def test_foundation_counts_and_values():
    foods, cells = _foundation_json()
    parsed, observations = _parsed("foundation", FJSON)
    got = [(obs["row_key"], obs["food_key"], obs["source_nutrient_key"], _lit(obs["raw_value"])) for obs in observations]
    assert len(foods) == 424 and len(cells) == 22138 and sum(cell[-1] is None for cell in cells) == 30
    assert {item["food_key"] for item in parsed} == foods and sorted(got) == sorted(cells)
    assert sum(obs["value_status"] == "reported_zero_unresolved" and Decimal(str(obs["raw_value"])) == 0 for obs in observations) == 5137
    assert sum(obs["value_status"] == "not_reported" for obs in observations) == 30


def test_tfda_archive_and_cooked_rice():
    ids, rows, blank, sample = set(), 0, 0, None
    with _text(TFDA, "20_2.csv") as handle:
        for row in csv.DictReader(handle):
            food = _field(row, ("整合編號", "整合编号")).strip()
            if not food:
                continue
            rows += 1
            ids.add(food)
            blank += _field(row, ("每100克含量", "每100公克含量", "每百克含量", "每100g含量")).strip() == ""
            if food == "A0550601" and sample is None:
                sample = row
    parsed, observations = _parsed("tfda", TFDA)
    food = next(item for item in parsed if item["food_key"] == "A0550601")
    name = _field(sample, ("樣品名稱", "样品名称")).strip()
    described = _field(sample, ("內容物描述", "内容物描述"))
    assert sample is not None and len(ids) == 2213 and rows == 230152 and blank == 65196
    assert {item["food_key"] for item in parsed} == ids and len(observations) == 230152
    assert sum(obs["raw_value"] in (None, "") for obs in observations) == 65196
    assert food["name_original"] == name and any("\u4e00" <= ch <= "\u9fff" for ch in name)
    assert "樣品狀態:熟" in described and food["state"] == "cooked"


def test_raw_and_cooked_search_keys_differ():
    raw_zh, raw_syn = names_for("sr", "168877", RAW_RICE, INDEX)
    cooked_zh, cooked_syn = names_for("sr", "168878", COOKED_RICE, INDEX)
    raw_rows = aliases_for("168877", RAW_RICE, raw_zh, RAW_RICE, raw_syn)
    cooked_rows = aliases_for("168878", COOKED_RICE, cooked_zh, COOKED_RICE, cooked_syn)
    raw_alias = {row["alias"] for row in raw_rows}
    cooked_alias = {row["alias"] for row in cooked_rows}
    assert {row["food_key"] for row in raw_rows} == {"168877"} and {row["food_key"] for row in cooked_rows} == {"168878"}
    assert raw_alias.isdisjoint(cooked_alias) and "生米" in raw_alias and "熟米饭" in cooked_alias and raw_zh != cooked_zh


def test_decimal_mass_kcal_iu_and_portions():
    assert convert(Decimal("1"), "g", "mg") == Decimal("1000") and convert(Decimal("1"), "g", "ug") == Decimal("1000000")
    assert convert(Decimal("1"), "kcal", "kJ") == Decimal("4.184") and convert(Decimal("4.184"), "kJ", "kcal") == Decimal("1")
    assert convert(Decimal("40"), "IU", "µg", definition="vitamin_D") == Decimal("1")
    for definition in (None, "vitamin_A", "RE", "RAE", "vitamin_E", "DFE"):
        with pytest.raises(ValueError):
            convert(Decimal("1"), "IU", "ug", **({} if definition is None else {"definition": definition}))
    assert per_100g(Decimal("25"), Decimal("50")) == Decimal("50")
    assert per_100g(Decimal("1"), "80 g") == Decimal("1.25")
    for portion in (Decimal("0"), "0 g", "1 cup", "2 tbsp", "50 mg"):
        with pytest.raises(ValueError):
            per_100g(Decimal("10"), portion)
