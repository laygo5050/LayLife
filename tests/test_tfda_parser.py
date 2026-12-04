"""Parser tests for the TFDA 8543 CSV. Fixtures are synthetic rows."""

from __future__ import annotations

import csv
import io
import sys
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.tfda import (  # noqa: E402
    FIELDNAMES,
    OFFICIAL_FOOD_IDS,
    OFFICIAL_MISSING_AMOUNTS,
    OFFICIAL_NONSCALAR_AMOUNTS,
    OFFICIAL_NUTRIENT_UNIT_PAIRS,
    OFFICIAL_POSITIVE_AMOUNTS,
    OFFICIAL_REPORTED_ZEROS,
    OFFICIAL_ROWS,
    OFFICIAL_SHA256,
    TfdaArchiveError,
    TfdaRecord,
    TfdaSchemaError,
    ValueStatus,
    classify_amount,
    edible_fraction_from_refuse,
    main,
    parse_rows,
    summarize_archive,
    synonyms_from_source,
    validate_archive,
)

OFFICIAL = ROOT / "data" / "raw" / "TFDA_8543_2026-12-04.zip"
NAMED_FIELDS = (
    "食品分類",
    "資料類別",
    "整合編號",
    "樣品名稱",
    "俗名",
    "樣品英文名稱",
    "內容物描述",
    "廢棄率",
    "分析項分類",
    "分析項",
    "含量單位",
    "每100克含量",
    "樣本數",
    "標準差",
    "每單位含量",
    "每單位重",
    "每單位重含量",
)


def _row(**overrides: str) -> dict[str, str]:
    base = {name: "" for name in NAMED_FIELDS}
    base.update(
        {
            "食品分類": "穀物類",
            "資料類別": "整合資料",
            "整合編號": "A0550601",
            "樣品名稱": "白飯",
            "俗名": "米飯、白米飯",
            "樣品英文名稱": "Rice, cooked",
            "內容物描述": "白米，水煮",
            "廢棄率": "0",
            "分析項分類": "一般成分",
            "分析項": "熱量",
            "含量單位": "kcal",
            "每100克含量": "10",
            "樣本數": "2",
            "標準差": "0.1",
            "每單位含量": "5",
            "每單位重": "30",
            "每單位重含量": "1.5",
        }
    )
    base.update(overrides)
    return base


def _write_zip(
    path: Path,
    rows: list[dict[str, str]],
    *,
    fieldnames: tuple[str, ...] = NAMED_FIELDS,
    member: str = "20_2.csv",
    encoding: str = "utf-8-sig",
    newline: str = "\n",
    extra_members: dict[str, bytes] | None = None,
) -> None:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator=newline)
    writer.writeheader()
    writer.writerows(rows)
    payload = buffer.getvalue().encode(encoding)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member, payload)
        for name, content in (extra_members or {}).items():
            archive.writestr(name, content)


def _one(path: Path) -> TfdaRecord:
    records = list(parse_rows(path))
    assert len(records) == 1
    return records[0]


def test_named_field_fixture_matches_the_source_header() -> None:
    assert FIELDNAMES == NAMED_FIELDS
    assert OFFICIAL_ROWS == OFFICIAL_FOOD_IDS * OFFICIAL_NUTRIENT_UNIT_PAIRS
    assert (
        OFFICIAL_MISSING_AMOUNTS
        + OFFICIAL_REPORTED_ZEROS
        + OFFICIAL_POSITIVE_AMOUNTS
        + OFFICIAL_NONSCALAR_AMOUNTS
        == OFFICIAL_ROWS
    )


@pytest.mark.parametrize(
    ("original", "status", "parsed", "flags"),
    [
        ("", ValueStatus.MISSING, None, ()),
        ("  ", ValueStatus.MISSING, None, ()),
        ("0", ValueStatus.ZERO, "0", ()),
        ("0.00", ValueStatus.ZERO, "0.00", ()),
        (" 0 ", ValueStatus.ZERO, "0", ()),
        ("12.50", ValueStatus.QUANTIFIED, "12.50", ()),
        (" 12.50 ", ValueStatus.QUANTIFIED, "12.50", ()),
        ("１２．５", ValueStatus.QUANTIFIED, "12.5", ()),
        ("1.5e-1", ValueStatus.QUANTIFIED, "1.5e-1", ()),
        ("Tr", ValueStatus.TRACE, None, ("Tr",)),
        ("tr.", ValueStatus.TRACE, None, ("tr.",)),
        ("痕跡", ValueStatus.TRACE, None, ("痕跡",)),
        ("Tr（痕跡）", ValueStatus.TRACE, None, ("Tr（痕跡）",)),
        ("<0.1", ValueStatus.BELOW_LIMIT, None, ("<0.1",)),
        ("＜0.2", ValueStatus.BELOW_LIMIT, None, ("＜0.2",)),
        ("<=0.01", ValueStatus.BELOW_LIMIT, None, ("<=0.01",)),
        ("N.D.", ValueStatus.BELOW_LIMIT, None, ("N.D.",)),
        ("未檢出", ValueStatus.BELOW_LIMIT, None, ("未檢出",)),
        ("低於0.1", ValueStatus.BELOW_LIMIT, None, ("低於0.1",)),
        ("0(未檢出)", ValueStatus.BELOW_LIMIT, None, ("0(未檢出)",)),
        ("ND<0.1", ValueStatus.BELOW_LIMIT, None, ("ND<0.1",)),
        ("—", ValueStatus.UNKNOWN, None, ("—",)),
        ("-", ValueStatus.UNKNOWN, None, ("-",)),
        ("*", ValueStatus.UNKNOWN, None, ("*",)),
        ("n/a", ValueStatus.UNKNOWN, None, ("n/a",)),
        ("1~2", ValueStatus.UNKNOWN, None, ("1~2",)),
        ("約3", ValueStatus.UNKNOWN, None, ("約3",)),
        ("-0.4", ValueStatus.UNKNOWN, None, ("-0.4",)),
        ("1.2*", ValueStatus.QUANTIFIED, "1.2", ("*",)),
        ("0*", ValueStatus.ZERO, "0", ("*",)),
    ],
)
def test_amount_tokens_keep_the_original_text(
    original: str,
    status: ValueStatus,
    parsed: str | None,
    flags: tuple[str, ...],
) -> None:
    got = classify_amount(original)
    assert got.original == original
    assert got.value_status == status
    assert got.flags == flags
    assert got.zero_is_reported is (status is ValueStatus.ZERO)
    if parsed is None:
        assert got.parsed_amount is None
    else:
        assert got.parsed_amount == Decimal(parsed)
        assert type(got.parsed_amount) is Decimal


def test_blank_amount_is_missing_even_when_other_columns_are_zero(tmp_path: Path) -> None:
    path = tmp_path / "blank.zip"
    _write_zip(
        path,
        [
            _row(
                每100克含量="",
                每單位含量="0",
                每單位重="0",
                每單位重含量="0",
                樣本數="",
                標準差="",
            )
        ],
    )
    record = _one(path)
    assert record.value_status is ValueStatus.MISSING
    assert record.parsed_amount is None
    assert record.original_amount == ""
    assert record.clean_scalar_amount is None
    assert record.zero_is_reported is False
    assert record.raw["每單位含量"] == "0"
    assert record.raw["每單位重含量"] == "0"


def test_source_zero_is_reported_and_not_marked_measured(tmp_path: Path) -> None:
    path = tmp_path / "zero.zip"
    _write_zip(path, [_row(每100克含量="0.00")])
    record = _one(path)
    assert record.value_status == "zero"
    assert record.parsed_amount == Decimal("0.00")
    assert record.zero_is_reported is True
    assert record.clean_scalar_amount == Decimal("0")
    assert "measured" not in TfdaRecord.__dataclass_fields__
    assert not hasattr(record, "measured")


def test_original_strings_are_not_stripped(tmp_path: Path) -> None:
    path = tmp_path / "spaces.zip"
    _write_zip(
        path,
        [
            _row(
                樣品名稱=" 白飯 ",
                分析項=" 粗蛋白 ",
                含量單位=" g ",
                每100克含量=" 12.50 ",
                內容物描述=" 去殼，水煮 ",
            )
        ],
    )
    record = _one(path)
    assert record.food_name == " 白飯 "
    assert record.nutrient_name == " 粗蛋白 "
    assert record.unit == " g "
    assert record.original_amount == " 12.50 "
    assert record.preparation == " 去殼，水煮 "
    assert record.parsed_amount == Decimal("12.50")
    assert record.value_status is ValueStatus.QUANTIFIED
    assert record.raw["內容物描述"] == " 去殼，水煮 "


def test_preparation_synonyms_and_edible_fraction_stay_on_the_record(tmp_path: Path) -> None:
    path = tmp_path / "identity.zip"
    _write_zip(
        path,
        [
            _row(
                俗名=" 油菜 、裡肌/乾麵",
                內容物描述="帶皮，生",
                廢棄率="25",
                每100克含量="8.5",
            )
        ],
    )
    record = _one(path)
    assert record.source_key == "A0550601"
    assert record.preparation == "帶皮，生"
    assert record.raw["內容物描述"] == "帶皮，生"
    assert record.synonyms == (" 油菜 ", "裡肌", "乾麵")
    assert "里肌" not in record.synonyms
    assert record.edible_fraction == Decimal("0.75")
    assert record.parsed_amount == Decimal("8.5")
    assert set(record.raw) == set(NAMED_FIELDS)


def test_synonyms_keep_traditional_chinese_pieces() -> None:
    assert synonyms_from_source("") == ()
    assert synonyms_from_source("、") == ()
    assert synonyms_from_source("豆花、豆腐腦") == ("豆花", "豆腐腦")
    assert synonyms_from_source("馬鈴薯，洋芋") == ("馬鈴薯", "洋芋")


@pytest.mark.parametrize(
    ("refuse", "expected"),
    [
        ("", None),
        (" ", None),
        ("0", Decimal("1")),
        ("0.0", Decimal("1")),
        ("25", Decimal("0.75")),
        (" 40 ", Decimal("0.6")),
        ("10%", Decimal("0.9")),
        ("２０", Decimal("0.8")),
        ("100", Decimal("0")),
        ("約10", None),
        ("-1", None),
        ("101", None),
        ("1e1", None),
        ("無", None),
    ],
)
def test_edible_fraction_requires_a_documented_percent(
    refuse: str,
    expected: Decimal | None,
) -> None:
    got = edible_fraction_from_refuse(refuse)
    assert got == expected


def test_per_unit_columns_are_kept_and_not_converted(tmp_path: Path) -> None:
    path = tmp_path / "serving.zip"
    _write_zip(
        path,
        [_row(每100克含量="10", 每單位含量="5", 每單位重="30", 每單位重含量="1.5", 廢棄率="50")],
    )
    record = _one(path)
    assert record.parsed_amount == Decimal("10")
    assert record.raw["每單位含量"] == "5"
    assert record.raw["每單位重"] == "30"
    assert record.raw["每單位重含量"] == "1.5"
    assert record.edible_fraction == Decimal("0.5")
    assert record.clean_scalar_amount == Decimal("10")


def test_footnoted_number_is_not_a_clean_scalar(tmp_path: Path) -> None:
    path = tmp_path / "flag.zip"
    _write_zip(path, [_row(每100克含量="1.2*")])
    record = _one(path)
    assert record.value_status is ValueStatus.QUANTIFIED
    assert record.parsed_amount == Decimal("1.2")
    assert record.flags == ("*",)
    assert record.original_amount == "1.2*"
    assert record.clean_scalar_amount is None
    assert record.zero_is_reported is False


def test_trace_below_limit_and_unknown_have_no_scalar(tmp_path: Path) -> None:
    path = tmp_path / "tokens.zip"
    _write_zip(
        path,
        [
            _row(分析項="鐵", 含量單位="mg", 每100克含量="Tr"),
            _row(分析項="鋅", 含量單位="mg", 每100克含量="<0.1"),
            _row(分析項="銅", 含量單位="mg", 每100克含量="—"),
        ],
    )
    trace, limit, unknown = list(parse_rows(path))
    assert trace.value_status is ValueStatus.TRACE
    assert limit.value_status is ValueStatus.BELOW_LIMIT
    assert unknown.value_status is ValueStatus.UNKNOWN
    assert trace.parsed_amount is limit.parsed_amount is unknown.parsed_amount is None
    assert trace.clean_scalar_amount is limit.clean_scalar_amount is unknown.clean_scalar_amount is None


def test_schema_rejects_a_reordered_or_short_header(tmp_path: Path) -> None:
    path = tmp_path / "header.zip"
    swapped = (NAMED_FIELDS[1], NAMED_FIELDS[0], *NAMED_FIELDS[2:])
    _write_zip(path, [_row()], fieldnames=swapped)
    with pytest.raises(TfdaSchemaError):
        list(parse_rows(path))


def test_schema_rejects_a_short_row_and_an_extra_column(tmp_path: Path) -> None:
    short = tmp_path / "short.zip"
    header = ",".join(NAMED_FIELDS)
    short_line = "穀物類,整合資料,A0550601"
    with zipfile.ZipFile(short, "w") as archive:
        archive.writestr("20_2.csv", f"{header}\n{short_line}\n".encode("utf-8-sig"))
    with pytest.raises(TfdaSchemaError):
        list(parse_rows(short))

    extra = tmp_path / "extra.zip"
    row = _row()
    row["備註"] = "x"
    _write_zip(extra, [row], fieldnames=(*NAMED_FIELDS, "備註"))
    with pytest.raises(TfdaSchemaError):
        list(parse_rows(extra))


def test_archive_must_be_one_utf8_csv_named_20_2(tmp_path: Path) -> None:
    missing = tmp_path / "missing.zip"
    with pytest.raises(TfdaArchiveError):
        list(parse_rows(missing))

    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(TfdaArchiveError):
        list(parse_rows(bad))

    doubled = tmp_path / "two.zip"
    _write_zip(doubled, [_row()], extra_members={"readme.txt": b"notes"})
    with pytest.raises(TfdaArchiveError):
        list(parse_rows(doubled))

    renamed = tmp_path / "renamed.zip"
    _write_zip(renamed, [_row()], member="other.csv")
    with pytest.raises(TfdaArchiveError):
        list(parse_rows(renamed))

    plain = tmp_path / "plain.zip"
    _write_zip(plain, [_row()], encoding="utf-8")
    assert _one(plain).source_key == "A0550601"

    broken = tmp_path / "broken.zip"
    header = ",".join(NAMED_FIELDS).encode("utf-8")
    with zipfile.ZipFile(broken, "w") as archive:
        archive.writestr("20_2.csv", header + b"\n\xff\n")
    with pytest.raises(TfdaArchiveError):
        list(parse_rows(broken))


def test_inventory_buckets_use_the_whole_cell_decimal(tmp_path: Path) -> None:
    path = tmp_path / "buckets.zip"
    _write_zip(
        path,
        [
            _row(分析項="空白", 含量單位="g", 每100克含量=""),
            _row(分析項="零", 含量單位="g", 每100克含量="0"),
            _row(分析項="正数", 含量單位="g", 每100克含量="2"),
            _row(分析項="痕量", 含量單位="g", 每100克含量="Tr"),
            _row(分析項="脚注", 含量單位="g", 每100克含量="1.2*"),
            _row(分析項="全角", 含量單位="g", 每100克含量="１２"),
        ],
    )
    summary = summarize_archive(path)
    records = list(parse_rows(path))
    assert summary.missing_amounts == 1
    assert summary.reported_zeros == 1
    assert summary.positive_amounts == 2
    assert summary.nonscalar_amounts == 2
    assert records[3].value_status is ValueStatus.TRACE
    assert records[3].parsed_amount is None
    assert records[4].parsed_amount == Decimal("1.2")
    assert records[4].clean_scalar_amount is None
    assert records[5].parsed_amount == Decimal("12")
    assert records[5].clean_scalar_amount == Decimal("12")


def test_summary_counts_identities_duplicates_and_missing_keys(tmp_path: Path) -> None:
    path = tmp_path / "counts.zip"
    _write_zip(
        path,
        [
            _row(整合編號="A1", 分析項="熱量", 含量單位="kcal", 每100克含量=""),
            _row(整合編號="A1", 分析項="熱量", 含量單位="kcal", 每100克含量="0"),
            _row(整合編號="A1", 分析項="蛋白質", 含量單位="g", 每100克含量="3"),
            _row(整合編號="A2", 樣品名稱="豆腐", 分析項="熱量", 含量單位="kcal", 每100克含量="1"),
            _row(整合編號="A2", 樣品名稱="嫩豆腐", 分析項="蛋白質", 含量單位="g", 每100克含量="2"),
            _row(整合編號="  ", 分析項="熱量", 含量單位="kcal", 每100克含量="4"),
        ],
    )
    summary = summarize_archive(path)
    assert summary.rows == 6
    assert summary.distinct_identities == 2
    assert summary.duplicates == 1
    assert summary.missing == 1
    assert summary.missing_amounts == 1
    assert summary.reported_zeros == 1
    assert summary.positive_amounts == 4
    assert summary.conflicting_identities == 1
    assert summary.nutrient_unit_pairs == 2
    assert summary.status_counts["missing"] == 1
    assert summary.status_counts["zero"] == 1
    assert summary.status_counts["quantified"] == 4


def test_cli_prints_counts_and_validate_rejects_a_fixture(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "cli.zip"
    _write_zip(path, [_row(每100克含量=""), _row(整合編號="B1", 每100克含量="0")])
    assert main([str(path)]) == 0
    printed = capsys.readouterr().out
    assert "distinct_identities=2" in printed
    assert "duplicates=0" in printed
    assert "missing=0" in printed
    assert "missing_amounts=1" in printed
    assert "reported_zeros=1" in printed

    assert main([str(path), "--validate"]) == 1
    error = capsys.readouterr().err
    assert "validate=fail" in error
    assert "rows: expected 230152" in error
    assert OFFICIAL_SHA256 not in printed

    assert main([str(tmp_path / "absent.zip")]) == 2
    assert "error:" in capsys.readouterr().err


@pytest.mark.skipif(not OFFICIAL.is_file(), reason="official TFDA archive is not in data/raw")
def test_official_archive_contract_and_review_ids() -> None:
    failures = validate_archive(OFFICIAL)
    assert failures == []
    wanted = {"A0550601", "R4700901", "R4701201", "R5000101", "E5000101"}
    found: set[str] = set()
    for record in parse_rows(OFFICIAL):
        if record.source_key in wanted:
            found.add(record.source_key)
            assert record.food_name != ""
        if found == wanted:
            break
    assert found == wanted
