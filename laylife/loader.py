"""Load one official food-data release into PostgreSQL.

The loader streams parser output once into TEMP stage tables with psycopg COPY,
then set-based INSERT statements publish immutable rows for that version.
Food content hashes are computed incrementally in Python from food fields,
nutrient rows, and portions. Import bookkeeping is written on a separate
autocommit connection so a rolled-back load still records failure.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

import psycopg
from psycopg.rows import dict_row

from laylife import sources
from laylife.parse import read_dataset

__all__ = ["ImportRejected", "import_release"]

_LOCK_SALT = b"laylife-source-v1"
_HASH_PREFIX = b"laylife-food-v1"
_HASH_MOD = 1 << 256

_RATIO_BASES = [
    "ratio",
    "proportion",
    "specific_gravity",
    "specific gravity",
    "density",
    "relative_density",
    "dimensionless",
    "sg",
]
_RATIO_UNITS = ["ratio", "proportion", "dimensionless", "sg"]
_NONQUANT_STATUSES = [
    "trace",
    "nonquantified",
    "not_quantified",
    "not quantified",
    "below_detection_limit",
    "below detection limit",
    "below_detection",
    "below detection",
    "below_loq",
    "below loq",
    "below_lod",
    "below lod",
    "undetermined",
    "qualitative",
    "not_a_number",
    "see footnote",
    "see_footnote",
]
_GRAM_UNITS = ["g", "gram", "grams"]
_KCAL_UNITS = ["kcal"]
_PER_100G = "per_100g_edible"

_FOOD_COLUMNS = (
    "ord",
    "food_key",
    "name_original",
    "name_zh",
    "name_en",
    "category",
    "state",
    "description",
    "edible_fraction",
    "raw",
)
_NUTRIENT_COLUMNS = (
    "ord",
    "source_nutrient_key",
    "nutrient_code",
    "name",
    "unit",
    "source_name",
    "source_unit",
)
_OBSERVATION_COLUMNS = (
    "food_key",
    "row_key",
    "source_nutrient_key",
    "nutrient_code",
    "raw_value",
    "raw_unit",
    "amount",
    "unit",
    "value_status",
    "method",
    "basis",
    "raw",
)
_PORTION_COLUMNS = (
    "food_key",
    "portion_key",
    "label",
    "grams",
    "raw",
)
_ALIAS_COLUMNS = ("food_key", "alias", "kind")
_HASH_COLUMNS = ("food_key", "content_hash")

_MISSING_EXEMPT = """
NOT (
    lower(btrim(coalesce(basis, ''))) = ANY(%(ratio_bases)s::text[])
    OR lower(btrim(coalesce(unit, ''))) = ANY(%(ratio_units)s::text[])
    OR lower(btrim(coalesce(raw_unit, ''))) = ANY(%(ratio_units)s::text[])
)
"""

_QUALITY_SQL = """
INSERT INTO public.data_quality_issues (
    version_id, food_id, row_key, issue, detail
)
SELECT version_id, food_id, row_key, issue, left(detail, 240)
FROM (
    SELECT version_id, food_id, row_key,
           'negative' AS issue,
           concat('amount=', amount::text, ' unit=', coalesce(unit, ''), ' basis=', coalesce(basis, '')) AS detail
    FROM public.food_nutrients
    WHERE version_id = %(version_id)s
      AND amount < 0

    UNION ALL

    SELECT version_id, food_id, row_key,
           'missing_basis',
           concat('basis=', coalesce(basis, ''), ' unit=', coalesce(unit, ''), ' raw_unit=', coalesce(raw_unit, ''))
    FROM public.food_nutrients
    WHERE version_id = %(version_id)s
      AND amount IS NOT NULL
      AND (basis IS NULL OR btrim(basis) = '')
      AND __EXEMPT__

    UNION ALL

    SELECT version_id, food_id, row_key,
           'missing_unit',
           concat('basis=', coalesce(basis, ''), ' unit=', coalesce(unit, ''), ' raw_unit=', coalesce(raw_unit, ''))
    FROM public.food_nutrients
    WHERE version_id = %(version_id)s
      AND amount IS NOT NULL
      AND (unit IS NULL OR btrim(unit) = '')
      AND (raw_unit IS NULL OR btrim(raw_unit) = '')
      AND __EXEMPT__

    UNION ALL

    SELECT version_id, food_id, row_key,
           'nonquantified',
           concat('value_status=', coalesce(value_status, ''), ' raw_value=', left(coalesce(raw_value, ''), 80))
    FROM public.food_nutrients
    WHERE version_id = %(version_id)s
      AND (
            lower(btrim(coalesce(value_status, ''))) = ANY(%(nonquant_statuses)s::text[])
            OR (
                amount IS NULL
                AND raw_value IS NOT NULL
                AND btrim(raw_value) <> ''
            )
      )

    UNION ALL

    SELECT version_id, food_id, row_key,
           'unknown',
           concat(
               'nutrient_code=', coalesce(nutrient_code, ''),
               ' value_status=', coalesce(value_status, ''),
               ' basis=', coalesce(basis, ''),
               ' unit=', coalesce(unit, '')
           )
    FROM public.food_nutrients
    WHERE version_id = %(version_id)s
      AND (
            nutrient_code IS NULL
            OR nutrient_code = ''
            OR lower(btrim(coalesce(value_status, ''))) = 'unknown'
            OR lower(btrim(coalesce(basis, ''))) = 'unknown'
            OR lower(btrim(coalesce(unit, ''))) = 'unknown'
            OR lower(btrim(coalesce(raw_unit, ''))) = 'unknown'
      )

    UNION ALL

    SELECT version_id, food_id, row_key,
           'suspicious_g_per_100g',
           concat('amount=', amount::text, ' unit=', coalesce(unit, ''), ' basis=', coalesce(basis, ''))
    FROM public.food_nutrients
    WHERE version_id = %(version_id)s
      AND amount > 100
      AND lower(btrim(coalesce(basis, ''))) = %(per_100g)s
      AND lower(btrim(coalesce(unit, ''))) = ANY(%(gram_units)s::text[])

    UNION ALL

    SELECT version_id, food_id, row_key,
           'implausible_kcal',
           concat('amount=', amount::text, ' unit=', coalesce(unit, ''), ' basis=', coalesce(basis, ''))
    FROM public.food_nutrients
    WHERE version_id = %(version_id)s
      AND amount > 1000
      AND lower(btrim(coalesce(basis, ''))) = %(per_100g)s
      AND lower(btrim(coalesce(unit, ''))) = ANY(%(kcal_units)s::text[])
) AS flagged
""".replace("__EXEMPT__", _MISSING_EXEMPT)

class ImportRejected(RuntimeError):
    """The release cannot be applied without breaking version rules."""

class _FoodHash:
    """Order-independent content hash state for a single food_key."""

    __slots__ = (
        "food",
        "has_food",
        "nutrient_n",
        "nutrient_sum",
        "portion_n",
        "portion_sum",
    )

    def __init__(self) -> None:
        self.food = b"\0" * 32
        self.has_food = False
        self.nutrient_n = 0
        self.nutrient_sum = 0
        self.portion_n = 0
        self.portion_sum = 0

    def set_food(self, digest: bytes) -> None:
        self.food = digest
        self.has_food = True

    def add_nutrient(self, digest: bytes) -> None:
        self.nutrient_sum = (self.nutrient_sum + int.from_bytes(digest, "big")) % _HASH_MOD
        self.nutrient_n += 1

    def add_portion(self, digest: bytes) -> None:
        self.portion_sum = (self.portion_sum + int.from_bytes(digest, "big")) % _HASH_MOD
        self.portion_n += 1

    def hexdigest(self) -> str:
        outer = hashlib.sha256()
        outer.update(_HASH_PREFIX)
        outer.update(self.food)
        outer.update(self.nutrient_n.to_bytes(8, "big"))
        outer.update(self.nutrient_sum.to_bytes(32, "big"))
        outer.update(self.portion_n.to_bytes(8, "big"))
        outer.update(self.portion_sum.to_bytes(32, "big"))
        return outer.hexdigest()

def import_release(
    dsn: str,
    code: str,
    path: str | Path,
    *,
    source: Mapping[str, Any] | None = None,
    index_dir: str | Path = Path("data/index"),
) -> dict[str, Any]:
    """Import one source release.

    Same version and sha256 is skipped, including when that version is no
    longer active. Same version with a different sha256 raises ImportRejected.
    An older unseen version is stored and does not replace a newer active
    release. Previous version rows are left in place.
    """
    if not isinstance(code, str) or code == "":
        raise ImportRejected("source code must be a non-empty string")
    if source is None:
        try:
            source = sources.SOURCES[code]
        except KeyError as exc:
            raise ImportRejected(f"unknown source code: {code}") from exc
    elif not isinstance(source, Mapping):
        raise ImportRejected("source must be a mapping")

    version_value = source.get("version")
    if version_value is None or str(version_value).strip() == "":
        raise ImportRejected("source metadata requires version")
    version = str(version_value).strip()
    expected = _normalize_sha256(source.get("sha256"))
    data_path = path if isinstance(path, Path) else Path(path)
    index_path = index_dir if isinstance(index_dir, Path) else Path(index_dir)
    url = _plain_dsn(dsn)

    task_conn = _connect(url, autocommit=True)
    task_id: int | None = None
    try:
        with task_conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.data_sources (
                    code, institution, title, region, license, homepage
                ) VALUES (
                    %(code)s, %(institution)s, %(title)s, %(region)s, %(license)s, %(homepage)s
                )
                ON CONFLICT (code) DO NOTHING
                """,
                {
                    "code": code,
                    "institution": _text(source.get("institution")),
                    "title": _text(source.get("title")),
                    "region": _text(source.get("region")),
                    "license": _text(source.get("license")),
                    "homepage": _text(source.get("homepage")),
                },
            )
        task_id = _start_task(task_conn, code, version)
        try:
            verified = sources.verify(data_path, source["sha256"])
            if verified is False:
                raise ImportRejected(f"sha256 verification failed for {data_path.name}")
            with _connect(url, autocommit=False) as conn:
                result = _apply(
                    conn,
                    code=code,
                    version=version,
                    expected=expected,
                    source=source,
                    data_path=data_path,
                    index_path=index_path,
                    task_id=task_id,
                )
        except BaseException as exc:
            _safe_finish_task(task_conn, task_id, "failed", _short_error(exc), None, None, None)
            raise
        _finish_task(
            task_conn,
            task_id,
            str(result["status"]),
            str(result["message"]),
            int(result["added"]),
            int(result["modified"]),
            int(result["retired"]),
        )
        return result
    finally:
        task_conn.close()

def _apply(
    conn: psycopg.Connection[Any],
    *,
    code: str,
    version: str,
    expected: str,
    source: Mapping[str, Any],
    data_path: Path,
    index_path: Path,
    task_id: int,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = 0")
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (_lock_key(code),))

        found = cur.execute(
            """
            SELECT id, sha256
            FROM public.data_source_versions
            WHERE source_code = %s AND version = %s
            """,
            (code, version),
        ).fetchone()
        if found is not None:
            stored = str(found["sha256"] or "").strip().lower()
            if stored == expected:
                return _result(
                    status="skipped",
                    code=code,
                    version=version,
                    version_id=int(found["id"]),
                    sha256=expected,
                    activated=False,
                    added=0,
                    modified=0,
                    retired=0,
                    task_id=task_id,
                    message=f"skipped {code} {version}; same sha256 already imported",
                    foods=0,
                    nutrient_definitions=0,
                    observations=0,
                    portions=0,
                    aliases=0,
                    quality_issues=0,
                )
            raise ImportRejected(
                f"source {code} version {version} is already imported with a different sha256"
            )

        active = cur.execute(
            """
            SELECT v.id AS version_id, v.version
            FROM public.active_releases AS a
            JOIN public.data_source_versions AS v ON v.id = a.version_id
            WHERE a.source_code = %s
            """,
            (code,),
        ).fetchone()
        prior_id = int(active["version_id"]) if active is not None else None
        prior_version = str(active["version"]) if active is not None else None
        activate = prior_version is None or _strictly_newer(version, prior_version) is True

        cur.execute(
            """
            INSERT INTO public.data_sources (
                code, institution, title, region, license, homepage
            ) VALUES (
                %(code)s, %(institution)s, %(title)s, %(region)s, %(license)s, %(homepage)s
            )
            ON CONFLICT (code) DO UPDATE SET
                institution = EXCLUDED.institution,
                title = EXCLUDED.title,
                region = EXCLUDED.region,
                license = EXCLUDED.license,
                homepage = EXCLUDED.homepage
            """,
            {
                "code": code,
                "institution": _text(source.get("institution")),
                "title": _text(source.get("title")),
                "region": _text(source.get("region")),
                "license": _text(source.get("license")),
                "homepage": _text(source.get("homepage")),
            },
        )
        archive = _text(source.get("filename")) or data_path.name
        version_row = cur.execute(
            """
            INSERT INTO public.data_source_versions (
                source_code, version, official_url, sha256, archive_name, imported_at
            ) VALUES (
                %(code)s, %(version)s, %(official_url)s, %(sha256)s, %(archive_name)s, now()
            )
            RETURNING id
            """,
            {
                "code": code,
                "version": version,
                "official_url": _text(source.get("url")),
                "sha256": expected,
                "archive_name": archive,
            },
        ).fetchone()
        version_id = int(version_row["id"])

        loaded = read_dataset(code, data_path, index_path)
        try:
            foods, nutrients, observations, portions, aliases = loaded
        except (TypeError, ValueError) as exc:
            raise ImportRejected("read_dataset must return five iterables") from exc

        counts = _stream(
            cur,
            foods=foods,
            nutrients=nutrients,
            observations=observations,
            portions=portions,
            aliases=aliases,
            streams=(foods, nutrients, observations, portions, aliases),
        )
        _publish(cur, code=code, version_id=version_id)
        added, modified, retired = _diff(cur, code=code, prior_id=prior_id, food_count=counts["foods"])
        quality_issues = _quality(cur, version_id)
        if activate:
            cur.execute(
                """
                INSERT INTO public.active_releases (source_code, version_id)
                VALUES (%(code)s, %(version_id)s)
                ON CONFLICT (source_code) DO UPDATE SET version_id = EXCLUDED.version_id
                """,
                {"code": code, "version_id": version_id},
            )
            message = (
                f"imported {code} {version}; added={added} modified={modified} retired={retired}"
            )
        else:
            message = (
                f"imported {code} {version} without activating; "
                f"added={added} modified={modified} retired={retired}"
            )
        return _result(
            status="ok",
            code=code,
            version=version,
            version_id=version_id,
            sha256=expected,
            activated=activate,
            added=added,
            modified=modified,
            retired=retired,
            task_id=task_id,
            message=message,
            foods=counts["foods"],
            nutrient_definitions=counts["nutrient_definitions"],
            observations=counts["observations"],
            portions=counts["portions"],
            aliases=counts["aliases"],
            quality_issues=quality_issues,
        )

def _stream(
    cur: psycopg.Cursor[Any],
    *,
    foods: Any,
    nutrients: Any,
    observations: Any,
    portions: Any,
    aliases: Any,
    streams: tuple[Any, ...],
) -> dict[str, int]:
    hashers: dict[str, _FoodHash] = {}
    counts = {
        "foods": 0,
        "nutrient_definitions": 0,
        "observations": 0,
        "portions": 0,
        "aliases": 0,
    }
    try:
        _create_stage_tables(cur)
        _copy_foods(cur, foods, hashers, counts)
        _copy_nutrients(cur, nutrients, counts)
        _copy_observations(cur, observations, hashers, counts)
        _copy_portions(cur, portions, hashers, counts)
        _copy_aliases(cur, aliases, hashers, counts)
        _copy_hashes(cur, hashers)
        counts["foods"] = len(hashers)
        hashers.clear()
        _index_stage_tables(cur)
        return counts
    finally:
        _close_streams(streams)

def _create_stage_tables(cur: psycopg.Cursor[Any]) -> None:
    cur.execute(
        """
        CREATE TEMP TABLE stage_foods (
            ord bigint NOT NULL,
            food_key text NOT NULL,
            name_original text,
            name_zh text,
            name_en text,
            category text,
            state text,
            description text,
            edible_fraction numeric,
            raw text
        ) ON COMMIT DROP
        """
    )
    cur.execute(
        """
        CREATE TEMP TABLE stage_nutrients (
            ord bigint NOT NULL,
            source_nutrient_key text,
            nutrient_code text,
            name text,
            unit text,
            source_name text,
            source_unit text
        ) ON COMMIT DROP
        """
    )
    cur.execute(
        """
        CREATE TEMP TABLE stage_observations (
            food_key text NOT NULL,
            row_key text NOT NULL,
            source_nutrient_key text,
            nutrient_code text,
            raw_value text,
            raw_unit text,
            amount numeric,
            unit text,
            value_status text,
            method text,
            basis text,
            raw text
        ) ON COMMIT DROP
        """
    )
    cur.execute(
        """
        CREATE TEMP TABLE stage_portions (
            food_key text NOT NULL,
            portion_key text NOT NULL,
            label text,
            grams numeric,
            raw text
        ) ON COMMIT DROP
        """
    )
    cur.execute(
        """
        CREATE TEMP TABLE stage_aliases (
            food_key text NOT NULL,
            alias text,
            kind text
        ) ON COMMIT DROP
        """
    )
    cur.execute(
        """
        CREATE TEMP TABLE stage_hashes (
            food_key text PRIMARY KEY,
            content_hash text NOT NULL
        ) ON COMMIT DROP
        """
    )

def _index_stage_tables(cur: psycopg.Cursor[Any]) -> None:
    cur.execute("CREATE INDEX stage_foods_food_key_idx ON stage_foods (food_key)")
    cur.execute("CREATE INDEX stage_observations_food_key_idx ON stage_observations (food_key)")
    cur.execute("CREATE INDEX stage_portions_food_key_idx ON stage_portions (food_key)")
    cur.execute("CREATE INDEX stage_aliases_food_key_idx ON stage_aliases (food_key)")
    cur.execute("ANALYZE stage_foods")
    cur.execute("ANALYZE stage_nutrients")
    cur.execute("ANALYZE stage_observations")
    cur.execute("ANALYZE stage_portions")
    cur.execute("ANALYZE stage_aliases")
    cur.execute("ANALYZE stage_hashes")

def _copy_foods(
    cur: psycopg.Cursor[Any],
    foods: Any,
    hashers: dict[str, _FoodHash],
    counts: dict[str, int],
) -> None:
    ordinal = 0
    with _copy(cur, "stage_foods", _FOOD_COLUMNS) as copy:
        for row in foods:
            item = _mapping(row, "food")
            food_key = _as_key(item.get("food_key"), what="food_key")
            edible = _numeric(item.get("edible_fraction"))
            raw_text = _json_text(item.get("raw"))
            payload = {
                "food_key": food_key,
                "name_original": _text(item.get("name_original")),
                "name_zh": _text(item.get("name_zh")),
                "name_en": _text(item.get("name_en")),
                "category": _text(item.get("category")),
                "state": _text(item.get("state")),
                "description": _text(item.get("description")),
                "edible_fraction": _num_token(edible),
                "raw": raw_text,
            }
            _acc(hashers, food_key).set_food(_digest("food", payload))
            ordinal += 1
            copy.write_row(
                (
                    ordinal,
                    food_key,
                    payload["name_original"],
                    payload["name_zh"],
                    payload["name_en"],
                    payload["category"],
                    payload["state"],
                    payload["description"],
                    edible,
                    raw_text,
                )
            )

def _copy_nutrients(cur: psycopg.Cursor[Any], nutrients: Any, counts: dict[str, int]) -> None:
    ordinal = 0
    with _copy(cur, "stage_nutrients", _NUTRIENT_COLUMNS) as copy:
        for row in nutrients:
            item = _mapping(row, "nutrient")
            source_key = _as_key(item.get("source_nutrient_key"), what="source_nutrient_key")
            code = _blank_none(_text(item.get("nutrient_code")))
            ordinal += 1
            counts["nutrient_definitions"] += 1
            copy.write_row(
                (
                    ordinal,
                    source_key,
                    code,
                    _text(item.get("name")),
                    _text(item.get("unit")),
                    _text(item.get("source_name")),
                    _text(item.get("source_unit")),
                )
            )

def _copy_observations(
    cur: psycopg.Cursor[Any],
    observations: Any,
    hashers: dict[str, _FoodHash],
    counts: dict[str, int],
) -> None:
    with _copy(cur, "stage_observations", _OBSERVATION_COLUMNS) as copy:
        for row in observations:
            item = _mapping(row, "observation")
            food_key = _as_key(item.get("food_key"), what="food_key")
            row_key = _as_key(item.get("row_key"), what="row_key")
            amount = _numeric(item.get("amount"))
            raw_text = _json_text(item.get("raw"))
            payload = {
                "row_key": row_key,
                "source_nutrient_key": _text(item.get("source_nutrient_key")),
                "nutrient_code": _blank_none(_text(item.get("nutrient_code"))),
                "raw_value": _text(item.get("raw_value")),
                "raw_unit": _text(item.get("raw_unit")),
                "amount": _num_token(amount),
                "unit": _text(item.get("unit")),
                "value_status": _text(item.get("value_status")),
                "method": _text(item.get("method")),
                "basis": _text(item.get("basis")),
                "raw": raw_text,
            }
            _acc(hashers, food_key).add_nutrient(_digest("nutrient", payload))
            counts["observations"] += 1
            copy.write_row(
                (
                    food_key,
                    row_key,
                    payload["source_nutrient_key"],
                    payload["nutrient_code"],
                    payload["raw_value"],
                    payload["raw_unit"],
                    amount,
                    payload["unit"],
                    payload["value_status"],
                    payload["method"],
                    payload["basis"],
                    raw_text,
                )
            )

def _copy_portions(
    cur: psycopg.Cursor[Any],
    portions: Any,
    hashers: dict[str, _FoodHash],
    counts: dict[str, int],
) -> None:
    with _copy(cur, "stage_portions", _PORTION_COLUMNS) as copy:
        for row in portions:
            item = _mapping(row, "portion")
            food_key = _as_key(item.get("food_key"), what="food_key")
            portion_key = _as_key(item.get("portion_key"), what="portion_key")
            grams = _numeric(item.get("grams"))
            raw_text = _json_text(item.get("raw"))
            payload = {
                "portion_key": portion_key,
                "label": _text(item.get("label")),
                "grams": _num_token(grams),
                "raw": raw_text,
            }
            _acc(hashers, food_key).add_portion(_digest("portion", payload))
            counts["portions"] += 1
            copy.write_row((food_key, portion_key, payload["label"], grams, raw_text))

def _copy_aliases(
    cur: psycopg.Cursor[Any],
    aliases: Any,
    hashers: dict[str, _FoodHash],
    counts: dict[str, int],
) -> None:
    with _copy(cur, "stage_aliases", _ALIAS_COLUMNS) as copy:
        for row in aliases:
            item = _mapping(row, "alias")
            food_key = _as_key(item.get("food_key"), what="food_key")
            _acc(hashers, food_key)
            counts["aliases"] += 1
            copy.write_row((food_key, _text(item.get("alias")), _text(item.get("kind"))))

def _copy_hashes(cur: psycopg.Cursor[Any], hashers: dict[str, _FoodHash]) -> None:
    with _copy(cur, "stage_hashes", _HASH_COLUMNS) as copy:
        for food_key, acc in hashers.items():
            if not acc.has_food:
                acc.set_food(_digest("food", {"food_key": food_key}))
            copy.write_row((food_key, acc.hexdigest()))

def _publish(cur: psycopg.Cursor[Any], *, code: str, version_id: int) -> None:
    params = {"code": code, "version_id": version_id}
    cur.execute(
        """
        INSERT INTO public.foods (source_code, food_key)
        SELECT %(code)s, h.food_key
        FROM stage_hashes AS h
        ON CONFLICT (source_code, food_key) DO NOTHING
        """,
        params,
    )
    cur.execute(
        """
        INSERT INTO public.nutrients (code, name, unit)
        SELECT DISTINCT ON (nutrient_code)
            nutrient_code,
            COALESCE(NULLIF(name, ''), nutrient_code),
            NULLIF(unit, '')
        FROM stage_nutrients
        WHERE nutrient_code IS NOT NULL AND nutrient_code <> ''
        ORDER BY nutrient_code, ord ASC
        ON CONFLICT (code) DO NOTHING
        """
    )
    cur.execute(
        """
        INSERT INTO public.nutrients (code, name, unit)
        SELECT DISTINCT nutrient_code, nutrient_code, NULL
        FROM stage_observations
        WHERE nutrient_code IS NOT NULL AND nutrient_code <> ''
        ON CONFLICT (code) DO NOTHING
        """
    )
    # Full nutrient list, including codes that no food observation uses.
    cur.execute(
        """
        INSERT INTO public.nutrient_mappings (
            version_id, source_nutrient_key, nutrient_code, source_name, source_unit
        )
        SELECT DISTINCT ON (source_nutrient_key)
            %(version_id)s,
            source_nutrient_key,
            NULLIF(nutrient_code, ''),
            source_name,
            source_unit
        FROM stage_nutrients
        WHERE source_nutrient_key IS NOT NULL AND source_nutrient_key <> ''
        ORDER BY source_nutrient_key, ord ASC
        ON CONFLICT (version_id, source_nutrient_key) DO NOTHING
        """,
        params,
    )
    cur.execute(
        """
        INSERT INTO public.nutrient_mappings (
            version_id, source_nutrient_key, nutrient_code, source_name, source_unit
        )
        SELECT DISTINCT ON (source_nutrient_key)
            %(version_id)s,
            source_nutrient_key,
            NULLIF(nutrient_code, ''),
            NULL,
            NULL
        FROM stage_observations
        WHERE source_nutrient_key IS NOT NULL AND source_nutrient_key <> ''
        ORDER BY source_nutrient_key
        ON CONFLICT (version_id, source_nutrient_key) DO NOTHING
        """,
        params,
    )
    cur.execute(
        """
        WITH latest_food AS (
            SELECT DISTINCT ON (food_key)
                food_key,
                name_original,
                name_zh,
                name_en,
                category,
                state,
                description,
                edible_fraction,
                raw
            FROM stage_foods
            ORDER BY food_key, ord DESC
        )
        INSERT INTO public.food_source_records (
            version_id,
            food_id,
            name_original,
            name_zh,
            name_en,
            category,
            state,
            description,
            edible_fraction,
            raw,
            content_hash
        )
        SELECT
            %(version_id)s,
            f.id,
            s.name_original,
            s.name_zh,
            s.name_en,
            s.category,
            s.state,
            s.description,
            s.edible_fraction,
            CASE WHEN s.raw IS NULL OR s.raw = '' THEN NULL ELSE s.raw::jsonb END,
            h.content_hash
        FROM stage_hashes AS h
        JOIN public.foods AS f
          ON f.source_code = %(code)s
         AND f.food_key = h.food_key
        LEFT JOIN latest_food AS s ON s.food_key = h.food_key
        """,
        params,
    )
    cur.execute(
        """
        INSERT INTO public.food_nutrients (
            version_id,
            food_id,
            row_key,
            source_nutrient_key,
            nutrient_code,
            raw_value,
            raw_unit,
            amount,
            unit,
            value_status,
            method,
            basis,
            raw
        )
        SELECT
            %(version_id)s,
            f.id,
            o.row_key,
            o.source_nutrient_key,
            NULLIF(o.nutrient_code, ''),
            o.raw_value,
            o.raw_unit,
            o.amount,
            o.unit,
            o.value_status,
            o.method,
            o.basis,
            CASE WHEN o.raw IS NULL OR o.raw = '' THEN NULL ELSE o.raw::jsonb END
        FROM stage_observations AS o
        JOIN public.foods AS f
          ON f.source_code = %(code)s
         AND f.food_key = o.food_key
        """,
        params,
    )
    cur.execute(
        """
        INSERT INTO public.food_portions (
            version_id, food_id, portion_key, label, grams, raw
        )
        SELECT
            %(version_id)s,
            f.id,
            p.portion_key,
            p.label,
            p.grams,
            CASE WHEN p.raw IS NULL OR p.raw = '' THEN NULL ELSE p.raw::jsonb END
        FROM stage_portions AS p
        JOIN public.foods AS f
          ON f.source_code = %(code)s
         AND f.food_key = p.food_key
        """,
        params,
    )
    cur.execute(
        """
        INSERT INTO public.food_aliases (version_id, food_id, alias, kind)
        SELECT %(version_id)s, f.id, a.alias, a.kind
        FROM stage_aliases AS a
        JOIN public.foods AS f
          ON f.source_code = %(code)s
         AND f.food_key = a.food_key
        WHERE a.alias IS NOT NULL
          AND a.alias <> ''
          AND a.kind IS NOT NULL
          AND a.kind <> ''
        ON CONFLICT (version_id, food_id, alias, kind) DO NOTHING
        """,
        params,
    )

def _diff(
    cur: psycopg.Cursor[Any],
    *,
    code: str,
    prior_id: int | None,
    food_count: int,
) -> tuple[int, int, int]:
    if prior_id is None:
        return food_count, 0, 0
    row = cur.execute(
        """
        SELECT
            (
                SELECT count(*)
                FROM stage_hashes AS h
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM public.food_source_records AS r
                    JOIN public.foods AS f ON f.id = r.food_id
                    WHERE r.version_id = %(prior_id)s
                      AND f.source_code = %(code)s
                      AND f.food_key = h.food_key
                )
            ) AS added,
            (
                SELECT count(*)
                FROM stage_hashes AS h
                JOIN public.foods AS f
                  ON f.source_code = %(code)s
                 AND f.food_key = h.food_key
                JOIN public.food_source_records AS r
                  ON r.food_id = f.id
                 AND r.version_id = %(prior_id)s
                WHERE r.content_hash IS DISTINCT FROM h.content_hash
            ) AS modified,
            (
                SELECT count(*)
                FROM public.food_source_records AS r
                JOIN public.foods AS f ON f.id = r.food_id
                WHERE r.version_id = %(prior_id)s
                  AND f.source_code = %(code)s
                  AND NOT EXISTS (
                      SELECT 1 FROM stage_hashes AS h WHERE h.food_key = f.food_key
                  )
            ) AS retired
        """,
        {"code": code, "prior_id": prior_id},
    ).fetchone()
    return int(row["added"]), int(row["modified"]), int(row["retired"])

def _quality(cur: psycopg.Cursor[Any], version_id: int) -> int:
    cur.execute(
        _QUALITY_SQL,
        {
            "version_id": version_id,
            "ratio_bases": _RATIO_BASES,
            "ratio_units": _RATIO_UNITS,
            "nonquant_statuses": _NONQUANT_STATUSES,
            "gram_units": _GRAM_UNITS,
            "kcal_units": _KCAL_UNITS,
            "per_100g": _PER_100G,
        },
    )
    if cur.rowcount is not None and cur.rowcount >= 0:
        return int(cur.rowcount)
    counted = cur.execute(
        "SELECT count(*) AS n FROM public.data_quality_issues WHERE version_id = %s",
        (version_id,),
    ).fetchone()
    return int(counted["n"])

def _result(
    *,
    status: str,
    code: str,
    version: str,
    version_id: int,
    sha256: str,
    activated: bool,
    added: int,
    modified: int,
    retired: int,
    task_id: int,
    message: str,
    foods: int,
    nutrient_definitions: int,
    observations: int,
    portions: int,
    aliases: int,
    quality_issues: int,
) -> dict[str, Any]:
    return {
        "status": status,
        "source_code": code,
        "version": version,
        "version_id": version_id,
        "sha256": sha256,
        "activated": activated,
        "added": added,
        "modified": modified,
        "retired": retired,
        "task_id": task_id,
        "message": message,
        "foods": foods,
        "nutrient_definitions": nutrient_definitions,
        "observations": observations,
        "portions": portions,
        "aliases": aliases,
        "quality_issues": quality_issues,
    }

def _connect(dsn: str, *, autocommit: bool) -> psycopg.Connection[Any]:
    return psycopg.connect(
        dsn,
        autocommit=autocommit,
        row_factory=dict_row,
        application_name="laylife.loader",
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=5,
    )

def _start_task(conn: psycopg.Connection[Any], code: str, version: str) -> int:
    row = conn.execute(
        """
        INSERT INTO public.import_tasks (
            source_code, version, status, message, created_at, added, modified, retired
        ) VALUES (
            %(code)s, %(version)s, 'started', NULL, now(), NULL, NULL, NULL
        )
        RETURNING id
        """,
        {"code": code, "version": version},
    ).fetchone()
    return int(row["id"])

def _finish_task(
    conn: psycopg.Connection[Any],
    task_id: int,
    status: str,
    message: str | None,
    added: int | None,
    modified: int | None,
    retired: int | None,
) -> None:
    conn.execute(
        """
        UPDATE public.import_tasks
        SET status = %(status)s,
            message = %(message)s,
            added = %(added)s,
            modified = %(modified)s,
            retired = %(retired)s
        WHERE id = %(id)s
        """,
        {
            "status": status,
            "message": message,
            "added": added,
            "modified": modified,
            "retired": retired,
            "id": task_id,
        },
    )

def _safe_finish_task(
    conn: psycopg.Connection[Any],
    task_id: int | None,
    status: str,
    message: str | None,
    added: int | None,
    modified: int | None,
    retired: int | None,
) -> None:
    if task_id is None:
        return
    try:
        _finish_task(conn, task_id, status, message, added, modified, retired)
    except Exception:
        return

def _plain_dsn(dsn: str) -> str:
    if not isinstance(dsn, str):
        raise ImportRejected("dsn must be a plain postgresql:// URL")
    text = dsn.strip()
    for prefix in ("postgresql+psycopg://", "postgresql+psycopg2://"):
        if text.startswith(prefix):
            text = "postgresql://" + text[len(prefix) :]
            break
    if not (text.startswith("postgresql://") or text.startswith("postgres://")):
        raise ImportRejected("dsn must be a plain postgresql:// URL")
    return text

def _normalize_sha256(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)) and len(value) == 32:
        text = bytes(value).hex()
    elif isinstance(value, (bytes, bytearray)):
        text = bytes(value).decode("ascii", "strict")
    elif value is None:
        raise ImportRejected("source metadata requires sha256")
    else:
        text = str(value)
    text = text.strip().lower()
    if text.startswith("sha256:"):
        text = text[7:].strip()
    if len(text) != 64 or any(char not in "0123456789abcdef" for char in text):
        raise ImportRejected("source sha256 must be 64 hex characters")
    return text

def _lock_key(code: str) -> int:
    digest = hashlib.sha256(_LOCK_SALT + b"\0" + code.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)

def _strictly_newer(incoming: str, current: str) -> bool | None:
    left = _version_rank(incoming)
    right = _version_rank(current)
    if left is None or right is None:
        return None
    width = max(len(left), len(right))
    left_padded = left + (0,) * (width - len(left))
    right_padded = right + (0,) * (width - len(right))
    if left_padded == right_padded:
        return False
    return left_padded > right_padded

def _version_rank(version: str) -> tuple[int, ...] | None:
    text = version.strip()
    if text == "":
        return None
    match = re.fullmatch(r"(\d{4})-(\d{2})(?:-(\d{2}))?", text)
    if match:
        day = match.group(3) or "0"
        return (int(match.group(1)), int(match.group(2)), int(day))
    match = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", text)
    if match:
        return (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if re.fullmatch(r"\d+(?:\.\d+)*", text):
        return tuple(int(part) for part in text.split("."))
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        return (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    match = re.search(r"(\d{4})-(\d{2})(?!\d)", text)
    if match:
        return (int(match.group(1)), int(match.group(2)), 0)
    numbers = re.findall(r"\d+", text)
    if numbers:
        return tuple(int(part) for part in numbers)
    return None

def _copy(cur: psycopg.Cursor[Any], table: str, columns: tuple[str, ...]) -> Any:
    statement = f"COPY {table} ({', '.join(columns)}) FROM STDIN"
    return cur.copy(statement)

def _acc(hashers: dict[str, _FoodHash], food_key: str) -> _FoodHash:
    acc = hashers.get(food_key)
    if acc is None:
        acc = _FoodHash()
        hashers[food_key] = acc
    return acc

def _digest(kind: str, payload: Mapping[str, Any]) -> bytes:
    hasher = hashlib.sha256()
    hasher.update(kind.encode("ascii"))
    hasher.update(b"\0")
    hasher.update(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    )
    return hasher.digest()

def _mapping(row: Any, kind: str) -> Mapping[str, Any]:
    if not isinstance(row, Mapping):
        raise ImportRejected(f"{kind} row must be a dict")
    return row

def _as_key(value: Any, *, what: str) -> str:
    if value is None or isinstance(value, bool):
        raise ImportRejected(f"missing {what}")
    if isinstance(value, str):
        if value == "":
            raise ImportRejected(f"missing {what}")
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ImportRejected(f"invalid {what}")
        token = _num_token(value)
        if token is None:
            raise ImportRejected(f"invalid {what}")
        return token
    if isinstance(value, Decimal):
        token = _num_token(value)
        if token is None:
            raise ImportRejected(f"invalid {what}")
        return token
    text = str(value)
    if text == "":
        raise ImportRejected(f"missing {what}")
    return text

def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (Mapping, list, tuple)):
        return _dumps(value)
    return str(value)

def _blank_none(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    return value

def _numeric(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        if isinstance(value, Decimal):
            number = value
        elif isinstance(value, int):
            number = Decimal(value)
        elif isinstance(value, float):
            if not math.isfinite(value):
                return None
            number = Decimal(str(value))
        elif isinstance(value, str):
            text = value.strip()
            if text == "":
                return None
            number = Decimal(text)
        else:
            return None
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return number

def _num_token(value: Any) -> str | None:
    number = value if isinstance(value, Decimal) else _numeric(value)
    if number is None:
        return None
    try:
        text = format(number, "f")
    except (ValueError, InvalidOperation):
        return None
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("", "-0"):
        return "0"
    return text

def _json_text(value: Any) -> str | None:
    if value is None:
        return None
    return _dumps(value)

def _dumps(value: Any) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return json.dumps(
            _prepare_json(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )

def _prepare_json(value: Any) -> Any:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return _json_number(value)
    if isinstance(value, Mapping):
        return {str(key): _prepare_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_prepare_json(item) for item in value]
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return isoformat()
    return str(value)

def _json_number(value: int | float | Decimal) -> int | float | str | None:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Decimal) and not value.is_finite():
        return None
    token = _num_token(value)
    if token is None:
        return None
    if "." not in token:
        try:
            return int(token)
        except ValueError:
            return token
    try:
        as_float = float(token)
    except ValueError:
        return token
    if not math.isfinite(as_float):
        return token
    if _num_token(as_float) == token:
        return as_float
    return token

def _close_streams(streams: tuple[Any, ...]) -> None:
    for stream in streams:
        close = getattr(stream, "close", None)
        if not callable(close):
            continue
        try:
            close()
        except Exception:
            continue

def _short_error(exc: BaseException) -> str:
    text = " ".join(f"{type(exc).__name__}: {exc}".split())
    if len(text) > 500:
        return text[:497] + "..."
    return text
