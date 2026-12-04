"""API tests. No database and no server."""
from decimal import Decimal
import psycopg
import pytest

pytest.importorskip("fastapi")

from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
import laylife.api as api
import laylife.cli as cli
client = TestClient(api.app)

class Box:
    def __init__(self, answer):
        self.answer, self.description, self.rows = answer, None, []
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        return False
    def cursor(self):
        return self
    def execute(self, statement, params=None):
        self.description, self.rows = ("ok",), self.answer(statement, params)
    def fetchall(self):
        return self.rows
def test_routes(monkeypatch):
    def answer(statement, params):
        text = statement if isinstance(statement, str) else ""
        if "pg_extension" in text:
            return []
        if "ANY" in text and "data_sources" in text:
            return [{"code": "tfda", "title": "食品營養成分資料庫"}, {"code": "sr", "title": "FoodData Central SR Legacy"}]
        if not isinstance(statement, str):
            assert statement == cli.build_search_statement(None, None)
            assert params["q"] == "米饭" and params["pat"] == cli.contains_pattern("米饭")
            return [
                {"source_code": "tfda", "food_key": "A0550601", "name_zh": "米饭", "name_original": "白飯", "name_en": "Rice", "state": "熟"},
                {"source_code": "sr", "food_key": 168878, "name_zh": " ", "name_original": None, "name_en": "Rice, cooked", "state": "cooked"},
            ]
        assert isinstance(params["food_key"], str)
        if statement is cli.FOOD_SQL:
            if params["food_key"] != "168878":
                return []
            return [{"source_code": "sr", "food_key": "168878", "name_original": "Rice", "state": "cooked"}]
        if statement is cli.PROVENANCE_SQL:
            return [{"ds_title": "FoodData Central SR Legacy", "version": "2018-04", "official_url": "https://fdc.nal.usda.gov/"}]
        legacy_codes = ["usda:1008", "usda:2048", "usda:2047", "usda:1003", "usda:1004", "usda:1005"]
        expanded_codes = ["usda:1079", "usda:1093", "usda:1092", "usda:1087", "usda:1089", "usda:1162"]
        assert params["codes"] in (legacy_codes, legacy_codes + expanded_codes)
        return [
            {"nutrient_code": "usda:1008", "amount": Decimal("1000.1"), "unit": "kcal", "basis": "per_100g_edible", "name": "Energy"},
            {"nutrient_code": "usda:2048", "amount": Decimal("123.40"), "unit": "kcal", "basis": "per_100g_edible", "name": "Energy (Atwater Specific Factors)"},
            {"nutrient_code": "usda:1003", "amount": Decimal("2.50"), "unit": "g", "basis": "per_100g_edible", "name": "Protein"},
            {"nutrient_code": "usda:1004", "amount": Decimal("-1"), "unit": "g", "basis": "per_100g_edible", "name": "Total lipid (fat)"},
            {"nutrient_code": "usda:1079", "amount": Decimal("2.8"), "unit": "g", "basis": "per_100g_edible", "name": "Fiber, total dietary"},
            {"nutrient_code": "usda:1092", "amount": Decimal("185"), "unit": "mg", "basis": "per_100g_edible", "name": "Potassium, K"},
        ]
    monkeypatch.setattr(api, "connection", lambda: Box(answer))
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/v1/foods", params={"q": "  "}).status_code == 422
    rows = client.get("/v1/foods", params={"q": "米饭", "limit": 20}).json()["results"]
    assert rows[0] == {"source_code": "tfda", "food_key": "A0550601", "name": "米饭", "state": "熟", "source_title": "食品營養成分資料庫"}
    assert rows[1]["food_key"] == "168878" and rows[1]["name"] == "Rice, cooked" and rows[1]["state"] == "cooked" and rows[1]["source_title"] == "FoodData Central SR Legacy"
    body = client.get("/v1/foods/sr/168878").json()
    assert (body["version"], body["official_url"], body["food"]["food_key"]) == ("2018-04", "https://fdc.nal.usda.gov/", "168878")
    assert [(n["key"], n["per_100g"], n["source_nutrient_code"]) for n in body["nutrients"]] == [
        ("energy", "123.40", "usda:2048"), ("protein", "2.50", "usda:1003"), ("fat", None, "usda:1004"), ("carbohydrate", None, None),
    ]
    assert body["nutrients"][0]["label"] == "Energy (Atwater Specific Factors)" and body["nutrients"][0]["unit"] == "kcal"
    assert body["nutrients"][3]["label"] == "Carbohydrate, by difference" and body["nutrients"][3]["unit"] == "g"
    expanded = client.get("/v1/foods/sr/168878", params={"expanded": "true"}).json()["nutrients"]
    assert expanded[:4] == body["nutrients"]
    assert [(n["key"], n["per_100g"], n["unit"]) for n in expanded[4:]] == [
        ("fiber", "2.8", "g"), ("sodium", None, "mg"), ("potassium", "185", "mg"),
        ("calcium", None, "mg"), ("iron", None, "mg"), ("vitamin_c", None, "mg"),
    ]
    assert client.get("/v1/foods/sr/missing").status_code == 404
def test_taiwan_ranges_and_connect(monkeypatch):
    rows = [
        {"nutrient_code": "tw:修正熱量:kcal", "amount": Decimal("9"), "unit": "kcal", "basis": "per_100g_edible", "name": "修正熱量"},
        {"nutrient_code": "tw:熱量:kcal", "amount": Decimal("1000"), "unit": "kcal", "basis": "per_100g_edible", "name": "熱量"},
        {"nutrient_code": "tw:粗蛋白:g", "amount": Decimal("100"), "unit": "g", "basis": "per_100g_edible", "name": "粗蛋白"},
        {"nutrient_code": "tw:粗脂肪:g", "amount": Decimal("100.1"), "unit": "g", "basis": "per_100g_edible", "name": "粗脂肪"},
        {"nutrient_code": "tw:總碳水化合物:g", "amount": Decimal("NaN"), "unit": "g", "basis": "ratio", "name": "總碳水化合物"},
    ]
    got = {item["key"]: item for item in api.nutrients_for("tfda", rows)}
    assert got["energy"] == {"key": "energy", "label": "熱量", "unit": "kcal", "per_100g": "1000", "source_nutrient_code": "tw:熱量:kcal"}
    assert [got[key]["label"] for key in ("protein", "fat", "carbohydrate")] == ["粗蛋白", "粗脂肪", "總碳水化合物"]
    assert got["protein"]["per_100g"] == "100" and got["fat"]["per_100g"] is None and got["carbohydrate"]["per_100g"] is None
    assert api.nutrients_for("tfda", [])[0]["label"] == "熱量" and api._number(1.5) is None and api._number(False) is None
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("API_DATABASE_URL", "postgresql+psycopg://api@127.0.0.1:5432/laylife")
    seen = {}
    class Conn:
        def __init__(self):
            self.isolation_level, self.read_only = None, False
        def rollback(self):
            seen["rollback"] = True
        def close(self):
            seen["closed"] = True
    def connect(dsn, **kwargs):
        seen.update(dsn=dsn, kwargs=kwargs)
        return Conn()
    monkeypatch.setattr(psycopg, "connect", connect)
    with api.connection() as conn:
        assert conn.read_only is True and conn.isolation_level is psycopg.IsolationLevel.REPEATABLE_READ
    assert seen["dsn"] == "postgresql://api@127.0.0.1:5432/laylife"
    assert seen["kwargs"]["connect_timeout"] == 4 and seen["kwargs"]["options"] == "-c statement_timeout=4s"
    assert seen["kwargs"]["row_factory"] is dict_row and seen.get("rollback") and seen.get("closed")
    monkeypatch.delenv("API_DATABASE_URL")
    with pytest.raises(HTTPException) as raised:
        with api.connection():
            pass
    assert raised.value.status_code == 503
