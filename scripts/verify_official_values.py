"""Reconcile official nutrient rows with the two local USDA releases.

Acceptance-only reader. It does not import, update, or download data.
DATABASE_URL selects an already populated database and is never printed.
The connection runs in one read-only transaction. The supplied SQL file
must be a single SELECT (or WITH ... SELECT) whose WHERE limits the two
target releases, returning columns in this order:

    dataset, fdc_id, nutrient_row_id, nutrient_id, raw_value, raw_unit

dataset is sr or foundation. Rows are keyed by dataset plus nutrient row id.
Compared fields are FDC food id, nutrient id, numeric amount, and unit.
A missing amount is not zero. Unit text matches only as the same unit
with different spelling or case (UG, µg, μg; kcal, KCAL; kJ, KJ).
A different measure, such as mg against g or kcal against kJ, does not match.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import zipfile
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
PLAN = ROOT / "docs" / "acceptance-plan.md"
SR_SUFFIX = "FoodData_Central_sr_legacy_food_csv_2018-04.zip"
FOUNDATION_SUFFIX = "foundation_food_json_2026-10-29.zip"
DATASETS = ("sr", "foundation")
COLUMNS = (
    "dataset",
    "fdc_id",
    "nutrient_row_id",
    "nutrient_id",
    "raw_value",
    "raw_unit",
)
# fdc_id, nutrient_id, amount, unit key, original unit text
Obs = tuple[int, int, Decimal | None, str | None, str | None]
Key = tuple[str, int]

_MICRO = str.maketrans({"\u00b5": "u", "\u03bc": "u", "\u039c": "u"})


def fail(message: str) -> None:
    print(redact(message), file=sys.stderr)
    raise SystemExit(2)


def redact(message: str) -> str:
    text = str(message)
    secret = os.environ.get("DATABASE_URL") or ""
    if secret:
        text = text.replace(secret, "[redacted]")
    text = re.sub(r"[a-z][a-z0-9+.-]*://\S+", "[redacted]", text, flags=re.I)
    text = re.sub(r"(?i)\b(password|passwd|pwd)\s*=\s*\S+", r"\1=[redacted]", text)
    return text


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            pass


def one_archive(suffix: str) -> Path:
    if not RAW.is_dir():
        fail(f"missing official data directory {RAW}")
    matches = sorted(path for path in RAW.iterdir() if path.is_file() and path.name.endswith(suffix))
    if len(matches) != 1:
        fail(f"expected one data/raw archive ending with {suffix}, found {len(matches)}")
    return matches[0]


def statement_text(sql: str) -> str:
    """Return one SELECT with comments removed. Reject anything else."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        pair = sql[i : i + 2]
        if pair == "--":
            newline = sql.find("\n", i + 2)
            i = n if newline < 0 else newline
            out.append(" ")
            continue
        if pair == "/*":
            end = sql.find("*/", i + 2)
            if end < 0:
                fail("SQL comment is not closed")
            i = end + 2
            out.append(" ")
            continue
        if sql[i] in {"'", '"'}:
            quote = sql[i]
            end = i + 1
            while end < n:
                if sql[end] == quote:
                    if end + 1 < n and sql[end + 1] == quote:
                        end += 2
                        continue
                    end += 1
                    break
                end += 1
            else:
                fail("SQL string is not closed")
            out.append(sql[i:end])
            i = end
            continue
        out.append(sql[i])
        i += 1
    body = "".join(out).strip()
    if body.endswith(";"):
        body = body[:-1].rstrip()
    if not body:
        fail("SQL file is empty")
    code = re.sub(r"'(?:''|[^'])*'", "''", body)
    code = re.sub(r'"(?:[^"]|"")*"', '""', code)
    if ";" in code:
        fail("SQL file must contain one SELECT statement")
    head = code.lstrip().split(None, 1)[0].lower() if code.lstrip() else ""
    if head not in {"select", "with"}:
        fail("SQL file must be a SELECT")
    if re.search(r"\bwhere\b", code, re.I) is None:
        fail("SQL must include an explicit WHERE for the two target releases")
    return body


def unit_key(unit: str | None) -> str | None:
    """Case and micro-sign spelling only. mg stays distinct from g and mcg."""
    if unit is None:
        return None
    text = unit.strip().translate(_MICRO).casefold()
    text = text.replace("\u03bc", "u")
    return text or None


def parse_id(value: object) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError("missing id")
    number: int
    if isinstance(value, int):
        number = value
    elif isinstance(value, Decimal):
        integral = value.to_integral_value()
        if value != integral:
            raise ValueError("non-integral id")
        number = int(integral)
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise ValueError("non-integral id")
    if number <= 0:
        raise ValueError("non-positive id")
    return number


def parse_amount(value: object) -> Decimal | None:
    """Blank and null stay absent. Zero stays zero. Never use binary float."""
    if value is None or isinstance(value, bool):
        if value is None:
            return None
        raise ValueError("boolean amount")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        amount = Decimal(text)
    elif isinstance(value, Decimal):
        amount = value
    elif isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, float):
        if value != value or value in {float("inf"), float("-inf")}:
            raise ValueError("non-finite amount")
        amount = Decimal(str(value))
    else:
        raise ValueError("unsupported amount")
    if not amount.is_finite():
        raise ValueError("non-finite amount")
    return amount


def parse_unit(value: object) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    if isinstance(value, bytes):
        text = value.decode("utf-8")
    else:
        text = str(value)
    text = text.strip()
    if not text:
        return None, None
    return unit_key(text), text


def observation(fdc_id: object, nutrient_id: object, amount: object, unit: object) -> Obs:
    parsed_unit, unit_text = parse_unit(unit)
    return (parse_id(fdc_id), parse_id(nutrient_id), parse_amount(amount), parsed_unit, unit_text)


def same(left: Obs, right: Obs) -> bool:
    return left[0] == right[0] and left[1] == right[1] and left[2] == right[2] and left[3] == right[3]


def differing(left: Obs, right: Obs) -> list[str]:
    fields = []
    for name, index in (("fdc_id", 0), ("nutrient_id", 1), ("raw_value", 2), ("raw_unit", 3)):
        if left[index] != right[index]:
            fields.append(name)
    return fields


def load_samples(path: Path) -> list[tuple[int, str]]:
    if not path.is_file():
        fail(f"missing acceptance plan {path.name}")
    rows: list[tuple[int, str]] = []
    in_section = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_section = line.strip() == "## 独立抽样"
            continue
        if not in_section or not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2 or not cells[1].isdigit():
            continue
        rows.append((int(cells[1]), cells[0]))
    distinct = {fdc_id for fdc_id, _name in rows}
    if len(rows) != 16 or len(distinct) != 16:
        fail(f"expected 16 sample FDC IDs in {path.name}, found {len(rows)}")
    return rows


def zip_member(archive: zipfile.ZipFile, filename: str) -> str:
    names = [
        name
        for name in archive.namelist()
        if name == filename or name.endswith("/" + filename)
    ]
    if not names:
        fail(f"{Path(archive.filename).name} missing {filename}")
    names.sort(key=len)
    return names[0]


def json_member(archive: zipfile.ZipFile) -> str:
    names = [name for name in archive.namelist() if name.endswith(".json") and not name.endswith("/")]
    if not names:
        fail(f"{Path(archive.filename).name} missing a JSON member")
    foundation = [name for name in names if "foundation" in name.lower()]
    pool = foundation or names
    return max(pool, key=lambda name: archive.getinfo(name).file_size)


def add_official(
    official: dict[Key, Obs],
    dataset: str,
    row_id: int,
    obs: Obs,
    duplicate_official: list[int],
    duplicate_conflict: list[int],
) -> None:
    key = (dataset, row_id)
    if key in official:
        duplicate_official[0] += 1
        if not same(official[key], obs):
            duplicate_conflict[0] += 1
        return
    official[key] = obs


def load_sr(official: dict[Key, Obs], counts: Counter[str], absent: Counter[str], duplicates: list[int], conflicts: list[int]) -> None:
    path = one_archive(SR_SUFFIX)
    with zipfile.ZipFile(path) as archive:
        units: dict[int, str | None] = {}
        nutrient_name = zip_member(archive, "nutrient.csv")
        with archive.open(nutrient_name) as binary, io.TextIOWrapper(binary, encoding="utf-8-sig", newline="") as text:
            for row in csv.DictReader(text):
                try:
                    nutrient_id = parse_id(row["id"])
                    _key, unit_text = parse_unit(row.get("unit_name"))
                except (KeyError, ValueError) as exc:
                    fail(f"sr nutrient.csv unreadable: {exc}")
                units[nutrient_id] = unit_text
        nutrient_rows = zip_member(archive, "food_nutrient.csv")
        with archive.open(nutrient_rows) as binary, io.TextIOWrapper(binary, encoding="utf-8-sig", newline="") as text:
            for row in csv.DictReader(text):
                try:
                    row_id = parse_id(row["id"])
                    nutrient_id = parse_id(row["nutrient_id"])
                    if nutrient_id not in units:
                        raise ValueError(f"nutrient_id {nutrient_id} has no unit")
                    obs = observation(row["fdc_id"], nutrient_id, row.get("amount"), units[nutrient_id])
                except (KeyError, ValueError) as exc:
                    fail(f"sr food_nutrient.csv unreadable: {exc}")
                add_official(official, "sr", row_id, obs, duplicates, conflicts)
                counts["sr"] += 1
                if obs[2] is None:
                    absent["sr"] += 1


def load_foundation(official: dict[Key, Obs], counts: Counter[str], absent: Counter[str], duplicates: list[int], conflicts: list[int]) -> None:
    path = one_archive(FOUNDATION_SUFFIX)
    with zipfile.ZipFile(path) as archive:
        member = json_member(archive)
        with archive.open(member) as binary, io.TextIOWrapper(binary, encoding="utf-8-sig") as text:
            payload = json.load(text, parse_float=Decimal)
    foods = payload.get("FoundationFoods") if isinstance(payload, dict) else None
    if not isinstance(foods, list):
        fail("foundation JSON missing FoundationFoods")
    for food in foods:
        try:
            fdc_id = food["fdcId"]
        except (KeyError, TypeError) as exc:
            fail(f"foundation food unreadable: {exc}")
        for item in food.get("foodNutrients") or []:
            try:
                nutrient = item["nutrient"]
                row_id = parse_id(item["id"])
                obs = observation(fdc_id, nutrient["id"], item.get("amount"), nutrient.get("unitName"))
            except (KeyError, TypeError, ValueError) as exc:
                fail(f"foundation nutrient row unreadable: {exc}")
            add_official(official, "foundation", row_id, obs, duplicates, conflicts)
            counts["foundation"] += 1
            if obs[2] is None:
                absent["foundation"] += 1


def load_official() -> tuple[dict[Key, Obs], Counter[str], Counter[str], int, int]:
    official: dict[Key, Obs] = {}
    counts: Counter[str] = Counter()
    absent: Counter[str] = Counter()
    duplicates = [0]
    conflicts = [0]
    load_sr(official, counts, absent, duplicates, conflicts)
    load_foundation(official, counts, absent, duplicates, conflicts)
    return official, counts, absent, duplicates[0], conflicts[0]


def stream_database(sql: str):
    dsn = os.environ.get("DATABASE_URL")
    if not dsn or not dsn.strip():
        fail("DATABASE_URL is not set")
    try:
        import psycopg
        from psycopg.rows import tuple_row
    except ImportError as exc:
        fail(f"psycopg is required: {exc}")
    try:
        conn = psycopg.connect(dsn)
    except Exception as exc:
        fail(f"database connection failed: {exc}")
    try:
        conn.autocommit = False
        conn.read_only = True
        with conn.cursor(name="verify_official_values", row_factory=tuple_row) as cur:
            cur.itersize = 8192
            try:
                cur.execute(sql)
            except Exception as exc:
                fail(f"database query failed: {exc}")
            if len(cur.description or ()) != 6:
                fail(
                    "SELECT must return 6 columns in order: "
                    + ", ".join(COLUMNS)
                )
            try:
                for row in cur:
                    yield row
            except Exception as exc:
                fail(f"database query failed: {exc}")
    finally:
        try:
            conn.rollback()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def dataset_of(value: object) -> str:
    if isinstance(value, bytes):
        text = value.decode("utf-8")
    elif value is None:
        text = ""
    else:
        text = str(value)
    text = text.strip()
    if text not in DATASETS:
        fail(f"unexpected dataset label {text!r}; expected sr or foundation")
    return text


def show_amount(value: Decimal | None) -> str:
    if value is None:
        return "absent"
    return format(value, "f")


def show_unit(value: str | None) -> str:
    return "absent" if value is None else value


def side_dict(obs: Obs) -> dict[str, object]:
    return {
        "fdc_id": obs[0],
        "nutrient_id": obs[1],
        "raw_value": None if obs[2] is None else format(obs[2], "f"),
        "raw_unit": obs[4],
    }


def reconcile(sql: str) -> dict[str, object]:
    samples = load_samples(PLAN)
    sample_ids = {fdc_id for fdc_id, _name in samples}
    official, official_counts, official_absent, duplicate_official, duplicate_conflict = load_official()
    sample_official: Counter[int] = Counter()
    for (dataset, _row_id), obs in official.items():
        if dataset == "sr" and obs[0] in sample_ids:
            sample_official[obs[0]] += 1

    database_counts: Counter[str] = Counter()
    database_absent: Counter[str] = Counter()
    seen: set[Key] = set()
    duplicate_database = 0
    matched = 0
    extra = 0
    mismatched = 0
    mismatch_examples: list[dict[str, object]] = []
    extra_examples: list[dict[str, object]] = []
    sample_database: Counter[int] = Counter()
    sample_matched: Counter[int] = Counter()
    sample_mismatched: Counter[int] = Counter()
    sample_extra: Counter[int] = Counter()

    reader = stream_database(sql)
    try:
        for raw in reader:
            if not isinstance(raw, tuple) or len(raw) != 6:
                fail("database row does not have 6 values")
            try:
                dataset = dataset_of(raw[0])
                row_id = parse_id(raw[2])
                obs = observation(raw[1], raw[3], raw[4], raw[5])
            except (UnicodeError, ValueError) as exc:
                fail(f"database row unreadable: {exc}")
            database_counts[dataset] += 1
            if obs[2] is None:
                database_absent[dataset] += 1
            key = (dataset, row_id)
            if key in seen:
                duplicate_database += 1
                continue
            seen.add(key)
            current = official.get(key)
            if current is None:
                extra += 1
                if dataset == "sr" and obs[0] in sample_ids:
                    sample_database[obs[0]] += 1
                    sample_extra[obs[0]] += 1
                if len(extra_examples) < 10:
                    extra_examples.append(
                        {"dataset": dataset, "nutrient_row_id": row_id, "database": side_dict(obs)}
                    )
                continue
            in_sample = dataset == "sr" and current[0] in sample_ids
            if in_sample:
                sample_database[current[0]] += 1
            if same(current, obs):
                matched += 1
                if in_sample:
                    sample_matched[current[0]] += 1
                continue
            mismatched += 1
            if in_sample:
                sample_mismatched[current[0]] += 1
            if len(mismatch_examples) < 10:
                mismatch_examples.append(
                    {
                        "dataset": dataset,
                        "nutrient_row_id": row_id,
                        "fields": differing(current, obs),
                        "official": side_dict(current),
                        "database": side_dict(obs),
                    }
                )
    finally:
        try:
            reader.close()
        except Exception:
            pass

    missing = 0
    missing_examples: list[dict[str, object]] = []
    sample_missing: Counter[int] = Counter()
    for key, obs in official.items():
        if key in seen:
            continue
        missing += 1
        if obs[0] in sample_ids and key[0] == "sr":
            sample_missing[obs[0]] += 1
        if len(missing_examples) < 10:
            missing_examples.append(
                {
                    "dataset": key[0],
                    "nutrient_row_id": key[1],
                    "official": side_dict(obs),
                }
            )

    official_rows = sum(official_counts.values())
    if official_rows != len(official) + duplicate_official:
        fail("official row accounting failed")
    if len(official) != matched + missing + mismatched:
        fail("official key accounting failed")
    streamed = sum(database_counts.values())
    if streamed != len(seen) + duplicate_database:
        fail("database row accounting failed")
    if len(seen) != matched + extra + mismatched:
        fail("database key accounting failed")

    sample_rows = []
    absent_samples = []
    for fdc_id, name in samples:
        official_rows = sample_official[fdc_id]
        database_rows = sample_database[fdc_id]
        matched_rows = sample_matched[fdc_id]
        missing_rows = sample_missing[fdc_id]
        mismatched_rows = sample_mismatched[fdc_id]
        extra_rows = sample_extra[fdc_id]
        if official_rows != matched_rows + missing_rows + mismatched_rows:
            fail(f"sample {fdc_id} official coverage does not add up")
        if database_rows != matched_rows + mismatched_rows + extra_rows:
            fail(f"sample {fdc_id} database coverage does not add up")
        is_absent = official_rows == 0 or database_rows == 0
        if is_absent:
            absent_samples.append(fdc_id)
        sample_rows.append(
            {
                "fdc_id": fdc_id,
                "name": name,
                "official": official_rows,
                "database": database_rows,
                "matched": matched_rows,
                "missing": missing_rows,
                "mismatched": mismatched_rows,
                "absent": is_absent,
            }
        )

    problem = (
        missing
        or extra
        or mismatched
        or duplicate_official
        or duplicate_conflict
        or duplicate_database
        or absent_samples
    )
    return {
        "ok": not problem,
        "sources": {
            "sr": one_archive(SR_SUFFIX).name,
            "foundation": one_archive(FOUNDATION_SUFFIX).name,
        },
        "counts": {
            "official": {name: official_counts[name] for name in DATASETS},
            "database": {name: database_counts[name] for name in DATASETS},
            "absent_amount": {
                "official": {name: official_absent[name] for name in DATASETS},
                "database": {name: database_absent[name] for name in DATASETS},
            },
            "matched": matched,
            "missing": missing,
            "extra": extra,
            "mismatched": mismatched,
            "duplicate_official": duplicate_official,
            "duplicate_conflict": duplicate_conflict,
            "duplicate_database": duplicate_database,
        },
        "samples": sample_rows,
        "absent_samples": absent_samples,
        "mismatch_examples": mismatch_examples,
        "missing_examples": missing_examples,
        "extra_examples": extra_examples,
    }


def print_report(report: dict[str, object]) -> None:
    counts = report["counts"]
    assert isinstance(counts, dict)
    official = counts["official"]
    database = counts["database"]
    absent = counts["absent_amount"]
    assert isinstance(official, dict) and isinstance(database, dict) and isinstance(absent, dict)
    official_absent = absent["official"]
    database_absent = absent["database"]
    assert isinstance(official_absent, dict) and isinstance(database_absent, dict)
    print(
        "official "
        + " ".join(
            f"{name}={official[name]} absent={official_absent[name]}" for name in DATASETS
        )
    )
    print(
        "database "
        + " ".join(
            f"{name}={database[name]} absent={database_absent[name]}" for name in DATASETS
        )
    )
    print(
        "matched={matched} missing={missing} extra={extra} mismatched={mismatched} "
        "duplicate_official={duplicate_official} duplicate_conflict={duplicate_conflict} "
        "duplicate_database={duplicate_database}".format(**counts)
    )
    examples = report["mismatch_examples"]
    assert isinstance(examples, list)
    for example in examples:
        assert isinstance(example, dict)
        fields = ",".join(example["fields"]) if isinstance(example["fields"], list) else ""
        official_side = example["official"]
        database_side = example["database"]
        assert isinstance(official_side, dict) and isinstance(database_side, dict)
        print(
            "mismatch {dataset} row={nutrient_row_id} fields={fields} "
            "official fdc={official_fdc} nutrient={official_nutrient} value={official_value} unit={official_unit} "
            "database fdc={database_fdc} nutrient={database_nutrient} value={database_value} unit={database_unit}".format(
                dataset=example["dataset"],
                nutrient_row_id=example["nutrient_row_id"],
                fields=fields,
                official_fdc=official_side["fdc_id"],
                official_nutrient=official_side["nutrient_id"],
                official_value=show_amount(None)
                if official_side["raw_value"] is None
                else official_side["raw_value"],
                official_unit=show_unit(
                    official_side["raw_unit"] if isinstance(official_side["raw_unit"], str) else None
                ),
                database_fdc=database_side["fdc_id"],
                database_nutrient=database_side["nutrient_id"],
                database_value=show_amount(None)
                if database_side["raw_value"] is None
                else database_side["raw_value"],
                database_unit=show_unit(
                    database_side["raw_unit"] if isinstance(database_side["raw_unit"], str) else None
                ),
            )
        )
    samples = report["samples"]
    assert isinstance(samples, list)
    for sample in samples:
        assert isinstance(sample, dict)
        print(
            "sample fdc={fdc_id} name={name} official={official} database={database} "
            "matched={matched} missing={missing} mismatched={mismatched} absent={absent}".format(
                absent="yes" if sample["absent"] else "no",
                **{key: value for key, value in sample.items() if key != "absent"},
            )
        )
    print("ok" if report["ok"] else "fail")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Reconcile database official nutrient observations with the local "
            "SR Legacy 2018-04 CSV zip and Foundation Foods 2026-10-29 JSON zip."
        )
    )
    parser.add_argument(
        "sql",
        type=Path,
        help=(
            "Local UTF-8 SELECT file. Columns in order: "
            + ", ".join(COLUMNS)
            + ". The statement WHERE must limit the two target releases."
        ),
    )
    parser.add_argument("--output", type=Path, help="Write the JSON report to this path.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    configure_stdio()
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if not args.sql.is_file():
        fail(f"SQL file not found: {args.sql}")
    try:
        sql = statement_text(args.sql.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        fail(f"SQL file unreadable: {exc}")
    report = reconcile(sql)
    print_report(report)
    if args.output is not None:
        try:
            args.output.write_text(
                json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            fail(f"report unwritable: {exc}")
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
