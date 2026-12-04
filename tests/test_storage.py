"""Integration checks for transactional publishing on the dedicated test database."""

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from laylife import loader


@pytest.fixture
def dsn():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration tests")
    options = conninfo_to_dict(url)
    if not options.get("dbname", "").endswith("_test"):
        pytest.fail("TEST_DATABASE_URL must point to a dedicated database ending in _test")
    with psycopg.connect(url) as conn:
        name, schema = conn.execute(
            "SELECT current_database(), to_regclass('public.current_foods')"
        ).fetchone()
        assert name.endswith("_test") and schema, "Migrate the dedicated test DB first"
    return url


@pytest.fixture
def scenario(dsn, tmp_path, monkeypatch):
    code = f"test_{uuid4().hex}"
    nutrient = f"{code}:protein"
    releases = {}

    def dataset(_code, path, _index_dir):
        values, fail = releases[Path(path).name]
        mapping = {
            "source_nutrient_key": "protein",
            "nutrient_code": nutrient,
            "name": "Test protein",
            "unit": "g",
            "source_name": "Test protein",
            "source_unit": "g",
        }
        foods = [
            {"food_key": key, "name_original": key, "raw": {"id": key}}
            for key in values
        ]

        def observations():
            for key, value in values.items():
                yield {
                    "food_key": key,
                    "row_key": "protein",
                    "source_nutrient_key": "protein",
                    "nutrient_code": nutrient,
                    "raw_value": None if value is None else str(value),
                    "raw_unit": "g",
                    "amount": value,
                    "unit": "g",
                    "basis": "per_100g_edible",
                    "value_status": "missing" if value is None else "quantitative",
                    "raw": {"value": value},
                }
            if fail:
                raise ValueError("integration fixture failed mid-stream")

        return foods, [mapping], observations(), [], []

    monkeypatch.setattr(loader, "read_dataset", dataset)

    def release(version, values, *, fail=False):
        path = tmp_path / f"{version}.zip"
        releases[path.name] = (values, fail)
        with ZipFile(path, "w") as archive:
            archive.writestr("fixture.txt", repr(values))
        source = {
            "version": version,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "filename": path.name,
            "institution": "Test fixture",
            "title": "Transaction test fixture",
            "region": "test",
            "license": "test",
            "homepage": "https://example.invalid",
            "url": "https://example.invalid/fixture.zip",
        }
        return lambda: loader.import_release(dsn, code, path, source=source)

    def query(statement, *params):
        with psycopg.connect(dsn) as conn:
            conn.read_only = True
            return conn.execute(statement, params).fetchall()

    return code, nutrient, release, query


def test_version_update_preserves_original_and_detects_changes(scenario):
    code, _, release, query = scenario
    first = release("2090-01", {"retired": None, "changed": 0})
    assert first()["added"] == 2
    assert first()["status"] == "skipped"
    latest = release("2090-02", {"changed": 7, "added": 2})()
    assert [latest[key] for key in ("added", "modified", "retired")] == [1, 1, 1]
    assert first()["status"] == "skipped"
    current = query(
        "SELECT food_key, amount FROM current_nutrients WHERE source_code=%s ORDER BY 1", code
    )
    assert current == [("added", Decimal(2)), ("changed", Decimal(7))]
    history = query(
        """
        SELECT f.food_key, n.amount, n.raw_value, m.source_name, v.official_url
        FROM food_nutrients n JOIN foods f ON f.id=n.food_id
        JOIN data_source_versions v ON v.id=n.version_id
        JOIN nutrient_mappings m USING (version_id, source_nutrient_key)
        WHERE f.source_code=%s AND v.version=%s ORDER BY 1
        """,
        code, "2090-01",
    )
    assert [(x[0], x[1], x[2]) for x in history] == [
        ("changed", Decimal(0), "0"), ("retired", None, None)
    ]
    assert all(row[3] == "Test protein" and row[4].endswith("/fixture.zip") for row in history)


def test_failed_import_keeps_active_snapshot_and_logs_failure(scenario):
    code, _, release, query = scenario
    release("2090-01", {"previous": 5})()
    bad = release("2090-02", {"unpublished": 8}, fail=True)
    with pytest.raises(ValueError, match="failed mid-stream"):
        bad()
    assert query("SELECT food_key FROM current_foods WHERE source_code=%s", code) == [("previous",)]
    assert query("SELECT version FROM data_source_versions WHERE source_code=%s", code) == [("2090-01",)]
    assert query(
        "SELECT status FROM import_tasks WHERE source_code=%s AND version=%s", code, "2090-02"
    ) == [("failed",)]


def test_concurrent_repeat_publishes_once_and_records_quality_issue(scenario):
    code, _, release, query = scenario
    load = release("2090-01", {"negative": -1})
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = [result["status"] for result in pool.map(lambda _: load(), range(2))]
    assert sorted(statuses) == ["ok", "skipped"]
    assert query("SELECT count(*) FROM current_nutrients WHERE source_code=%s", code) == [(1,)]
    issues = query(
        """
        SELECT q.issue FROM data_quality_issues q
        JOIN data_source_versions v ON v.id=q.version_id
        WHERE v.source_code=%s
        """,
        code,
    )
    assert ("negative",) in issues


def test_reviewed_cross_source_mappings_preserve_definitions(dsn):
    with psycopg.connect(dsn) as conn:
        conn.read_only = True
        mappings = dict(conn.execute(
            "SELECT source_nutrient_code, canonical_code FROM reviewed_nutrient_links"
        ).fetchall())
        relationships = conn.execute(
            "SELECT left_key, right_key, relationship FROM reviewed_food_links"
        ).fetchall()
    assert mappings["tw:鈣:mg"] == mappings["usda:1087"] == "usda:1087"
    assert "tw:視網醇當量(RE):ug" not in mappings
    assert "tw:葉酸:ug" not in mappings
    assert ("168878", "A0550601", "related_cooked_rice") in relationships
