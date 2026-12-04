"""Verify the HTTP API and one day of food portions against the pinned archives."""

import csv
import io
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

import httpx


ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
MENU = [("tfda", "A0550601", 150), ("sr", "171077", 100), ("sr", "170379", 100)]
TFDA_KEYS = {"熱量": "energy", "粗蛋白": "protein", "粗脂肪": "fat", "總碳水化合物": "carbohydrate"}
USDA_KEYS = {"1008": "energy", "1003": "protein", "1004": "fat", "1005": "carbohydrate"}


def original_values():
    reference = defaultdict(dict)
    with ZipFile(RAW / "TFDA_8543_2026-12-04.zip") as archive, archive.open("20_2.csv") as source:
        for row in csv.DictReader(io.TextIOWrapper(source, encoding="utf-8-sig")):
            if row["整合編號"] == "A0550601" and row["分析項"] in TFDA_KEYS:
                reference["tfda", "A0550601"][TFDA_KEYS[row["分析項"]]] = Decimal(row["每100克含量"].strip())
    with ZipFile(RAW / "FoodData_Central_sr_legacy_food_csv_2018-04.zip") as archive:
        member = next(name for name in archive.namelist() if name.endswith("/food_nutrient.csv"))
        with archive.open(member) as source:
            for row in csv.DictReader(io.TextIOWrapper(source, encoding="utf-8-sig")):
                if row["fdc_id"] in {"171077", "170379"} and row["nutrient_id"] in USDA_KEYS:
                    reference["sr", row["fdc_id"]][USDA_KEYS[row["nutrient_id"]]] = Decimal(row["amount"])
    return reference


def verify(base_url):
    reference = original_values()
    totals = defaultdict(Decimal)
    entries = []
    with httpx.Client(base_url=base_url, timeout=10) as client:
        assert client.get("/health").raise_for_status().json()["status"] == "ok"
        for source, food, grams in MENU:
            item = client.get(f"/v1/foods/{source}/{food}").raise_for_status().json()
            values = {nutrient["key"]: Decimal(nutrient["per_100g"]) for nutrient in item["nutrients"]}
            assert len(values) == 4 and values == reference[source, food], item["food"]
            assert item["version"] and item["official_url"].startswith("https://")
            scaled = {key: value * grams / 100 for key, value in values.items()}
            for key, amount in scaled.items():
                totals[key] += amount
            entries.append({"source_code": source, "food_key": food, "grams": grams, "snapshot": item})
        expected = {"energy": Decimal("428.5"), "protein": Decimal("29.97"),
                    "fat": Decimal("3.44"), "carbohydrate": Decimal("68.14")}
        assert totals == expected, totals
        searches = {}
        for term, key in {"韭菜": "E2600201", "土豆": "B0700201", "生鸡胸肉": "171077",
                          "米饭": "A0550601", "大白菜": "E3300104"}.items():
            hits = client.get("/v1/foods", params={"q": term}).raise_for_status().json()["results"]
            assert key in {food["food_key"] for food in hits[:5]}, (term, hits[:5])
            if term == "米饭":
                assert "168877" not in {food["food_key"] for food in hits}
            else:
                assert hits[0]["food_key"] == key, (term, hits[0])
            searches[term] = [row["food_key"] for row in hits[:5]]
        assert client.get("/v1/foods/no-source/unknown").status_code == 404
        assert client.get("/v1/foods", params={"q": "米饭", "limit": 1000}).is_client_error
        assert client.post("/v1/foods", json={}).status_code == 405
    return {"entries": entries, "totals": totals, "search_top_five": searches}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--output", type=Path, default=ROOT / "reports" / "phase-two-api.json")
    args = parser.parse_args()
    result = verify(args.url)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps(result["totals"], ensure_ascii=False, default=str))
