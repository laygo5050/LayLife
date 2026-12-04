"""Command line for LayLife manifests, imports, search, and reports.

Database commands read DATABASE_URL and never print it. sources, download,
and --help do not open a connection. Project modules are imported only inside
the command that needs them, so Alembic can run without the loader.
"""

from __future__ import annotations

import argparse
import importlib
import io
import json
import os
import re
import sys
from pathlib import Path

_DSN_RE = re.compile(
    r"\b(?:postgres(?:ql)?(?:\+[A-Za-z0-9_]+)?)://\S+",
    re.IGNORECASE,
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|DATABASE_URL|TEST_DATABASE_URL)\b(\s*[=:]\s*)\S+"
)
_SECRET_KEYS = {"dsn", "database_url", "password", "passwd", "pwd"}
_MANIFEST_FIELDS = (
    "institution",
    "title",
    "region",
    "license",
    "homepage",
    "version",
    "url",
    "filename",
    "sha256",
)
_CHINESE_ALIAS_KINDS = ("zh", "zh-Hant", "pinyin")
_MIN_SIMILARITY = 0.3
_MIN_TRIGRAM_CHARS = 3

_CURRENT_CTE = """
current_food AS MATERIALIZED (
    SELECT DISTINCT f.id AS food_id
    FROM public.foods AS f
    JOIN public.active_releases AS ar
      ON ar.source_code = f.source_code
    JOIN public.food_source_records AS r
      ON r.version_id = ar.version_id
     AND r.food_id = f.id
),
observation AS MATERIALIZED (
    SELECT
        cn.food_id,
        cn.row_key,
        cn.nutrient_code,
        cn.amount,
        cn.raw_value
    FROM public.current_nutrients AS cn
)
"""

# Aggregate by nutrient_code, then attach the one-row food denominator.
# This does not cross join current foods by nutrient definitions.
COVERAGE_SQL = f"""
WITH {_CURRENT_CTE},
denominator AS (
    SELECT count(DISTINCT food_id)::bigint AS foods
    FROM current_food
),
aggregated AS (
    SELECT
        o.nutrient_code,
        count(*)::bigint AS observations,
        count(*) FILTER (WHERE o.amount IS NOT NULL)::bigint
            AS quantitative_observations,
        count(*) FILTER (
            WHERE o.raw_value IS NOT NULL AND btrim(o.raw_value) <> ''
        )::bigint AS raw_observations,
        count(DISTINCT o.food_id)::bigint AS distinct_foods,
        count(DISTINCT o.food_id) FILTER (WHERE o.amount IS NOT NULL)::bigint
            AS distinct_quantitative_foods,
        count(DISTINCT o.food_id) FILTER (
            WHERE o.raw_value IS NOT NULL AND btrim(o.raw_value) <> ''
        )::bigint AS distinct_raw_foods
    FROM observation AS o
    WHERE o.nutrient_code IS NOT NULL
      AND btrim(o.nutrient_code) <> ''
    GROUP BY o.nutrient_code
)
SELECT
    n.code,
    n.name,
    n.unit,
    d.foods AS denominator_foods,
    COALESCE(a.observations, 0)::bigint AS observations,
    COALESCE(a.quantitative_observations, 0)::bigint AS quantitative_observations,
    COALESCE(a.raw_observations, 0)::bigint AS raw_observations,
    COALESCE(a.distinct_foods, 0)::bigint AS distinct_foods,
    COALESCE(a.distinct_quantitative_foods, 0)::bigint AS distinct_quantitative_foods,
    COALESCE(a.distinct_raw_foods, 0)::bigint AS distinct_raw_foods,
    (d.foods - COALESCE(a.distinct_foods, 0))::bigint AS foods_unreported,
    (d.foods - COALESCE(a.distinct_quantitative_foods, 0))::bigint
        AS foods_not_quantitative,
    COALESCE(a.distinct_foods, 0)::numeric / NULLIF(d.foods, 0)::numeric
        AS reported_coverage,
    COALESCE(a.distinct_quantitative_foods, 0)::numeric
        / NULLIF(d.foods, 0)::numeric AS quantitative_coverage,
    COALESCE(a.distinct_raw_foods, 0)::numeric / NULLIF(d.foods, 0)::numeric
        AS raw_coverage
FROM public.nutrients AS n
CROSS JOIN denominator AS d
LEFT JOIN aggregated AS a ON a.nutrient_code = n.code
ORDER BY n.code
"""

COVERAGE_SUMMARY_SQL = f"""
WITH {_CURRENT_CTE}
SELECT
    (SELECT count(DISTINCT food_id) FROM current_food) AS denominator_foods,
    (SELECT count(*) FROM observation) AS observations,
    (SELECT count(*) FROM observation WHERE amount IS NOT NULL)
        AS quantitative_observations,
    (SELECT count(*) FROM observation WHERE amount IS NULL)
        AS nonquantitative_observations,
    (SELECT count(*) FROM observation
      WHERE raw_value IS NOT NULL AND btrim(raw_value) <> '') AS raw_observations,
    (SELECT count(*) FROM observation
      WHERE amount IS NULL
        AND raw_value IS NOT NULL
        AND btrim(raw_value) <> '') AS raw_only_observations,
    (SELECT count(*) FROM public.nutrients) AS defined_nutrients,
    (SELECT count(*) FROM public.nutrients AS n
      WHERE EXISTS (
          SELECT 1 FROM observation AS o
          WHERE o.nutrient_code = n.code
      )) AS populated_nutrients,
    (SELECT count(*) FROM public.nutrients AS n
      WHERE EXISTS (
          SELECT 1 FROM observation AS o
          WHERE o.nutrient_code = n.code
            AND o.amount IS NOT NULL
      )) AS quantitative_nutrients,
    (SELECT count(*) FROM public.nutrients AS n
      WHERE EXISTS (
          SELECT 1 FROM observation AS o
          WHERE o.nutrient_code = n.code
            AND o.raw_value IS NOT NULL
            AND btrim(o.raw_value) <> ''
      )) AS raw_nutrients,
    (SELECT count(DISTINCT food_id) FROM observation)
        AS distinct_foods_with_observations,
    (SELECT count(DISTINCT food_id) FROM observation WHERE amount IS NOT NULL)
        AS distinct_foods_with_quantitative,
    (SELECT count(DISTINCT food_id) FROM observation
      WHERE raw_value IS NOT NULL AND btrim(raw_value) <> '')
        AS distinct_foods_with_raw,
    (SELECT count(DISTINCT ROW(food_id, nutrient_code)) FROM observation
      WHERE nutrient_code IS NOT NULL AND btrim(nutrient_code) <> '')
        AS distinct_food_nutrient_pairs,
    (SELECT count(DISTINCT ROW(food_id, nutrient_code)) FROM observation
      WHERE nutrient_code IS NOT NULL
        AND btrim(nutrient_code) <> ''
        AND amount IS NOT NULL)
        AS distinct_quantitative_food_nutrient_pairs,
    (SELECT count(*) FROM observation AS o
      WHERE o.nutrient_code IS NULL
         OR btrim(o.nutrient_code) = ''
         OR NOT EXISTS (
             SELECT 1 FROM public.nutrients AS n WHERE n.code = o.nutrient_code
         )) AS observations_without_definition
"""

TABLE_COUNTS_SQL = """
SELECT
    (SELECT count(*) FROM public.data_sources) AS data_sources,
    (SELECT count(*) FROM public.data_source_versions) AS data_source_versions,
    (SELECT count(*) FROM public.active_releases) AS active_releases,
    (SELECT count(*) FROM public.foods) AS foods,
    (SELECT count(*) FROM public.food_source_records) AS food_source_records,
    (SELECT count(*) FROM public.nutrients) AS nutrients,
    (SELECT count(*) FROM public.nutrient_mappings) AS nutrient_mappings,
    (SELECT count(*) FROM public.food_nutrients) AS food_nutrients,
    (SELECT count(*) FROM public.food_portions) AS food_portions,
    (SELECT count(*) FROM public.food_aliases) AS food_aliases,
    (SELECT count(*) FROM public.import_tasks) AS import_tasks,
    (SELECT count(*) FROM public.data_quality_issues) AS data_quality_issues
"""

DATASETS_SQL = """
SELECT code, institution, title, region, license, homepage
FROM public.data_sources
ORDER BY code
"""

INSTITUTIONS_SQL = """
SELECT institution, count(*)::bigint AS datasets
FROM public.data_sources
GROUP BY institution
ORDER BY institution NULLS LAST
"""

VERSIONS_SQL = """
SELECT id, source_code, version, official_url, sha256, archive_name, imported_at
FROM public.data_source_versions
ORDER BY source_code, id
"""

ACTIVE_RELEASES_SQL = """
SELECT source_code, version_id
FROM public.active_releases
ORDER BY source_code
"""

ACTIVE_BY_SOURCE_SQL = """
SELECT
    ar.source_code,
    count(DISTINCT r.food_id)::bigint AS active_foods,
    count(fn.row_key)::bigint AS active_observations,
    count(fn.row_key) FILTER (WHERE fn.amount IS NOT NULL)::bigint
        AS active_quantitative_observations,
    count(fn.row_key) FILTER (
        WHERE fn.raw_value IS NOT NULL AND btrim(fn.raw_value) <> ''
    )::bigint AS active_raw_observations
FROM public.active_releases AS ar
LEFT JOIN public.foods AS f
  ON f.source_code = ar.source_code
LEFT JOIN public.food_source_records AS r
  ON r.food_id = f.id
 AND r.version_id = ar.version_id
LEFT JOIN public.food_nutrients AS fn
  ON fn.food_id = r.food_id
 AND fn.version_id = r.version_id
GROUP BY ar.source_code
ORDER BY ar.source_code
"""

CHINESE_SUMMARY_SQL = """
WITH current_food AS MATERIALIZED (
    SELECT DISTINCT f.id AS food_id, r.name_zh
    FROM public.foods AS f
    JOIN public.active_releases AS ar
      ON ar.source_code = f.source_code
    JOIN public.food_source_records AS r
      ON r.version_id = ar.version_id
     AND r.food_id = f.id
),
chinese_alias AS MATERIALIZED (
    SELECT a.food_id, a.kind
    FROM public.food_aliases AS a
    JOIN public.foods AS f ON f.id = a.food_id
    JOIN public.active_releases AS ar
      ON ar.source_code = f.source_code
     AND ar.version_id = a.version_id
    WHERE a.kind IN ('zh', 'zh-Hant', 'pinyin')
      AND a.alias IS NOT NULL
      AND btrim(a.alias) <> ''
)
SELECT
    (SELECT count(DISTINCT food_id) FROM current_food) AS denominator_foods,
    (SELECT count(DISTINCT food_id) FROM current_food
      WHERE name_zh IS NOT NULL AND btrim(name_zh) <> '') AS name_zh_foods,
    (SELECT count(*) FROM chinese_alias) AS alias_rows,
    (SELECT count(DISTINCT food_id) FROM chinese_alias) AS alias_foods,
    (SELECT count(DISTINCT food_id) FROM (
        SELECT food_id FROM current_food
        WHERE name_zh IS NOT NULL AND btrim(name_zh) <> ''
        UNION
        SELECT food_id FROM chinese_alias
    ) AS covered) AS name_or_alias_foods
"""

CHINESE_KINDS_SQL = """
WITH kinds(kind) AS (
    VALUES ('zh'::text), ('zh-Hant'::text), ('pinyin'::text)
),
chinese_alias AS (
    SELECT a.food_id, a.kind
    FROM public.food_aliases AS a
    JOIN public.foods AS f ON f.id = a.food_id
    JOIN public.active_releases AS ar
      ON ar.source_code = f.source_code
     AND ar.version_id = a.version_id
    WHERE a.kind IN ('zh', 'zh-Hant', 'pinyin')
      AND a.alias IS NOT NULL
      AND btrim(a.alias) <> ''
)
SELECT
    k.kind,
    count(DISTINCT ca.food_id)::bigint AS foods
FROM kinds AS k
LEFT JOIN chinese_alias AS ca ON ca.kind = k.kind
GROUP BY k.kind
ORDER BY CASE k.kind
    WHEN 'zh' THEN 0
    WHEN 'zh-Hant' THEN 1
    WHEN 'pinyin' THEN 2
    ELSE 3
END
"""

TRACE_SQL = """
WITH current_food AS (
    SELECT DISTINCT f.id AS food_id
    FROM public.foods AS f
    JOIN public.active_releases AS ar
      ON ar.source_code = f.source_code
    JOIN public.food_source_records AS r
      ON r.version_id = ar.version_id
     AND r.food_id = f.id
),
joined AS (
    SELECT
        r.food_id,
        r.content_hash,
        v.official_url,
        v.sha256,
        v.archive_name
    FROM public.food_source_records AS r
    JOIN public.foods AS f ON f.id = r.food_id
    JOIN public.active_releases AS ar
      ON ar.version_id = r.version_id
     AND ar.source_code = f.source_code
    JOIN public.data_source_versions AS v
      ON v.id = ar.version_id
     AND v.source_code = ar.source_code
    JOIN public.data_sources AS ds
      ON ds.code = v.source_code
)
SELECT
    (SELECT count(DISTINCT food_id) FROM current_food) AS active_foods,
    count(*) AS joined_rows,
    count(DISTINCT food_id) AS joined_foods,
    (SELECT count(DISTINCT food_id) FROM current_food) - count(DISTINCT food_id)
        AS unjoined_foods,
    count(*) FILTER (
        WHERE official_url IS NOT NULL AND btrim(official_url) <> ''
    ) AS with_official_url,
    count(*) FILTER (
        WHERE sha256 IS NOT NULL AND btrim(sha256) <> ''
    ) AS with_sha256,
    count(*) FILTER (
        WHERE archive_name IS NOT NULL AND btrim(archive_name) <> ''
    ) AS with_archive_name,
    count(*) FILTER (
        WHERE content_hash IS NOT NULL AND btrim(content_hash) <> ''
    ) AS with_content_hash,
    count(*) FILTER (
        WHERE official_url IS NOT NULL AND btrim(official_url) <> ''
          AND sha256 IS NOT NULL AND btrim(sha256) <> ''
          AND archive_name IS NOT NULL AND btrim(archive_name) <> ''
          AND content_hash IS NOT NULL AND btrim(content_hash) <> ''
    ) AS traceable_rows
FROM joined
"""

ACTIVE_ISSUE_GROUPS_SQL = """
SELECT
    ar.source_code,
    dqi.issue,
    count(*)::bigint AS count,
    count(DISTINCT dqi.detail)::bigint AS distinct_details
FROM public.data_quality_issues AS dqi
JOIN public.active_releases AS ar
  ON ar.version_id = dqi.version_id
LEFT JOIN public.foods AS f
  ON f.id = dqi.food_id
WHERE f.id IS NULL OR f.source_code = ar.source_code
GROUP BY ar.source_code, dqi.issue
ORDER BY ar.source_code, dqi.issue
"""

ACTIVE_ISSUE_TOTAL_SQL = """
SELECT count(*)::bigint AS total
FROM public.data_quality_issues AS dqi
JOIN public.active_releases AS ar
  ON ar.version_id = dqi.version_id
LEFT JOIN public.foods AS f
  ON f.id = dqi.food_id
WHERE f.id IS NULL OR f.source_code = ar.source_code
"""

ALL_ISSUE_TOTAL_SQL = """
SELECT count(*)::bigint AS total
FROM public.data_quality_issues
"""

IMPORT_TASKS_SQL = """
SELECT id, source_code, version, status, message, created_at, added, modified, retired
FROM public.import_tasks
ORDER BY id
"""

IMPORT_STATUS_SQL = """
SELECT status, count(*)::bigint AS count
FROM public.import_tasks
GROUP BY status
ORDER BY status NULLS LAST
"""

FOOD_SQL = """
SELECT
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
    content_hash,
    source_code,
    food_key
FROM public.current_foods
WHERE source_code = %(source)s
  AND food_key = %(food_key)s
"""

NUTRIENT_SQL = """
SELECT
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
    raw,
    source_code,
    food_key
FROM public.current_nutrients
WHERE source_code = %(source)s
  AND food_key = %(food_key)s
ORDER BY nutrient_code NULLS LAST, row_key
"""

PORTION_SQL = """
SELECT
    p.version_id,
    p.food_id,
    p.portion_key,
    p.label,
    p.grams,
    p.raw
FROM public.food_portions AS p
JOIN public.foods AS f ON f.id = p.food_id
JOIN public.active_releases AS ar
  ON ar.source_code = f.source_code
 AND ar.version_id = p.version_id
WHERE f.source_code = %(source)s
  AND f.food_key = %(food_key)s
ORDER BY p.portion_key
"""

ALIAS_SQL = """
SELECT
    a.version_id,
    a.food_id,
    a.alias,
    a.kind
FROM public.food_aliases AS a
JOIN public.foods AS f ON f.id = a.food_id
JOIN public.active_releases AS ar
  ON ar.source_code = f.source_code
 AND ar.version_id = a.version_id
WHERE f.source_code = %(source)s
  AND f.food_key = %(food_key)s
ORDER BY a.kind, a.alias
"""

DEFINITION_SQL = """
SELECT code, name, unit
FROM public.nutrients
WHERE code = ANY(%(codes)s)
ORDER BY code
"""

PROVENANCE_SQL = """
SELECT
    ds.code AS ds_code,
    ds.institution AS ds_institution,
    ds.title AS ds_title,
    ds.region AS ds_region,
    ds.license AS ds_license,
    ds.homepage AS ds_homepage,
    v.id AS version_id,
    v.source_code AS version_source_code,
    v.version AS version,
    v.official_url AS official_url,
    v.sha256 AS sha256,
    v.archive_name AS archive_name,
    v.imported_at AS imported_at,
    f.id AS food_id,
    f.source_code AS food_source_code,
    f.food_key AS food_key,
    r.version_id AS record_version_id,
    r.food_id AS record_food_id,
    r.content_hash AS content_hash,
    r.name_original AS name_original,
    r.name_zh AS name_zh,
    r.name_en AS name_en
FROM public.foods AS f
JOIN public.active_releases AS ar
  ON ar.source_code = f.source_code
JOIN public.data_source_versions AS v
  ON v.id = ar.version_id
 AND v.source_code = ar.source_code
JOIN public.data_sources AS ds
  ON ds.code = v.source_code
JOIN public.food_source_records AS r
  ON r.version_id = v.id
 AND r.food_id = f.id
WHERE f.source_code = %(source)s
  AND f.food_key = %(food_key)s
LIMIT 2
"""

class CLIError(Exception):
    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code

class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        raise CLIError(message, code=2)

def load_module(name: str):
    return importlib.import_module(name)

def scrub_text(value: str) -> str:
    text = _DSN_RE.sub("[redacted]", value)
    return _SECRET_ASSIGN_RE.sub(r"\1\2[redacted]", text)

def plain(value):
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            name = str(key)
            if name.lower() in _SECRET_KEYS:
                continue
            cleaned[name] = plain(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value

def encode_json(payload) -> bytes:
    text = json.dumps(plain(payload), ensure_ascii=False, default=str, indent=2)
    return (text + "\n").encode("utf-8")

def write_bytes(stream, payload: bytes) -> None:
    buffer = getattr(stream, "buffer", None)
    if buffer is not None:
        buffer.write(payload)
        buffer.flush()
        return
    stream.write(payload.decode("utf-8"))
    stream.flush()

def emit(payload, *, output: Path | None = None) -> None:
    encoded = encode_json(payload)
    if output is not None:
        if output.exists() and output.is_dir():
            raise CLIError(f"output path is a directory: {output}", code=2)
        if output.parent and str(output.parent) not in {"", "."}:
            output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(encoded)
    write_bytes(sys.stdout, encoded)

def emit_error(message: str) -> None:
    write_bytes(sys.stderr, encode_json({"error": scrub_text(message)}))

def database_url() -> str:
    value = os.environ.get("DATABASE_URL")
    if value is None or not value.strip():
        raise CLIError("DATABASE_URL is not set")
    return value.strip()

def normalize_dsn(dsn: str) -> str:
    scheme, separator, rest = dsn.partition("://")
    if separator != "://" or not rest:
        return dsn
    base = scheme.split("+", 1)[0].lower()
    if base not in {"postgres", "postgresql"}:
        return dsn
    return f"postgresql://{rest}"

def project_markers(path: Path) -> bool:
    try:
        if (path / "alembic.ini").is_file():
            return True
        if (path / "pyproject.toml").is_file() and (path / "laylife").is_dir():
            return True
        if (path / "laylife").is_dir() and (path / "data").is_dir():
            return True
    except OSError:
        return False
    return False

def find_project_root() -> Path:
    here = Path(__file__).resolve()
    ordered = [here.parent.parent, here.parent.parent.parent, Path.cwd()]
    seen: set[Path] = set()
    for seed in ordered:
        for candidate in (seed, *seed.parents):
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            if project_markers(resolved):
                return resolved
    return Path.cwd()

def nearby_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            return
        if resolved in seen:
            return
        seen.add(resolved)
        roots.append(resolved)

    cwd = Path.cwd()
    add(cwd)
    for parent in cwd.parents:
        add(parent)
    here = Path(__file__).resolve()
    add(here.parent.parent)
    add(here.parent.parent.parent)
    return roots

def raw_dir() -> Path:
    path = find_project_root() / "data" / "raw"
    path.mkdir(parents=True, exist_ok=True)
    return path

def default_index_dir() -> Path:
    candidate = find_project_root() / "data" / "index"
    if candidate.is_dir():
        return candidate.resolve()
    return Path("data") / "index"

def pinned_archive(filename: str) -> Path:
    raw = (find_project_root() / "data" / "raw").resolve()
    try:
        candidate = (raw / filename).resolve()
    except OSError as exc:
        raise CLIError("manifest filename is not usable") from exc
    if candidate == raw or not candidate.is_relative_to(raw):
        raise CLIError("manifest filename escapes data/raw")
    return candidate

def manifest_view(code: str, meta: dict) -> dict:
    view = {"code": code}
    for field in _MANIFEST_FIELDS:
        view[field] = meta.get(field)
    return view

def require_manifest(manifests: dict, code: str) -> dict:
    try:
        meta = manifests[code]
    except (KeyError, TypeError):
        known = ", ".join(str(key) for key in manifests) if isinstance(manifests, dict) else ""
        suffix = f"; known: {known}" if known else ""
        raise CLIError(f"unknown source: {code}{suffix}", code=2) from None
    if not isinstance(meta, dict):
        raise CLIError(f"invalid manifest: {code}")
    return meta

def require_identifier(value: str, label: str) -> str:
    if value is None or value == "" or str(value).strip() == "":
        raise CLIError(f"{label} is empty", code=2)
    if "\x00" in str(value):
        raise CLIError(f"{label} contains NUL", code=2)
    return str(value)

def contains_pattern(query: str) -> str:
    escaped = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"

def positive_limit(value: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("limit must be an integer") from exc
    if number < 1:
        raise argparse.ArgumentTypeError("limit must be >= 1")
    return number

class connection:
    def __init__(self):
        self.conn = None

    def __enter__(self):
        psycopg = load_module("psycopg")
        rows = load_module("psycopg.rows")
        try:
            dsn = normalize_dsn(database_url())
            self.conn = psycopg.connect(
                dsn,
                row_factory=rows.dict_row,
                application_name="laylife-cli",
            )
            self.conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            self.conn.read_only = True
        except CLIError:
            raise
        except Exception as exc:
            raise CLIError(scrub_text(str(exc))) from None
        return self.conn

    def __exit__(self, exc_type, exc, traceback):
        if self.conn is not None:
            try:
                self.conn.rollback()
            finally:
                self.conn.close()
        return False

def connect():
    return connection()

def query_all(conn, statement, params=None):
    with conn.cursor() as cur:
        cur.execute(statement, params)
        if cur.description is None:
            return []
        return [dict(row) for row in cur.fetchall()]

def query_one(conn, statement, params=None):
    rows = query_all(conn, statement, params)
    if len(rows) != 1:
        raise CLIError("expected one result row")
    return rows[0]

def extension_schema(conn, name: str) -> str | None:
    rows = query_all(
        conn,
        """
        SELECT n.nspname
        FROM pg_extension AS e
        JOIN pg_namespace AS n ON n.oid = e.extnamespace
        WHERE e.extname = %(name)s
        """,
        {"name": name},
    )
    if not rows:
        return None
    schema = rows[0].get("nspname")
    if not isinstance(schema, str) or not schema:
        return None
    return schema

def build_search_statement(unaccent_schema: str | None, trgm_schema: str | None):
    sql = load_module("psycopg.sql")
    compose = sql.SQL
    identifier = sql.Identifier

    def fold(expression: str):
        base = compose(expression)
        if not unaccent_schema:
            return base
        return compose("{}({})").format(identifier(unaccent_schema, "unaccent"), base)

    fold_alias = fold("lower(a.alias)")
    fold_query = fold("lower(%(q)s)")
    fold_pattern = fold("lower(%(pat)s)")
    if unaccent_schema:
        accent_match = compose("OR {} = {}").format(fold_alias, fold_query)
        accent_rank = compose("WHEN {} = {} THEN 'accent'").format(fold_alias, fold_query)
        accent_rank_num = compose("WHEN {} = {} THEN 2").format(fold_alias, fold_query)
    else:
        accent_match = compose("")
        accent_rank = compose("")
        accent_rank_num = compose("")
    if trgm_schema:
        similarity = compose("{}({}, {})").format(
            identifier(trgm_schema, "similarity"),
            fold_alias,
            fold_query,
        )
        similarity_predicate = compose(
            "OR (char_length(%(q)s) >= %(min_chars)s AND {} >= %(min_sim)s)"
        ).format(similarity)
    else:
        similarity = compose("NULL::double precision")
        similarity_predicate = compose("")
    return compose(
        """
        SELECT
            source_code,
            food_key,
            name_original,
            name_zh,
            name_en,
            category,
            state,
            matched_alias,
            matched_kind,
            match,
            similarity
        FROM (
            SELECT DISTINCT ON (source_code, food_key)
                source_code,
                food_key,
                name_original,
                name_zh,
                name_en,
                category,
                state,
                matched_alias,
                matched_kind,
                match,
                similarity,
                match_rank
            FROM (
                SELECT
                    f.source_code,
                    f.food_key,
                    r.name_original,
                    r.name_zh,
                    r.name_en,
                    r.category,
                    r.state,
                    a.alias AS matched_alias,
                    a.kind AS matched_kind,
                    CASE
                        WHEN a.alias = %(q)s THEN 'exact'
                        WHEN lower(a.alias) = lower(%(q)s)
                          OR lower(a.alias) = %(q_fold)s THEN 'casefold'
                        {accent_rank}
                        WHEN a.alias ILIKE %(pat)s ESCAPE '!'
                          OR {fold_alias} ILIKE {fold_pattern} ESCAPE '!' THEN 'ilike'
                        ELSE 'similarity'
                    END AS match,
                    CASE
                        WHEN a.alias = %(q)s AND a.curated THEN -1
                        WHEN a.alias = %(q)s THEN 0
                        WHEN lower(a.alias) = lower(%(q)s)
                          OR lower(a.alias) = %(q_fold)s THEN 1
                        {accent_rank_num}
                        WHEN a.alias ILIKE %(pat)s ESCAPE '!'
                          OR {fold_alias} ILIKE {fold_pattern} ESCAPE '!' THEN 3
                        ELSE 4
                    END AS match_rank,
                    {similarity} AS similarity
                FROM public.search_food_aliases AS a
                JOIN public.foods AS f ON f.id = a.food_id
                JOIN public.active_releases AS ar
                  ON ar.source_code = f.source_code
                 AND ar.version_id = a.version_id
                JOIN public.food_source_records AS r
                  ON r.version_id = a.version_id
                 AND r.food_id = a.food_id
                WHERE (
                    a.alias = %(q)s
                    OR lower(a.alias) = lower(%(q)s)
                    OR lower(a.alias) = %(q_fold)s
                    {accent_match}
                    OR a.alias ILIKE %(pat)s ESCAPE '!'
                    OR {fold_alias} ILIKE {fold_pattern} ESCAPE '!'
                    {similarity_predicate}
                )
            ) AS scored
            ORDER BY
                source_code,
                food_key,
                match_rank,
                similarity DESC NULLS LAST,
                char_length(matched_alias),
                matched_alias,
                matched_kind
        ) AS deduped
        ORDER BY match_rank, similarity DESC NULLS LAST, source_code, food_key
        LIMIT %(limit)s
        """
    ).format(
        accent_rank=accent_rank,
        accent_rank_num=accent_rank_num,
        accent_match=accent_match,
        fold_alias=fold_alias,
        fold_pattern=fold_pattern,
        similarity=similarity,
        similarity_predicate=similarity_predicate,
    )

def ensure_import_path(root: Path) -> None:
    candidates = [root]
    if root.name == "laylife":
        candidates.insert(0, root.parent)
    for candidate in candidates:
        entry = str(candidate)
        if entry and entry not in sys.path:
            sys.path.insert(0, entry)

def find_alembic_ini() -> Path | None:
    env = os.environ.get("ALEMBIC_CONFIG")
    if env:
        candidate = Path(env)
        if candidate.is_file():
            return candidate
    preferred: list[Path] = []
    fallback: list[Path] = []
    for root in nearby_roots():
        ini = root / "alembic.ini"
        if not ini.is_file():
            continue
        if (root / "laylife").is_dir():
            preferred.append(ini)
        else:
            fallback.append(ini)
    if preferred:
        return preferred[0]
    if fallback:
        return fallback[0]
    return None

def find_script_location() -> Path | None:
    paired: list[Path] = []
    loose: list[Path] = []
    for root in nearby_roots():
        for name in ("alembic", "migrations"):
            script = root / name
            if not (script / "env.py").is_file():
                continue
            if (root / "laylife").is_dir():
                paired.append(script)
            else:
                loose.append(script)
    if paired:
        return paired[0]
    if loose:
        return loose[0]
    return None

def bind_database(cfg) -> None:
    dsn = database_url()
    cfg.set_main_option("sqlalchemy.url", dsn.replace("%", "%%"))

def configure_alembic():
    ini = find_alembic_ini()
    buffer = io.StringIO()
    config_module = load_module("alembic.config")
    if ini is not None:
        cfg = config_module.Config(str(ini), stdout=buffer)
        script = cfg.get_main_option("script_location")
        if script:
            location = Path(script)
            if not location.is_absolute():
                location = ini.parent / location
            location = location.resolve()
            cfg.set_main_option("script_location", str(location))
            ensure_import_path(location.parent)
        else:
            ensure_import_path(ini.parent)
    else:
        script_path = find_script_location()
        if script_path is None:
            raise CLIError("alembic configuration not found")
        cfg = config_module.Config(stdout=buffer)
        resolved = script_path.resolve()
        cfg.set_main_option("script_location", str(resolved))
        ensure_import_path(resolved.parent)
    bind_database(cfg)
    return cfg

def load_sources():
    module = load_module("laylife.sources")
    manifests = module.SOURCES
    if not isinstance(manifests, dict):
        raise CLIError("SOURCES is not a dict")
    return module, manifests

def cmd_sources(_args) -> None:
    _module, manifests = load_sources()
    emit([manifest_view(str(code), meta if isinstance(meta, dict) else {}) for code, meta in manifests.items()])

def cmd_download(args) -> None:
    module, manifests = load_sources()
    codes = [require_identifier(args.source, "source")] if args.source else list(manifests)
    for code in codes:
        require_manifest(manifests, code)
    directory = raw_dir()
    downloaded = []
    for code in codes:
        path = module.download(code, directory)
        downloaded.append({"code": code, "path": str(Path(path))})
    emit(downloaded)

def cmd_migrate(_args) -> None:
    database_url()
    cfg = configure_alembic()
    command = load_module("alembic.command")
    try:
        command.upgrade(cfg, "head")
    except CLIError:
        raise
    except SystemExit as exc:
        message = exc.code if isinstance(exc.code, str) else "alembic upgrade failed"
        code = exc.code if isinstance(exc.code, int) else 1
        raise CLIError(scrub_text(str(message)), code=code) from None
    except Exception as exc:
        raise CLIError(scrub_text(str(exc))) from None
    emit({"command": "migrate", "revision": "head"})

def cmd_import(args) -> None:
    _module, manifests = load_sources()
    code = require_identifier(args.source, "source")
    meta = dict(require_manifest(manifests, code))
    if args.path is not None:
        path = Path(args.path)
    else:
        filename = meta.get("filename")
        if not filename:
            raise CLIError(f"manifest has no filename: {code}")
        path = pinned_archive(str(filename))
    if not path.is_file():
        raise CLIError(f"archive not found: {path}")
    database_url()
    loader = load_module("laylife.loader")
    result = loader.import_release(
        database_url(),
        code,
        path,
        source=dict(meta),
        index_dir=default_index_dir(),
    )
    emit(result)

def cmd_update(args) -> None:
    module, manifests = load_sources()
    codes = [require_identifier(args.source, "source")] if args.source else list(manifests)
    selected = []
    for code in codes:
        selected.append((code, dict(require_manifest(manifests, code))))
    database_url()
    loader = load_module("laylife.loader")
    directory = raw_dir()
    index = default_index_dir()
    results = []
    for code, meta in selected:
        path = module.download(code, directory)
        imported = loader.import_release(
            database_url(),
            code,
            Path(path),
            source=dict(meta),
            index_dir=index,
        )
        results.append(
            {
                "workflow": ["manifest", "download", "import"],
                "code": code,
                "manifest": manifest_view(code, meta),
                "path": str(Path(path)),
                "import": imported,
            }
        )
    emit(results)

def cmd_search(args) -> None:
    query = require_identifier(args.query, "query").strip()
    if query == "":
        raise CLIError("query is empty", code=2)
    if len(query) > 300:
        raise CLIError("query is too long", code=2)
    limit = args.limit
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise CLIError("limit must be a positive integer", code=2)
    params = {
        "q": query,
        "q_fold": query.casefold(),
        "pat": contains_pattern(query),
        "limit": limit,
        "min_sim": _MIN_SIMILARITY,
        "min_chars": _MIN_TRIGRAM_CHARS,
    }
    with connect() as conn:
        unaccent_schema = extension_schema(conn, "unaccent")
        trgm_schema = extension_schema(conn, "pg_trgm")
        rows = query_all(conn, build_search_statement(unaccent_schema, trgm_schema), params)
    emit(
        {
            "query": query,
            "limit": limit,
            "extensions": {
                "unaccent": unaccent_schema is not None,
                "pg_trgm": trgm_schema is not None,
            },
            "results": rows,
        }
    )

def food_params(args) -> dict:
    return {
        "source": require_identifier(args.source, "source"),
        "food_key": require_identifier(args.food_key, "food_key"),
    }

def require_one_food(rows: list, source: str, food_key: str) -> dict:
    if not rows:
        raise CLIError(f"not found: {source} {food_key}")
    if len(rows) > 1:
        raise CLIError(f"multiple current records: {source} {food_key}")
    return rows[0]

def cmd_detail(args) -> None:
    params = food_params(args)
    with connect() as conn:
        food = require_one_food(
            query_all(conn, FOOD_SQL, params),
            params["source"],
            params["food_key"],
        )
        nutrients = query_all(conn, NUTRIENT_SQL, params)
        portions = query_all(conn, PORTION_SQL, params)
        aliases = query_all(conn, ALIAS_SQL, params)
        codes = sorted({row["nutrient_code"] for row in nutrients if row.get("nutrient_code")})
        definitions = query_all(conn, DEFINITION_SQL, {"codes": codes}) if codes else []
    emit(
        {
            "food": food,
            "nutrients": nutrients,
            "portions": portions,
            "aliases": aliases,
            "nutrient_definitions": definitions,
        }
    )

def provenance_payload(row: dict) -> dict:
    return {
        "data_sources": {
            "code": row["ds_code"],
            "institution": row["ds_institution"],
            "title": row["ds_title"],
            "region": row["ds_region"],
            "license": row["ds_license"],
            "homepage": row["ds_homepage"],
        },
        "data_source_versions": {
            "id": row["version_id"],
            "source_code": row["version_source_code"],
            "version": row["version"],
            "official_url": row["official_url"],
            "sha256": row["sha256"],
            "archive_name": row["archive_name"],
            "imported_at": row["imported_at"],
        },
        "foods": {
            "id": row["food_id"],
            "source_code": row["food_source_code"],
            "food_key": row["food_key"],
        },
        "food_source_records": {
            "version_id": row["record_version_id"],
            "food_id": row["record_food_id"],
            "content_hash": row["content_hash"],
            "name_original": row["name_original"],
            "name_zh": row["name_zh"],
            "name_en": row["name_en"],
        },
    }

def cmd_provenance(args) -> None:
    params = food_params(args)
    with connect() as conn:
        rows = query_all(conn, PROVENANCE_SQL, params)
    row = require_one_food(rows, params["source"], params["food_key"])
    emit(provenance_payload(row))

def cmd_versions(_args) -> None:
    with connect() as conn:
        emit(
            {
                "data_source_versions": query_all(conn, VERSIONS_SQL),
                "active_releases": query_all(conn, ACTIVE_RELEASES_SQL),
            }
        )

def cmd_quality(_args) -> None:
    with connect() as conn:
        emit(
            {
                "scope": "active",
                "total": query_one(conn, ACTIVE_ISSUE_TOTAL_SQL)["total"],
                "groups": query_all(conn, ACTIVE_ISSUE_GROUPS_SQL),
            }
        )

def cmd_coverage(_args) -> None:
    with connect() as conn:
        emit(
            {
                "summary": query_one(conn, COVERAGE_SUMMARY_SQL),
                "nutrients": query_all(conn, COVERAGE_SQL),
            }
        )

def build_report(conn) -> dict:
    tables = query_one(conn, TABLE_COUNTS_SQL)
    summary = query_one(conn, COVERAGE_SUMMARY_SQL)
    chinese = query_one(conn, CHINESE_SUMMARY_SQL)
    chinese["alias_kinds"] = query_all(conn, CHINESE_KINDS_SQL)
    return {
        "sources": {
            "all": tables["data_sources"],
            "current": tables["active_releases"],
        },
        "datasets": query_all(conn, DATASETS_SQL),
        "institutions": query_all(conn, INSTITUTIONS_SQL),
        "versions": {
            "all": tables["data_source_versions"],
            "current": tables["active_releases"],
            "data_source_versions": query_all(conn, VERSIONS_SQL),
            "active_releases": query_all(conn, ACTIVE_RELEASES_SQL),
        },
        "food_source_records": tables["food_source_records"],
        "foods": tables["foods"],
        "food_nutrients": tables["food_nutrients"],
        "active_foods": summary["denominator_foods"],
        "active_observations": summary["observations"],
        "active_quantitative_observations": summary["quantitative_observations"],
        "active_nonquantitative_observations": summary["nonquantitative_observations"],
        "active_raw_observations": summary["raw_observations"],
        "active_raw_only_observations": summary["raw_only_observations"],
        "distinct_active_foods_with_observations": summary["distinct_foods_with_observations"],
        "distinct_active_foods_with_quantitative": summary["distinct_foods_with_quantitative"],
        "distinct_active_foods_with_raw": summary["distinct_foods_with_raw"],
        "distinct_active_food_nutrient_pairs": summary["distinct_food_nutrient_pairs"],
        "distinct_active_quantitative_food_nutrient_pairs": summary[
            "distinct_quantitative_food_nutrient_pairs"
        ],
        "nutrients_defined": summary["defined_nutrients"],
        "nutrients_populated": summary["populated_nutrients"],
        "nutrients_quantitative": summary["quantitative_nutrients"],
        "nutrients_raw": summary["raw_nutrients"],
        "observations_without_definition": summary["observations_without_definition"],
        "active_by_source": query_all(conn, ACTIVE_BY_SOURCE_SQL),
        "chinese_coverage": chinese,
        "traceability": query_one(conn, TRACE_SQL),
        "nutrient_coverage": query_all(conn, COVERAGE_SQL),
        "issues": {
            "scope": "active",
            "all": query_one(conn, ALL_ISSUE_TOTAL_SQL)["total"],
            "active": query_one(conn, ACTIVE_ISSUE_TOTAL_SQL)["total"],
            "groups": query_all(conn, ACTIVE_ISSUE_GROUPS_SQL),
        },
        "import_history": query_all(conn, IMPORT_TASKS_SQL),
        "import_status": query_all(conn, IMPORT_STATUS_SQL),
        "tables": tables,
    }

def cmd_report(args) -> None:
    with connect() as conn:
        payload = build_report(conn)
    emit(payload, output=args.output)

def build_parser() -> Parser:
    parser = Parser(
        prog="laylife",
        description=(
            "LayLife data CLI. Database commands read DATABASE_URL and never print it."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True, parser_class=Parser)

    def add(name: str, help_text: str) -> Parser:
        return sub.add_parser(
            name,
            help=help_text,
            description=help_text,
            formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        )

    sources = add("sources", "list pinned source manifests")
    sources.set_defaults(func=cmd_sources)

    download = add("download", "download pinned source archives into data/raw")
    download.add_argument("source", nargs="?", help="source code; omit to download every manifest")
    download.set_defaults(func=cmd_download)

    migrate = add("migrate", "run Alembic upgrade head")
    migrate.set_defaults(func=cmd_migrate)

    import_command = add("import", "import one pinned or explicit source archive")
    import_command.add_argument("source", help="source code")
    import_command.add_argument(
        "--path",
        type=Path,
        help="archive path; default is the pinned file under data/raw",
    )
    import_command.set_defaults(func=cmd_import)

    update = add("update", "download each pinned manifest URL and import that archive")
    update.add_argument("source", nargs="?", help="source code; omit to update every manifest")
    update.set_defaults(func=cmd_update)

    search = add("search", "search active foods by alias")
    search.add_argument("query", help="alias text")
    search.add_argument("--limit", type=positive_limit, default=20, metavar="N")
    search.set_defaults(func=cmd_search)

    detail = add("detail", "show the current food, nutrients, portions, and aliases")
    detail.add_argument("source", help="source code")
    detail.add_argument("food_key", help="source food key")
    detail.set_defaults(func=cmd_detail)

    provenance = add("provenance", "show the current version URL, archive hash, and identifiers")
    provenance.add_argument("source", help="source code")
    provenance.add_argument("food_key", help="source food key")
    provenance.set_defaults(func=cmd_provenance)

    versions = add("versions", "list source versions and the active release")
    versions.set_defaults(func=cmd_versions)

    quality = add("quality", "group data-quality issues for active releases")
    quality.set_defaults(func=cmd_quality)

    coverage = add("coverage", "coverage of every nutrient definition against current foods")
    coverage.set_defaults(func=cmd_coverage)

    report = add("report", "write JSON counts for the current database")
    report.add_argument("--output", type=Path, help="also write the JSON report to this path")
    report.set_defaults(func=cmd_report)
    return parser

def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except CLIError as exc:
        emit_error(str(exc))
        return exc.code
    try:
        func = getattr(args, "func", None)
        if func is None:
            parser.print_help()
            return 2
        func(args)
    except CLIError as exc:
        emit_error(str(exc))
        return exc.code
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        emit_error(scrub_text(str(exc)))
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
