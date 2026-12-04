"""独立核对食药署原始文件与正式库中的每条观测。"""

import argparse
import csv
import hashlib
import io
import json
import os
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import ZipFile

import psycopg


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "data/raw/TFDA_8543_2026-12-04.zip"
KEYS = ("整合編號", "分析項", "含量單位")
SAMPLES = {"A0550601", "R4700901", "R4701201", "R5000101", "E5000101"}


def audit():
    with ARCHIVE.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    expected = {}
    with ZipFile(ARCHIVE) as archive, archive.open("20_2.csv") as stream:
        for row in csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig")):
            key = tuple(row[k] for k in KEYS)
            if key in expected:
                raise ValueError(f"原档出现重复身份 {key}")
            expected[key] = (row["每100克含量"], row["樣品名稱"])
    total = len(expected)
    counts = Counter()
    samples = Counter()
    problems = []
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.read_only = True
        meta = conn.execute(
            "SELECT sha256 FROM data_source_versions WHERE source_code=%s AND version=%s",
            ("tfda", "2026-12-04"),
        ).fetchone()
        if not meta or meta[0].lower() != digest:
            raise ValueError("正式库登记的 TFDA 版本指纹与原档不一致")
        with conn.cursor(name="tfda_reconciliation") as cur:
            cur.itersize = 10000
            cur.execute("""
                SELECT f.food_key, n.raw->>'分析項', n.raw_unit, n.raw_value,
                       n.amount, f.name_original, n.raw->>'樣品名稱',
                       n.raw->>'每100克含量'
                FROM current_nutrients n
                JOIN current_foods f USING (version_id,food_id)
                WHERE n.source_code='tfda'
            """)
            for food, analyte, unit, raw, value, food_name, literal_name, literal_amount in cur:
                key = (food, analyte, unit or "")
                reference = expected.pop(key, None)
                if reference is None:
                    counts["unexpected"] += 1
                    if len(problems) < 10:
                        problems.append([*key, "unexpected"])
                    continue
                official, expected_name = reference
                try:
                    scalar = Decimal(official.strip()) if official.strip() else None
                except InvalidOperation:
                    scalar = None
                if (
                    (raw or "").strip() != official.strip()
                    or literal_amount != official
                    or value != scalar
                    or literal_name != expected_name
                    or food_name != expected_name.strip()
                ):
                    counts["mismatched"] += 1
                    if len(problems) < 10:
                        problems.append([*key, "value/unit/identity differs", official, raw])
                else:
                    counts["matched"] += 1
                    if food in SAMPLES:
                        samples[food] += 1
    return {
        "source": "TFDA 8543", "snapshot": "2026-12-04", "sha256": digest,
        "official_rows": total, "matched_rows": counts["matched"],
        "mismatched_rows": counts["mismatched"], "unexpected_rows": counts["unexpected"],
        "missing_rows": len(expected), "sample_matches": dict(sorted(samples.items())),
        "passed": counts["matched"] == total and not counts["unexpected"] and samples.keys() == SAMPLES,
        "examples": problems,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = audit()
    message = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(message + "\n", encoding="utf-8")
    print(message)
    raise SystemExit(0 if result["passed"] else 1)
