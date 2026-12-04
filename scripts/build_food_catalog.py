"""Build the app's nutrition catalog from verified public source archives."""

import argparse
import json
import runpy
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from laylife.api import metric_codes, nutrients_for, summary
from laylife.parse import read_dataset
from laylife.searchnames import aliases_for
from laylife.sources import SOURCES, verify


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "ios" / "App" / "Resources" / "food-catalog.json"
ALIASES_MIGRATION = ROOT / "migrations" / "versions" / "0003_chinese_search_aliases.py"

# Each localized label is tied to a specific official record and name.
CORN = {
    ("tfda", "A0400301", "甜玉米"): ("甜玉米", ("玉米", "生玉米")),
    ("sr", "169999", "Corn, sweet, yellow, cooked, boiled, drained, without salt"): (
        "甜玉米，无盐水煮沥干", ("熟玉米", "水煮玉米"),
    ),
}


def catalog_for(source, manifest, raw_dir):
    path = raw_dir / manifest["filename"]
    verify(path, manifest["sha256"])
    foods, definitions, observations, _portions, food_aliases = read_dataset(
        source, path, ROOT / "data" / "index"
    )
    wanted = set(metric_codes(source, expanded=True))
    names = {row["nutrient_code"]: row["name"] for row in definitions if row["nutrient_code"] in wanted}
    values = defaultdict(list)
    for row in observations:
        code = row["nutrient_code"]
        if code in wanted:
            selected = {key: row[key] for key in ("nutrient_code", "amount", "basis", "unit")}
            selected["name"] = names.get(code)
            values[row["food_key"]].append(selected)
    aliases = defaultdict(set)
    for row in food_aliases:
        aliases[row["food_key"]].add(row["alias"])
    curated = defaultdict(set)
    alias_rows = runpy.run_path(str(ALIASES_MIGRATION))["_alias_rows"]()
    for code, food_key, original, alias, _kind in alias_rows:
        if code == source:
            curated[food_key, original].add(alias)

    for row in sorted(foods, key=lambda food: food["food_key"]):
        key, original = row["food_key"], row["name_original"]
        preferred = curated[key, original]
        localized = CORN.get((source, key, original))
        if localized is not None:
            name_zh, synonyms = localized
            row = {**row, "name_zh": name_zh}
            for alias in aliases_for(key, original, name_zh, row["name_en"], synonyms):
                if alias["kind"] in {"zh", "zh-Hant", "pinyin", "synonym"}:
                    preferred.add(alias["alias"])
        yield {
            "detail": {
                "food": summary({**row, "source_code": source}, manifest["title"]),
                "version": manifest["version"],
                "official_url": manifest["url"],
                "nutrients": nutrients_for(source, values[key], expanded=True),
            },
            "aliases": sorted(aliases[key] - preferred),
            "preferred_aliases": sorted(preferred),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=ROOT / "data" / "raw")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=args.output.parent, suffix=".part", delete=False,
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write("[\n")
            for code, manifest in SOURCES.items():
                for record in catalog_for(code, manifest, args.raw_dir):
                    if count:
                        stream.write(",\n")
                    json.dump(record, stream, ensure_ascii=False, separators=(",", ":"))
                    count += 1
            stream.write("\n]\n")
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(args.output)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Built {count:,} food records in {args.output.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
