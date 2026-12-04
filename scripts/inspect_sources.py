"""Read-only inspection of the local USDA archives. Prints measured schema facts."""

from __future__ import annotations

import csv
import hashlib
import json
import zipfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"

ARCHIVES = [
    "FoodData_Central_sr_legacy_food_csv_2018-04.zip",
    "FoodData_Central_foundation_food_csv_2026-10-29.zip",
    "FoodData_Central_foundation_food_csv_2026-04-30.zip",
    "FoodData_Central_foundation_food_json_2026-10-29.zip",
]

SAMPLE_IDS = {
    "168877",
    "168878",
    "171287",
    "171077",
    "168249",
    "171790",
    "171265",
    "172449",
    "170379",
    "168462",
    "170457",
    "171688",
    "173944",
    "168482",
    "169705",
    "172430",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def open_text(zf: zipfile.ZipFile, name: str):
    return zf.open(name)


def member_name(names: list[str], suffix: str) -> str | None:
    matches = [name for name in names if name.endswith(suffix) and not name.endswith("/")]
    if not matches:
        return None
    matches.sort(key=len)
    return matches[0]


def csv_header_and_count(zf: zipfile.ZipFile, name: str) -> tuple[list[str], int]:
    with zf.open(name) as raw:
        text = (line.decode("utf-8-sig") for line in raw)
        reader = csv.reader(text)
        header = next(reader)
        count = sum(1 for _ in reader)
    return header, count


def main() -> None:
    for filename in ARCHIVES:
        path = RAW / filename
        print("=" * 80)
        print(filename)
        print("bytes", path.stat().st_size)
        print("sha256", sha256(path))
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            print("crc_bad_member", bad)
            names = zf.namelist()
            print("members", len(names))
            for name in names:
                info = zf.getinfo(name)
                print(f"  {name} {info.file_size}")
            if filename.endswith(".json.zip"):
                inspect_json(zf, names)
            else:
                inspect_csv_zip(zf, names, filename)


def inspect_csv_zip(zf: zipfile.ZipFile, names: list[str], filename: str) -> None:
    interesting = [
        "food.csv",
        "food_nutrient.csv",
        "nutrient.csv",
        "food_nutrient_derivation.csv",
        "food_category.csv",
        "food_portion.csv",
        "measure_unit.csv",
        "foundation_food.csv",
        "sr_legacy_food.csv",
        "food_nutrient_source.csv",
        "food_attribute.csv",
        "food_attribute_type.csv",
        "input_food.csv",
        "sub_sample_food.csv",
        "sub_sample_result.csv",
        "sample_food.csv",
        "acquisition_sample.csv",
        "agricultural_acquisition.csv",
        "market_acquisition.csv",
    ]
    present = {}
    for suffix in interesting:
        member = member_name(names, suffix)
        present[suffix] = member
        if member is None:
            print("MISSING", suffix)
            continue
        header, count = csv_header_and_count(zf, member)
        print(f"TABLE {suffix} rows={count}")
        print("  columns:", ",".join(header))
    if filename.startswith("FoodData_Central_sr_legacy"):
        inspect_sr(zf, names)
    if "2026-04-30" in filename:
        inspect_foundation_csv(zf, names)


def inspect_sr(zf: zipfile.ZipFile, names: list[str]) -> None:
    food = member_name(names, "food.csv")
    nutrient = member_name(names, "nutrient.csv")
    food_nutrient = member_name(names, "food_nutrient.csv")
    derivation = member_name(names, "food_nutrient_derivation.csv")
    legacy = member_name(names, "sr_legacy_food.csv")
    assert food and nutrient and food_nutrient and derivation and legacy

    foods: dict[str, str] = {}
    data_types: Counter[str] = Counter()
    with zf.open(food) as raw:
        reader = csv.DictReader((line.decode("utf-8-sig") for line in raw))
        for row in reader:
            foods[row["fdc_id"]] = row["description"]
            data_types[row["data_type"]] += 1
    print("sr data_types", dict(data_types))
    print("SAMPLE_FOODS")
    for fdc_id in sorted(SAMPLE_IDS, key=int):
        print(f"  {fdc_id}|{foods.get(fdc_id, 'MISSING')}")

    legacy_ids = set()
    with zf.open(legacy) as raw:
        reader = csv.DictReader((line.decode("utf-8-sig") for line in raw))
        legacy_header = reader.fieldnames
        for row in reader:
            legacy_ids.add(row["fdc_id"])
    print("sr_legacy_food ids", len(legacy_ids), "overlap food", len(legacy_ids & set(foods)))
    print("legacy header", legacy_header)

    print("DERIVATIONS")
    with zf.open(derivation) as raw:
        reader = csv.DictReader((line.decode("utf-8-sig") for line in raw))
        for row in reader:
            print(f"  {row['id']}|{row['code']}|{row['description']}")

    print("NUTRIENT_NAMES")
    with zf.open(nutrient) as raw:
        reader = csv.DictReader((line.decode("utf-8-sig") for line in raw))
        for row in reader:
            name = row["name"]
            interesting_name = any(
                token in name.lower()
                for token in (
                    "energy",
                    "vitamin a",
                    "vitamin d",
                    "vitamin e",
                    "folate",
                    "folic",
                    "niacin",
                    "carbohydrate",
                    "fiber",
                    "sugar",
                    "cholesterol",
                    "fatty",
                    "protein",
                    "water",
                    "starch",
                    "retinol",
                    "carotene",
                    "choline",
                    "amino",
                )
            )
            if interesting_name:
                print(f"  {row['id']}|{row.get('nutrient_nbr')}|{row['unit_name']}|{name}")

    null_amount = 0
    zero_amount = 0
    negative = 0
    total = 0
    dupes = 0
    seen: set[tuple[str, str]] = set()
    loq_col = None
    with zf.open(food_nutrient) as raw:
        reader = csv.DictReader((line.decode("utf-8-sig") for line in raw))
        loq_col = "loq" in (reader.fieldnames or [])
        for row in reader:
            total += 1
            key = (row["fdc_id"], row["nutrient_id"])
            if key in seen:
                dupes += 1
            seen.add(key)
            amount = row["amount"].strip()
            if amount == "":
                null_amount += 1
            else:
                value = float(amount)
                if value == 0:
                    zero_amount += 1
                elif value < 0:
                    negative += 1
    print(
        "food_nutrient total",
        total,
        "null_amount",
        null_amount,
        "zero",
        zero_amount,
        "negative",
        negative,
        "dupes",
        dupes,
        "has_loq",
        loq_col,
    )


def inspect_foundation_csv(zf: zipfile.ZipFile, names: list[str]) -> None:
    food = member_name(names, "food.csv")
    foundation = member_name(names, "foundation_food.csv")
    food_nutrient = member_name(names, "food_nutrient.csv")
    assert food and foundation and food_nutrient
    types: Counter[str] = Counter()
    food_ids = set()
    with zf.open(food) as raw:
        reader = csv.DictReader((line.decode("utf-8-sig") for line in raw))
        for row in reader:
            types[row["data_type"]] += 1
            food_ids.add(row["fdc_id"])
    foundation_ids = set()
    with zf.open(foundation) as raw:
        reader = csv.DictReader((line.decode("utf-8-sig") for line in raw))
        print("foundation_food columns", reader.fieldnames)
        for row in reader:
            foundation_ids.add(row["fdc_id"])
    print("april food data_types", dict(types))
    print("foundation ids", len(foundation_ids), "food ids", len(food_ids))
    print("foundation ids missing from food", len(foundation_ids - food_ids))
    print("food ids not in foundation", len(food_ids - foundation_ids))

    null_amount = 0
    zero_amount = 0
    loq_present = 0
    loq_and_null = 0
    loq_and_zero = 0
    loq_and_value = 0
    total = 0
    foundation_rows = 0
    with zf.open(food_nutrient) as raw:
        reader = csv.DictReader((line.decode("utf-8-sig") for line in raw))
        print("food_nutrient columns", reader.fieldnames)
        for row in reader:
            total += 1
            amount = row["amount"].strip()
            loq = (row.get("loq") or "").strip()
            if row["fdc_id"] in foundation_ids:
                foundation_rows += 1
            if amount == "":
                null_amount += 1
            elif float(amount) == 0:
                zero_amount += 1
            if loq:
                loq_present += 1
                if amount == "":
                    loq_and_null += 1
                elif float(amount) == 0:
                    loq_and_zero += 1
                else:
                    loq_and_value += 1
    print(
        "april nutrient rows",
        total,
        "on foundation ids",
        foundation_rows,
        "null",
        null_amount,
        "zero",
        zero_amount,
        "loq",
        loq_present,
        "loq_null",
        loq_and_null,
        "loq_zero",
        loq_and_zero,
        "loq_value",
        loq_and_value,
    )


def inspect_json(zf: zipfile.ZipFile, names: list[str]) -> None:
    member = next(name for name in names if name.endswith(".json"))
    with zf.open(member) as raw:
        payload = json.load(raw)
    print("json top keys", list(payload)[:20] if isinstance(payload, dict) else type(payload))
    if isinstance(payload, dict):
        foods = payload.get("FoundationFoods") or payload.get("foundationFoods")
        if foods is None:
            for key, value in payload.items():
                print(" key", key, type(value).__name__, len(value) if hasattr(value, "__len__") else "")
            return
    else:
        foods = payload
    print("foundation foods", len(foods))
    ids = [str(item.get("fdcId")) for item in foods]
    print("distinct fdc", len(set(ids)))
    nutrient_rows = 0
    null_amount = 0
    zero_amount = 0
    loq_present = 0
    loq_and_null = 0
    loq_and_zero = 0
    loq_and_value = 0
    keys = Counter()
    nutrient_keys = Counter()
    derivation_codes = Counter()
    sample_keys = Counter()
    first = foods[0]
    print("food keys", sorted(first.keys()))
    nutrients = first.get("foodNutrients") or []
    if nutrients:
        print("nutrient keys", sorted(nutrients[0].keys()))
        print("nutrient sample", json.dumps(nutrients[0], ensure_ascii=False)[:1500])
    if first.get("foodPortions"):
        print("portion sample", json.dumps(first["foodPortions"][0], ensure_ascii=False)[:800])
    for item in foods:
        keys.update(item.keys())
        for nutrient in item.get("foodNutrients") or []:
            nutrient_rows += 1
            nutrient_keys.update(nutrient.keys())
            amount = nutrient.get("amount", None)
            loq = nutrient.get("loq", None)
            if amount is None:
                null_amount += 1
            elif amount == 0:
                zero_amount += 1
            if loq not in (None, ""):
                loq_present += 1
                if amount is None:
                    loq_and_null += 1
                elif amount == 0:
                    loq_and_zero += 1
                else:
                    loq_and_value += 1
            derivation = nutrient.get("foodNutrientDerivation") or nutrient.get("derivation") or {}
            if isinstance(derivation, dict):
                derivation_codes[derivation.get("code") or ""] += 1
        for sample in item.get("inputFoods") or []:
            sample_keys.update(sample.keys())
    print("all food keys", dict(keys))
    print("all nutrient keys", dict(nutrient_keys))
    print(
        "json nutrient rows",
        nutrient_rows,
        "null",
        null_amount,
        "zero",
        zero_amount,
        "loq",
        loq_present,
        "loq_null",
        loq_and_null,
        "loq_zero",
        loq_and_zero,
        "loq_value",
        loq_and_value,
    )
    print("derivation codes", derivation_codes.most_common(30))
    print("inputFood keys", dict(sample_keys))


if __name__ == "__main__":
    main()
