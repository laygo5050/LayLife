"""Read-only food queries over the current nutrition releases."""
from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation

from fastapi import FastAPI, HTTPException, Query
from psycopg.rows import dict_row

from laylife.cli import (
    FOOD_SQL,
    PROVENANCE_SQL,
    build_search_statement,
    contains_pattern,
    extension_schema,
    normalize_dsn,
    query_all,
)

app = FastAPI()
_METRICS = (
    ("energy", "kcal", Decimal("1000"), (
        ("usda:1008", "Energy"),
        ("usda:2048", "Energy (Atwater Specific Factors)"),
        ("usda:2047", "Energy (Atwater General Factors)"),
        ("tw:熱量:kcal", "熱量"),
    )),
    ("protein", "g", Decimal("100"), (("usda:1003", "Protein"), ("tw:粗蛋白:g", "粗蛋白"))),
    ("fat", "g", Decimal("100"), (("usda:1004", "Total lipid (fat)"), ("tw:粗脂肪:g", "粗脂肪"))),
    ("carbohydrate", "g", Decimal("100"), (("usda:1005", "Carbohydrate, by difference"), ("tw:總碳水化合物:g", "總碳水化合物"))),
)
_ADDITIONAL_METRICS = (
    ("fiber", "g", Decimal("100"), (("usda:1079", "Fiber, total dietary"), ("tw:膳食纖維:g", "膳食纖維"))),
    ("sodium", "mg", Decimal("100000"), (("usda:1093", "Sodium, Na"), ("tw:鈉:mg", "鈉"))),
    ("potassium", "mg", Decimal("100000"), (("usda:1092", "Potassium, K"), ("tw:鉀:mg", "鉀"))),
    ("calcium", "mg", Decimal("100000"), (("usda:1087", "Calcium, Ca"), ("tw:鈣:mg", "鈣"))),
    ("iron", "mg", Decimal("100000"), (("usda:1089", "Iron, Fe"), ("tw:鐵:mg", "鐵"))),
    ("vitamin_c", "mg", Decimal("100000"), (("usda:1162", "Vitamin C, total ascorbic acid"), ("tw:維生素C:mg", "維生素C"))),
)
_METRIC_SQL = """
SELECT cn.nutrient_code, cn.amount, cn.unit, cn.basis, n.name
FROM public.current_nutrients AS cn
LEFT JOIN public.nutrients AS n ON n.code = cn.nutrient_code
WHERE cn.source_code = %(source)s
  AND cn.food_key = %(food_key)s
  AND cn.nutrient_code = ANY(%(codes)s)
ORDER BY cn.nutrient_code, cn.row_key
"""
_TITLES_SQL = "SELECT code, title FROM public.data_sources WHERE code = ANY(%(codes)s)"

def _url() -> str:
    value = os.environ.get("API_DATABASE_URL", "").strip()
    if not value:
        raise HTTPException(status_code=503, detail="database unavailable")
    return value

class connection:
    def __enter__(self):
        import psycopg
        self.conn = None
        try:
            self.conn = psycopg.connect(
                normalize_dsn(_url()), row_factory=dict_row, connect_timeout=4,
                options="-c statement_timeout=4s", application_name="laylife-api",
            )
            self.conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            self.conn.read_only = True
        except HTTPException:
            raise
        except Exception:
            if self.conn is not None:
                self.conn.close()
            raise HTTPException(status_code=503, detail="database unavailable") from None
        return self.conn

    def __exit__(self, *_args):
        if self.conn is not None:
            try:
                self.conn.rollback()
            finally:
                self.conn.close()
        return False

def _shown(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None

def _clean(value: str, limit: int, strip: bool) -> str:
    text = value.strip() if strip else value
    if "\x00" in value or not value.strip() or len(text) > limit:
        raise HTTPException(status_code=422, detail="invalid request")
    return text

def summary(row: dict, title: object) -> dict:
    key = row.get("food_key")
    name = _shown(row.get("name_zh")) or _shown(row.get("name_original")) or _shown(row.get("name_en"))
    return {
        "source_code": row.get("source_code"),
        "food_key": str(key),
        "name": name,
        "state": row.get("state"),
        "source_title": _shown(title),
    }

def _number(amount: object) -> Decimal | None:
    if isinstance(amount, bool) or amount is None:
        return None
    try:
        number = Decimal(amount) if isinstance(amount, (Decimal, int, str)) else None
    except InvalidOperation:
        return None
    if number is None or not number.is_finite():
        return None
    return Decimal(0) if number == 0 else number

def _metrics(expanded: bool):
    return _METRICS + _ADDITIONAL_METRICS if expanded else _METRICS


def nutrients_for(source: str, rows: list[dict], *, expanded: bool = False) -> list[dict]:
    prefix = "tw:" if source == "tfda" else "usda:"
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        code = row.get("nutrient_code")
        if isinstance(code, str):
            grouped.setdefault(code, []).append(row)
    items = []
    for key, unit, limit, choices in _metrics(expanded):
        picked = per_100g = label = None
        for code, fallback in choices:
            if not code.startswith(prefix):
                continue
            if label is None:
                label = fallback
            for row in grouped.get(code, ()):
                number = _number(row.get("amount"))
                if (
                    number is not None
                    and row.get("basis") == "per_100g_edible"
                    and row.get("unit") == unit
                    and 0 <= number <= limit
                ):
                    picked, per_100g, label = code, format(number, "f"), _shown(row.get("name")) or fallback
                    break
                if picked is None:
                    picked, label = code, _shown(row.get("name")) or fallback
            else:
                continue
            break
        items.append({"key": key, "label": label, "unit": unit, "per_100g": per_100g, "source_nutrient_code": picked})
    return items

def search_rows(conn, query: str, limit: int) -> list[dict]:
    params = {
        "q": query,
        "q_fold": query.casefold(),
        "pat": contains_pattern(query),
        "limit": limit,
        "min_sim": 0.3,
        "min_chars": 3,
    }
    statement = build_search_statement(extension_schema(conn, "unaccent"), extension_schema(conn, "pg_trgm"))
    rows = query_all(conn, statement, params)
    codes = sorted({row["source_code"] for row in rows if isinstance(row.get("source_code"), str)})
    titles = {
        str(item["code"]): item["title"] if isinstance(item.get("title"), str) else None
        for item in (query_all(conn, _TITLES_SQL, {"codes": codes}) if codes else [])
    }
    return [summary(row, titles.get(str(row.get("source_code")))) for row in rows]


def metric_codes(source: str, *, expanded: bool = False) -> list[str]:
    prefix = "tw:" if source == "tfda" else "usda:"
    return [code for _, _, _, choices in _metrics(expanded) for code, _ in choices if code.startswith(prefix)]


def food_detail(conn, source: str, food_key: str, *, expanded: bool = False) -> dict:
    params = {"source": source, "food_key": food_key}
    foods = query_all(conn, FOOD_SQL, params)
    if len(foods) != 1:
        raise HTTPException(status_code=404 if not foods else 409, detail="not found")
    found = query_all(conn, PROVENANCE_SQL, params)
    if len(found) != 1:
        raise HTTPException(status_code=404, detail="not found")
    codes = metric_codes(source, expanded=expanded)
    row = found[0]
    observations = query_all(conn, _METRIC_SQL, {**params, "codes": codes})
    nutrients = nutrients_for(source, observations, expanded=expanded)
    version = row.get("version") if isinstance(row.get("version"), str) else ""
    official = row.get("official_url") if isinstance(row.get("official_url"), str) else ""
    return {"food": summary(foods[0], row.get("ds_title")), "version": version, "official_url": official, "nutrients": nutrients}

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}

@app.get("/v1/foods")
def search(q: str = Query(min_length=1, max_length=300), limit: int = Query(20, ge=1, le=50)) -> dict:
    query = _clean(q, 300, True)
    with connection() as conn:
        return {"results": search_rows(conn, query, limit)}

@app.get("/v1/foods/{source_code}/{food_key}")
def detail(source_code: str, food_key: str, expanded: bool = False) -> dict:
    with connection() as conn:
        return food_detail(conn, _clean(source_code, 200, False), _clean(food_key, 200, False), expanded=expanded)
def serve() -> None:
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
