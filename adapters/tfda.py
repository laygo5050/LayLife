"""Stream the TFDA open food-composition CSV inside its official ZIP.

The parser yields one typed row per source line. It keeps original strings,
parses ``每100克含量`` with ``Decimal`` only after a throwaway strip, and does
not convert servings or map nutrient names onto any other database.

Source zeros stay source-reported. Nothing in this module marks them measured.
A blank amount stays missing and is never stored as zero.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import re
import sys
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

SOURCE_NAME = "TFDA"
SOURCE_AGENCY = "衛生福利部食品藥物管理署"
DATASET_URL = "https://data.gov.tw/dataset/8543"
LICENSE_URL = "https://data.gov.tw/license"
DOWNLOAD_URL = "https://data.fda.gov.tw/data/opendata/export/20/csv"
METADATA_DATE = "2026-10-05"
DOWNLOADED_ON = "2026-12-04"

OFFICIAL_ARCHIVE_NAME = "TFDA_8543_2026-12-04.zip"
OFFICIAL_MEMBER = "20_2.csv"
OFFICIAL_SHA256 = "9aeb0cdbefad3f82be9b4089f044c8d0bc087a6b7453ba96832d126ff6ea3aa1"
OFFICIAL_ROWS = 230_152
OFFICIAL_FOOD_IDS = 2_213
OFFICIAL_NUTRIENT_UNIT_PAIRS = 104
OFFICIAL_MISSING_AMOUNTS = 65_196
OFFICIAL_REPORTED_ZEROS = 41_828
OFFICIAL_POSITIVE_AMOUNTS = 121_447
OFFICIAL_NONSCALAR_AMOUNTS = 1_681

FIELDNAMES: tuple[str, ...] = (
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

_SOURCE_KEY = "整合編號"
_FOOD_NAME = "樣品名稱"
_SYNONYM = "俗名"
_ENGLISH_NAME = "樣品英文名稱"
_PREPARATION = "內容物描述"
_REFUSE = "廢棄率"
_FOOD_CATEGORY = "食品分類"
_DATA_CATEGORY = "資料類別"
_NUTRIENT_CATEGORY = "分析項分類"
_NUTRIENT = "分析項"
_UNIT = "含量單位"
_PER_100G = "每100克含量"

_IDENTITY_FIELDS = (
    _FOOD_CATEGORY,
    _DATA_CATEGORY,
    _FOOD_NAME,
    _SYNONYM,
    _ENGLISH_NAME,
    _PREPARATION,
    _REFUSE,
)

_FULLWIDTH = str.maketrans(
    {
        "０": "0",
        "１": "1",
        "２": "2",
        "３": "3",
        "４": "4",
        "５": "5",
        "６": "6",
        "７": "7",
        "８": "8",
        "９": "9",
        "．": ".",
        "＜": "<",
        "＝": "=",
        "＋": "+",
        "－": "-",
    }
)
_FLAG_CHARS = frozenset("*＊#＃※†‡")
_SYNONYM_SEPARATORS = re.compile(r"[、，,；;／/|｜]+")
_PLAIN_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_PLAIN_PERCENT = re.compile(r"^[+]?(?:\d+(?:\.\d*)?|\.\d+)$")
_BELOW_LIMIT_NUMBER = re.compile(
    r"^(?:nd|n\.d\.?|lod|loq|未檢出|未检出|低於檢測限|低於定量限|低于检测限|低于定量限)?"
    r"(?:<=|≤|≦|<)(?:lod|loq|\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$",
    re.IGNORECASE,
)
_TRACE_TOKENS = frozenset(
    {
        "tr",
        "tr.",
        "trace",
        "traces",
        "痕",
        "痕跡",
        "痕量",
        "微量",
    }
)
_BELOW_LIMIT_TOKENS = frozenset(
    {
        "nd",
        "n.d",
        "n.d.",
        "nd.",
        "notdetected",
        "not-detected",
        "lod",
        "loq",
        "<lod",
        "<loq",
        "未檢出",
        "未检出",
        "檢不出",
        "未測出",
        "低於檢測限",
        "低於定量限",
        "低於檢出限",
        "低于检测限",
        "低于定量限",
        "低于检出限",
    }
)
_NOTE_SPLIT = re.compile(r"[()（）\[\]【】\s]+")


class ValueStatus(StrEnum):
    ZERO = "zero"
    MISSING = "missing"
    QUANTIFIED = "quantified"
    TRACE = "trace"
    BELOW_LIMIT = "below-limit"
    UNKNOWN = "unknown"


class TfdaError(Exception):
    """Base error for an unreadable or rejected TFDA archive."""


class TfdaArchiveError(TfdaError):
    """The ZIP is missing, damaged, or is not the single-CSV package."""


class TfdaSchemaError(TfdaError):
    """A header or row does not match the named TFDA field fixture."""


@dataclass(frozen=True)
class AmountParse:
    """Classification of one ``每100克含量`` cell.

    ``parsed_amount`` is set only for a real numeric amount: a positive
    quantity or a source-reported zero. Trace, below-limit, missing, unknown,
    and negative tokens keep ``None`` so they cannot enter intake math.
    ``zero_is_reported`` is true only for status ``zero``. That flag means the
    source printed zero; it is not a measurement claim.
    """

    original: str
    parsed_amount: Decimal | None
    value_status: ValueStatus
    flags: tuple[str, ...]
    zero_is_reported: bool


@dataclass(frozen=True)
class TfdaRecord:
    """One nutrient row from ``20_2.csv``.

    Descriptive strings are the CSV text, including any surrounding spaces.
    ``raw`` contains every source column, including preparation and the
    per-unit columns this parser does not convert.
    """

    source_key: str
    food_name: str
    nutrient_name: str
    unit: str
    original_amount: str
    parsed_amount: Decimal | None
    value_status: ValueStatus
    raw: Mapping[str, str]
    preparation: str
    synonyms: tuple[str, ...]
    edible_fraction: Decimal | None
    flags: tuple[str, ...]
    zero_is_reported: bool

    @property
    def clean_scalar_amount(self) -> Decimal | None:
        """Amount usable as a plain scalar.

        The stripped cell itself must be a finite ``Decimal``. Footnotes,
        fullwidth digits, blanks, traces, limits, and other tokens are
        excluded even when ``parsed_amount`` recovered a number. A clean
        source zero is returned as that ``Decimal`` and remains reported,
        not measured.
        """

        if self.flags or self.value_status not in (ValueStatus.ZERO, ValueStatus.QUANTIFIED):
            return None
        return _strict_decimal(self.original_amount)


@dataclass(frozen=True)
class ArchiveSummary:
    """Counts from one streaming pass over an archive."""

    sha256: str
    member: str
    rows: int
    distinct_identities: int
    duplicates: int
    missing: int
    missing_amounts: int
    reported_zeros: int
    positive_amounts: int
    nonscalar_amounts: int
    nutrient_unit_pairs: int
    conflicting_identities: int
    status_counts: Mapping[str, int]


def default_archive_path() -> Path:
    return Path(__file__).resolve().parents[1] / "data" / "raw" / OFFICIAL_ARCHIVE_NAME


def file_sha256(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_rows(path: Path | str) -> Iterator[TfdaRecord]:
    """Yield nutrient rows from a TFDA ZIP without loading the CSV.

    Closing the generator closes the archive. The only file member must be
    ``20_2.csv``. The reader accepts a UTF-8 BOM and also UTF-8 without one.
    """

    archive = Path(path)
    if not archive.is_file():
        raise TfdaArchiveError(f"TFDA archive not found: {archive}")
    try:
        zip_file = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise TfdaArchiveError(f"not a ZIP archive: {archive}") from exc
    try:
        member = _csv_member(zip_file)
        binary = zip_file.open(member, "r")
        text = io.TextIOWrapper(binary, encoding="utf-8-sig", newline="")
        try:
            reader = csv.DictReader(text)
            _require_fieldnames(reader.fieldnames)
            for line_number, row in enumerate(reader, start=2):
                yield _record_from_row(row, line_number)
        except UnicodeDecodeError as exc:
            raise TfdaArchiveError("CSV is not UTF-8") from exc
        except csv.Error as exc:
            raise TfdaSchemaError(f"CSV parse error: {exc}") from exc
        finally:
            text.close()
    finally:
        zip_file.close()


def summarize_archive(path: Path | str) -> ArchiveSummary:
    """Hash the ZIP and count identities, duplicate nutrient rows, and gaps.

    ``distinct_identities`` is the number of non-blank ``整合編號`` values.
    ``duplicates`` is the number of extra rows that repeat a
    ``(整合編號, 分析項, 含量單位)`` already seen. Blank keys are not counted
    as duplicates. ``missing`` is the number of rows whose ``整合編號`` is
    blank or whitespace. Amount blanks are ``missing_amounts`` and stay out
    of the reported-zero count.
    """

    archive = Path(path)
    if not archive.is_file():
        raise TfdaArchiveError(f"TFDA archive not found: {archive}")
    digest = file_sha256(archive)
    try:
        with zipfile.ZipFile(archive) as zip_file:
            member = _csv_member(zip_file)
    except zipfile.BadZipFile as exc:
        raise TfdaArchiveError(f"not a ZIP archive: {archive}") from exc

    identities: dict[str, tuple[str, ...]] = {}
    conflicts: set[str] = set()
    seen_pairs: set[tuple[str, str, str]] = set()
    nutrient_units: set[tuple[str, str]] = set()
    status_counts = {status.value: 0 for status in ValueStatus}
    rows = 0
    duplicates = 0
    missing = 0
    missing_amounts = 0
    reported_zeros = 0
    positive_amounts = 0
    nonscalar_amounts = 0

    for record in parse_rows(archive):
        rows += 1
        status_counts[record.value_status.value] += 1
        nutrient_units.add((record.nutrient_name, record.unit))
        bucket = _inventory_bucket(record.original_amount)
        if bucket == "missing":
            missing_amounts += 1
        elif bucket == "zero":
            reported_zeros += 1
        elif bucket == "positive":
            positive_amounts += 1
        else:
            nonscalar_amounts += 1

        if record.source_key.strip() == "":
            missing += 1
            continue
        profile = tuple(record.raw[name] for name in _IDENTITY_FIELDS)
        previous = identities.get(record.source_key)
        if previous is None:
            identities[record.source_key] = profile
        elif previous != profile:
            conflicts.add(record.source_key)
        pair = (record.source_key, record.nutrient_name, record.unit)
        if pair in seen_pairs:
            duplicates += 1
        else:
            seen_pairs.add(pair)

    return ArchiveSummary(
        sha256=digest,
        member=member,
        rows=rows,
        distinct_identities=len(identities),
        duplicates=duplicates,
        missing=missing,
        missing_amounts=missing_amounts,
        reported_zeros=reported_zeros,
        positive_amounts=positive_amounts,
        nonscalar_amounts=nonscalar_amounts,
        nutrient_unit_pairs=len(nutrient_units),
        conflicting_identities=len(conflicts),
        status_counts=MappingProxyType(status_counts),
    )


def contract_failures(summary: ArchiveSummary) -> list[str]:
    """Compare one summary with the measured 2026-12-04 archive contract."""

    expected: tuple[tuple[str, object, object], ...] = (
        ("sha256", OFFICIAL_SHA256, summary.sha256),
        ("member", OFFICIAL_MEMBER, Path(summary.member).name),
        ("rows", OFFICIAL_ROWS, summary.rows),
        ("distinct_identities", OFFICIAL_FOOD_IDS, summary.distinct_identities),
        ("nutrient_unit_pairs", OFFICIAL_NUTRIENT_UNIT_PAIRS, summary.nutrient_unit_pairs),
        ("missing_amounts", OFFICIAL_MISSING_AMOUNTS, summary.missing_amounts),
        ("reported_zeros", OFFICIAL_REPORTED_ZEROS, summary.reported_zeros),
        ("positive_amounts", OFFICIAL_POSITIVE_AMOUNTS, summary.positive_amounts),
        ("nonscalar_amounts", OFFICIAL_NONSCALAR_AMOUNTS, summary.nonscalar_amounts),
    )
    failures = [
        f"{name}: expected {expected_value} but found {actual}"
        for name, expected_value, actual in expected
        if actual != expected_value
    ]
    total = (
        summary.missing_amounts
        + summary.reported_zeros
        + summary.positive_amounts
        + summary.nonscalar_amounts
    )
    if total != summary.rows:
        failures.append(f"amount buckets sum to {total}, not row count {summary.rows}")
    return failures


def validate_archive(path: Path | str) -> list[str]:
    """Return contract failures for the official 2026-12-04 archive.

    An empty list means the ZIP hash, member name, header, row count, food-id
    count, nutrient/unit pairs, and amount buckets all match the measured file.
    """

    return contract_failures(summarize_archive(path))


def _strict_decimal(original: str) -> Decimal | None:
    """Return a finite Decimal only when the whole stripped cell is one.

    This is the inventory rule behind the measured blank, zero, positive,
    and nonscalar counts. It does not translate digits or drop footnotes.
    """

    text = original.strip()
    if text == "":
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    if not number.is_finite() or number < 0:
        return None
    return number


def _inventory_bucket(original: str) -> str:
    if original.strip() == "":
        return "missing"
    number = _strict_decimal(original)
    if number is None:
        return "nonscalar"
    if number == 0:
        return "zero"
    return "positive"


def classify_amount(original: str) -> AmountParse:
    """Classify one per-100 g cell. The stored original is not stripped."""

    if original.strip() == "":
        return AmountParse(original, None, ValueStatus.MISSING, (), False)

    stripped = original.strip()
    core, flags = _peel_flags(stripped)
    if core == "":
        return AmountParse(original, None, ValueStatus.UNKNOWN, flags or (stripped,), False)

    normalized = core.translate(_FULLWIDTH)
    compact = re.sub(r"\s+", "", normalized)
    if _is_trace(compact):
        return AmountParse(original, None, ValueStatus.TRACE, flags + (core,), False)
    if _is_below_limit(compact):
        return AmountParse(original, None, ValueStatus.BELOW_LIMIT, flags + (core,), False)
    if _PLAIN_NUMBER.fullmatch(compact):
        try:
            amount = Decimal(compact)
        except InvalidOperation:
            return AmountParse(original, None, ValueStatus.UNKNOWN, flags + (core,), False)
        if not amount.is_finite():
            return AmountParse(original, None, ValueStatus.UNKNOWN, flags + (core,), False)
        if amount == 0:
            return AmountParse(original, amount, ValueStatus.ZERO, flags, True)
        if amount < 0:
            return AmountParse(original, None, ValueStatus.UNKNOWN, flags + (core,), False)
        return AmountParse(original, amount, ValueStatus.QUANTIFIED, flags, False)
    return AmountParse(original, None, ValueStatus.UNKNOWN, flags + (core,), False)


def edible_fraction_from_refuse(original: str) -> Decimal | None:
    """Return the edible fraction only for a documented refuse percent.

    Blank, non-numeric, negative, and out-of-range refuse cells return
    ``None``. A documented ``0`` is 100% edible. This does not rewrite the
    nutrient amount.
    """

    text = original.strip()
    if text.endswith("%") or text.endswith("％"):
        text = text[:-1].strip()
    text = text.translate(_FULLWIDTH)
    if not _PLAIN_PERCENT.fullmatch(text):
        return None
    try:
        refuse = Decimal(text)
    except InvalidOperation:
        return None
    if not refuse.is_finite() or refuse < 0 or refuse > 100:
        return None
    return (Decimal("100") - refuse) / Decimal("100")


def synonyms_from_source(original: str) -> tuple[str, ...]:
    """Split ``俗名`` on list punctuation and keep each piece unchanged.

    The pieces stay in the source script. This function does not translate
    Traditional Chinese or strip spaces inside a name.
    """

    if original == "":
        return ()
    return tuple(part for part in _SYNONYM_SEPARATORS.split(original) if part != "")


def format_summary(summary: ArchiveSummary) -> str:
    lines = [
        f"sha256={summary.sha256}",
        f"member={summary.member}",
        f"rows={summary.rows}",
        f"distinct_identities={summary.distinct_identities}",
        f"duplicates={summary.duplicates}",
        f"missing={summary.missing}",
        f"missing_amounts={summary.missing_amounts}",
        f"reported_zeros={summary.reported_zeros}",
        f"positive_amounts={summary.positive_amounts}",
        f"nonscalar_amounts={summary.nonscalar_amounts}",
        f"nutrient_unit_pairs={summary.nutrient_unit_pairs}",
        f"conflicting_identities={summary.conflicting_identities}",
    ]
    for status in ValueStatus:
        key = status.value.replace("-", "_")
        lines.append(f"status_{key}={summary.status_counts[status.value]}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Print archive identity counts. ``--validate`` checks the official file."""

    parser = argparse.ArgumentParser(
        prog="python adapters/tfda.py",
        description=(
            "Parse a TFDA 8543 ZIP and report distinct food identities, "
            "duplicate nutrient rows, and blank identity keys. "
            "--validate compares the official 2026-12-04 archive with its "
            "measured hash, inventory, and amount buckets."
        ),
    )
    parser.add_argument(
        "archive",
        nargs="?",
        default=str(default_archive_path()),
        help="path to the TFDA ZIP (default: data/raw/TFDA_8543_2026-12-04.zip)",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="exit 1 when the archive differs from the official 2026-12-04 contract",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        summary = summarize_archive(args.archive)
    except TfdaError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(format_summary(summary))
    if not args.validate:
        return 0
    failures = contract_failures(summary)
    if failures:
        print("validate=fail", file=sys.stderr)
        for failure in failures:
            print(failure, file=sys.stderr)
        return 1
    print("validate=ok")
    return 0


def _csv_member(zip_file: zipfile.ZipFile) -> str:
    members = [name for name in zip_file.namelist() if name and not name.endswith("/")]
    if len(members) != 1:
        found = ", ".join(members) or "(empty)"
        raise TfdaArchiveError(f"expected one CSV member {OFFICIAL_MEMBER}, found {found}")
    member = members[0]
    if Path(member).name != OFFICIAL_MEMBER:
        raise TfdaArchiveError(f"expected CSV member {OFFICIAL_MEMBER}, found {member}")
    return member


def _require_fieldnames(fieldnames: Sequence[str] | None) -> None:
    if tuple(fieldnames or ()) != FIELDNAMES:
        found = ", ".join(fieldnames or ()) or "(none)"
        raise TfdaSchemaError(f"unexpected TFDA header: {found}")


def _record_from_row(row: dict[str, str | None], line_number: int) -> TfdaRecord:
    extra = row.get(None)  # type: ignore[arg-type]
    if extra:
        raise TfdaSchemaError(f"line {line_number} has extra columns")
    cells: dict[str, str] = {}
    for name in FIELDNAMES:
        value = row.get(name)
        if not isinstance(value, str):
            raise TfdaSchemaError(f"line {line_number} is missing {name}")
        cells[name] = value
    amount = classify_amount(cells[_PER_100G])
    return TfdaRecord(
        source_key=cells[_SOURCE_KEY],
        food_name=cells[_FOOD_NAME],
        nutrient_name=cells[_NUTRIENT],
        unit=cells[_UNIT],
        original_amount=amount.original,
        parsed_amount=amount.parsed_amount,
        value_status=amount.value_status,
        raw=MappingProxyType(cells),
        preparation=cells[_PREPARATION],
        synonyms=synonyms_from_source(cells[_SYNONYM]),
        edible_fraction=edible_fraction_from_refuse(cells[_REFUSE]),
        flags=amount.flags,
        zero_is_reported=amount.zero_is_reported,
    )


def _peel_flags(text: str) -> tuple[str, tuple[str, ...]]:
    lead: list[str] = []
    trail: list[str] = []
    while text and text[0] in _FLAG_CHARS:
        lead.append(text[0])
        text = text[1:]
    while text and text[-1] in _FLAG_CHARS:
        trail.append(text[-1])
        text = text[:-1]
    return text.strip(), tuple(lead + trail)


def _is_trace(compact: str) -> bool:
    folded = compact.casefold()
    if folded in _TRACE_TOKENS:
        return True
    pieces = [piece for piece in _NOTE_SPLIT.split(folded) if piece]
    return bool(pieces) and all(piece in _TRACE_TOKENS for piece in pieces)


def _is_below_limit(compact: str) -> bool:
    folded = compact.casefold()
    if folded in _BELOW_LIMIT_TOKENS or _BELOW_LIMIT_NUMBER.fullmatch(folded):
        return True
    if folded.startswith("低於") or folded.startswith("低于"):
        rest = folded[2:]
        if rest in _BELOW_LIMIT_TOKENS or _BELOW_LIMIT_NUMBER.fullmatch("<" + rest):
            return True
        if re.fullmatch(r"\d+(?:\.\d*)?|\.\d+", rest):
            return True
    pieces = [piece for piece in _NOTE_SPLIT.split(folded) if piece]
    if not pieces or not any(piece in _BELOW_LIMIT_TOKENS for piece in pieces):
        return False
    return all(
        piece in _BELOW_LIMIT_TOKENS
        or _BELOW_LIMIT_NUMBER.fullmatch(piece) is not None
        or _PLAIN_NUMBER.fullmatch(piece) is not None
        for piece in pieces
    )


if __name__ == "__main__":
    sys.exit(main())
