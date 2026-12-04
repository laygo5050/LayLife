"""Exact Decimal conversions and qualified quantities for food composition data.

Canonical unit symbols are ``g``, ``mg``, ``ug``, ``kcal``, ``kJ``, and ``IU``.
``G``, ``MG``, and ``UG`` are aliases. The micro sign (U+00B5) and Greek mu
(U+03BC, and capital mu U+039C) in a microgram symbol both canonicalize to
``ug``. ``I.U.`` canonicalizes to ``IU``.

Mass factors are exact powers of ten: 1 g = 1000 mg = 1000000 µg.
Energy uses the thermochemical kilocalorie, 1 kcal = 4.184 kJ.
Vitamin D activity uses 1 µg = 40 IU for ``vitamin_D``, ``vitamin_D2``, or
``vitamin_D3`` only. Those three definitions stay distinct. Vitamin A IU,
vitamin E IU, folate DFE versus folic acid, and RE versus RAE are refused
so similar names are not merged.

``convert`` and ``per_100g`` are for tests and for a future explicit CLI
command. Import code must not call them to rewrite ``food_nutrients`` rows.
Stored rows keep the source amount, raw value, raw unit, and definition.
"""

from __future__ import annotations

import decimal
import math
import re
from dataclasses import dataclass
from decimal import Decimal

__all__ = [
    "CANONICAL_UNITS",
    "IU_PER_MICROGRAM_VITAMIN_D",
    "KJ_PER_KCAL",
    "VITAMIN_D_DEFINITIONS",
    "QualifiedQuantity",
    "canonical_unit",
    "convert",
    "is_quantitative",
    "normalize_definition",
    "parse_qualified",
    "parse_quantity",
    "per_100g",
    "to_decimal",
]

# Thermochemical kilocalorie: 1 cal_th = 4.184 J exactly, so 1 kcal = 4.184 kJ.
# Primary source: NIST Special Publication 811, Guide for the Use of the
# International System of Units (SI), conversion factors.
# https://www.nist.gov/pml/special-publication-811
KJ_PER_KCAL = Decimal("4.184")

# Vitamin D2 (ergocalciferol) and vitamin D3 (cholecalciferol):
# 1 IU = 0.025 µg and 1 µg = 40 IU. The factor is not valid for vitamin A
# or vitamin E, whose IU definitions depend on chemical form.
# Primary source: NIH Office of Dietary Supplements, Vitamin D — Health
# Professional Fact Sheet.
# https://ods.od.nih.gov/factsheets/VitaminD-HealthProfessional/
IU_PER_MICROGRAM_VITAMIN_D = Decimal(40)

VITAMIN_D_DEFINITIONS = frozenset({"vitamin_D", "vitamin_D2", "vitamin_D3"})
CANONICAL_UNITS = frozenset({"g", "mg", "ug", "kcal", "kJ", "IU"})

_VITAMIN_A_TAGS = frozenset({"vitamin_A", "retinol", "beta_carotene", "RE", "RAE"})
_VITAMIN_E_TAGS = frozenset({"vitamin_E", "alpha_tocopherol", "tocopherol"})
_FOLATE_TAGS = frozenset({"DFE", "folic_acid", "folate"})
_MASS_TO_UG = {
    "g": Decimal(1_000_000),
    "mg": Decimal(1_000),
    "ug": Decimal(1),
}

# U+00B5 MICRO SIGN, U+03BC GREEK SMALL LETTER MU, U+039C GREEK CAPITAL LETTER MU.
_CHAR_MAP = str.maketrans(
    {
        "\u00b5": "u",
        "\u03bc": "u",
        "\u039c": "u",
        "\u2212": "-",
        "\u00a0": " ",
        "\u2009": " ",
        "\u202f": " ",
        "\uff1c": "<",
        "\uff1e": ">",
        "\uff0e": ".",
        "\uff0c": ",",
    }
)

_UNIT_ALIASES = {
    "g": "g",
    "gram": "g",
    "grams": "g",
    "mg": "mg",
    "milligram": "mg",
    "milligrams": "mg",
    "ug": "ug",
    "mcg": "ug",
    "microgram": "ug",
    "micrograms": "ug",
    "kcal": "kcal",
    "kilocalorie": "kcal",
    "kilocalories": "kcal",
    "kj": "kJ",
    "kilojoule": "kJ",
    "kilojoules": "kJ",
    "iu": "IU",
}
_PHRASE_UNITS = {
    "international unit": "IU",
    "international units": "IU",
}
_DEFINITIONS = {
    "vitamin d": "vitamin_D",
    "vit d": "vitamin_D",
    "vitamin d2": "vitamin_D2",
    "vit d2": "vitamin_D2",
    "ergocalciferol": "vitamin_D2",
    "vitamin d3": "vitamin_D3",
    "vit d3": "vitamin_D3",
    "cholecalciferol": "vitamin_D3",
    "vitamin a": "vitamin_A",
    "vit a": "vitamin_A",
    "retinol": "retinol",
    "beta carotene": "beta_carotene",
    "β carotene": "beta_carotene",
    "re": "RE",
    "retinol equivalent": "RE",
    "retinol equivalents": "RE",
    "rae": "RAE",
    "retinol activity equivalent": "RAE",
    "retinol activity equivalents": "RAE",
    "vitamin e": "vitamin_E",
    "vit e": "vitamin_E",
    "alpha tocopherol": "alpha_tocopherol",
    "d alpha tocopherol": "alpha_tocopherol",
    "dl alpha tocopherol": "alpha_tocopherol",
    "tocopherol": "tocopherol",
    "dfe": "DFE",
    "dietary folate equivalent": "DFE",
    "dietary folate equivalents": "DFE",
    "folic acid": "folic_acid",
    "folate": "folate",
    "food folate": "folate",
}
_MISSING_TEXT = frozenset({"", "-", "--", "—", "–", "n/a", "na", "null", "none"})
_NON_SCALAR = {
    "tr": "trace",
    "trace": "trace",
    "traces": "trace",
    "nd": "nd",
    "not detected": "nd",
    "not detectable": "nd",
    "bdl": "lt",
    "blq": "lt",
    "bloq": "lt",
    "below detection": "lt",
    "below detection limit": "lt",
    "below the detection limit": "lt",
    "below limit of detection": "lt",
    "below lod": "lt",
    "less than lod": "lt",
    "below quantification": "lt",
    "below quantification limit": "lt",
    "below the quantification limit": "lt",
    "below limit of quantification": "lt",
    "below loq": "lt",
    "less than loq": "lt",
    "<lod": "lt",
    "<loq": "lt",
    "<dl": "lt",
}
_OPS = {
    "<": "lt",
    ">": "gt",
    "<=": "le",
    ">=": "ge",
    "≤": "le",
    "≥": "ge",
    "~": "approx",
    "≈": "approx",
}
_NUMBER_RE = re.compile(
    r"^[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?(?:[eE][+-]?\d+)?$"
)
_NUMBER_TOKEN = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_OBSERVATION_RE = re.compile(
    rf"""
    ^\s*
    (?P<op><=|>=|≤|≥|<|>|~|≈)?
    \s*
    (?P<number>{_NUMBER_TOKEN})
    \s*
    (?P<rest>.*\S)?
    \s*$
    """,
    re.VERBOSE,
)
_WORD_PREFIXES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)^less\s+than\s+"), "lt"),
    (re.compile(r"(?i)^greater\s+than\s+"), "gt"),
    (re.compile(r"(?i)^at\s+most\s+"), "le"),
    (re.compile(r"(?i)^at\s+least\s+"), "ge"),
    (re.compile(r"(?i)^approx(?:imately|\.)?\s+"), "approx"),
    (re.compile(r"(?i)^about\s+"), "approx"),
)
_IU_DOT_RE = re.compile(r"(?i)\bi\s*\.\s*u\s*\.?")

@dataclass(frozen=True, slots=True)
class QualifiedQuantity:
    """A source quantity separated from its qualifier and definition.

    ``amount`` is set only for an exact finite scalar with no qualifier.
    Zero stays a real amount: check ``quantitative``, because a zero amount
    is still quantitative. ``bound`` holds a number attached to an inequality
    or approximation and is not a measured amount. Trace, not-detected, and
    below-detection text leave ``amount`` empty so they are not stored as zero.

    Qualifier codes are ``lt``, ``le``, ``gt``, ``ge``, ``approx``, ``trace``,
    and ``nd``. ``definition`` is set for a preserved tag such as ``RAE`` or
    ``DFE`` and is never rewritten to a different tag.
    """

    amount: Decimal | None
    unit: str | None
    qualifier: str | None
    bound: Decimal | None
    definition: str | None
    raw: str

    @property
    def quantitative(self) -> bool:
        """True only for an unqualified finite amount, including zero."""
        return self.qualifier is None and self.amount is not None

@dataclass(frozen=True, slots=True)
class _ParsedUnit:
    canonical: str | None
    identity: str
    definition: str | None
    label: str

def to_decimal(value: object) -> Decimal:
    """Convert a quantitative scalar to ``Decimal``.

    Accepts ``Decimal``, ``int``, and base-10 strings, including US thousands
    separators such as ``1,234.5``. Floats are accepted through ``str(value)``,
    which is the shortest decimal of that float and not its exact binary
    value; pass a ``Decimal`` or the original text when the source digits
    matter. Booleans, blank text, qualifiers, and non-finite values raise
    ``ValueError``. Other Python types raise ``TypeError``.
    """
    if isinstance(value, bool) or value is None:
        raise ValueError("value must be a finite number")
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("value must be a finite number")
        number = Decimal(str(value))
    elif isinstance(value, str):
        number = _decimal_from_text(value)
    else:
        raise TypeError("value must be Decimal, int, float, or a numeric string")
    if not number.is_finite():
        raise ValueError("value must be a finite number")
    return number

def canonical_unit(unit: str) -> str:
    """Return the canonical symbol for a mass, energy, or IU unit.

    Known results are ``g``, ``mg``, ``ug``, ``kcal``, ``kJ``, and ``IU``.
    A definition suffix such as ``RAE`` or ``DFE`` raises ``ValueError``
    instead of being stripped. Unknown units raise ``ValueError``.

    >>> canonical_unit("G")
    'g'
    >>> canonical_unit("MG")
    'mg'
    >>> canonical_unit("UG")
    'ug'
    >>> canonical_unit("µg")
    'ug'
    >>> canonical_unit("μg")
    'ug'
    >>> canonical_unit("I.U.")
    'IU'
    """
    parsed = _parse_unit(unit)
    if parsed.definition is not None or parsed.canonical is None:
        raise ValueError(f"unsupported unit: {unit!r}")
    return parsed.canonical

def normalize_definition(definition: str) -> str:
    """Return the preserved definition tag for ``definition``.

    ``vitamin_D``, ``vitamin_D2``, and ``vitamin_D3`` stay distinct.
    ``RE`` stays distinct from ``RAE``. ``DFE``, ``folic_acid``, and
    ``folate`` stay distinct. An unrecognized tag is returned as a stable
    slug and is not folded into a nearby definition.
    """
    if not isinstance(definition, str):
        raise TypeError("definition must be a string")
    key = _definition_key(definition)
    if not key:
        raise ValueError("definition is blank")
    known = _DEFINITIONS.get(key)
    if known is not None:
        return known
    return key.replace(" ", "_")

def parse_quantity(text: str) -> tuple[Decimal, str]:
    """Split an unqualified numeric quantity and unit.

    ``text`` must contain a finite number and a known unit, for example
    ``"100 g"``, ``"1.5 mg"``, ``"40 IU"``, or ``"12.5 µg"``. Qualifiers,
    missing text, and a definition suffix raise ``ValueError``. The unit is
    returned in canonical form.

    >>> parse_quantity("1,000 mg")
    (Decimal('1000'), 'mg')
    """
    parsed = parse_qualified(text)
    if not parsed.quantitative or parsed.amount is None or parsed.unit is None:
        raise ValueError(f"expected a numeric quantity and unit: {text!r}")
    if parsed.unit not in CANONICAL_UNITS:
        raise ValueError(f"unsupported unit in quantity: {text!r}")
    if parsed.definition is not None:
        raise ValueError(
            f"quantity carries definition {parsed.definition} and will not be stripped"
        )
    return parsed.amount, parsed.unit

def parse_qualified(text: str) -> QualifiedQuantity:
    """Parse a numeric quantity, unit, qualifier, and embedded definition.

    Plain numbers, including zero, are quantitative. ``trace``, ``nd``,
    inequalities, and approximations are not, and their ``amount`` is empty.
    Blank placeholders raise ``ValueError`` so they are not read as zero.
    Unrecognized text raises ``ValueError``; callers keep that original text
    as ``raw_value`` and leave the stored amount empty.
    """
    if not isinstance(text, str):
        raise TypeError("quantity text must be a string")
    raw = text
    cleaned = text.translate(_CHAR_MAP)
    cleaned = cleaned.replace("\u338d", "ug").replace("\u338e", "mg")
    if _is_missing_text(cleaned):
        raise ValueError("quantity is blank")
    folded = _fold_phrase(cleaned)
    non_scalar = _NON_SCALAR.get(folded)
    if non_scalar is not None:
        return QualifiedQuantity(None, None, non_scalar, None, None, raw)
    for pattern, qualifier in _WORD_PREFIXES:
        match = pattern.match(cleaned.strip())
        if match is not None:
            return _parse_numeric_body(cleaned.strip()[match.end() :], qualifier, raw)
    return _parse_numeric_body(cleaned, None, raw)

def is_quantitative(value: object) -> bool:
    """Return True when ``value`` is an unqualified finite scalar.

    ``None``, blank text, trace, and detection limits return False. They are
    not zero. Unrecognized text raises ``ValueError``.
    """
    if value is None:
        return False
    if isinstance(value, str):
        if _is_missing_text(value):
            return False
        return parse_qualified(value).quantitative
    try:
        to_decimal(value)
    except ValueError:
        return False
    return True

def convert(
    value: object,
    from_unit: str,
    to_unit: str,
    *,
    definition: str | None = None,
) -> Decimal:
    """Convert ``value`` from ``from_unit`` to ``to_unit`` and return a Decimal.

    Identical units, including unknown units with the same normalized spelling,
    return the quantitative value unchanged. Known mass units convert by exact
    powers of ten. ``kcal`` and ``kJ`` convert by 1 kcal = 4.184 kJ. IU converts
    with micrograms only when ``definition`` is ``vitamin_D``, ``vitamin_D2``,
    or ``vitamin_D3``, using 1 µg = 40 IU in either direction.

    Unsupported units, dimension mismatches, ambiguous vitamin A or vitamin E
    IU, folate DFE versus folic acid, and RE versus RAE raise ``ValueError``.
    Definitions are preserved: a conversion that would add, drop, or rewrite a
    definition is refused.

    This function is for tests and a future explicit CLI command. It must not
    be applied while writing nutrient rows.

    >>> convert(1, "g", "mg")
    Decimal('1000')
    >>> convert(1, "g", "ug")
    Decimal('1000000')
    >>> convert(1, "kcal", "kJ")
    Decimal('4.184')
    >>> convert(Decimal("4.184"), "kJ", "kcal")
    Decimal('1')
    >>> convert(40, "IU", "µg", definition="vitamin_D")
    Decimal('1')
    >>> convert(1, "μg", "IU", definition="vitamin_D2")
    Decimal('40')
    >>> convert(3, "spoon", "spoon")
    Decimal('3')
    """
    amount = to_decimal(value)
    src = _parse_unit(from_unit)
    dst = _parse_unit(to_unit)
    parameter = None if definition is None else normalize_definition(definition)
    if parameter is not None:
        for embedded in (src.definition, dst.definition):
            if embedded is not None and embedded != parameter:
                _raise_definition_conflict(parameter, embedded)
    if src.identity == dst.identity and src.definition == dst.definition:
        return amount

    tags = {tag for tag in (parameter, src.definition, dst.definition) if tag}
    iu_involved = src.canonical == "IU" or dst.canonical == "IU"
    if iu_involved and src.canonical != dst.canonical:
        return _convert_iu(amount, src, dst, tags)

    if src.definition != dst.definition:
        if src.definition and dst.definition:
            _raise_definition_conflict(src.definition, dst.definition)
        present = src.definition or dst.definition
        raise ValueError(
            "refusing to add or drop definition "
            f"{present}; definitions are preserved and not merged"
        )
    if src.canonical is None or dst.canonical is None:
        raise ValueError(
            f"unsupported unit conversion from {src.label!r} to {dst.label!r}"
        )
    src_dim = _dimension(src.canonical)
    dst_dim = _dimension(dst.canonical)
    if src_dim != dst_dim:
        raise ValueError(
            f"dimension mismatch: cannot convert {src.canonical} to {dst.canonical}"
        )
    if src_dim == "mass":
        return _scale(
            amount,
            _MASS_TO_UG[src.canonical],
            _MASS_TO_UG[dst.canonical],
        )
    if src_dim == "energy":
        return _convert_energy(amount, src.canonical, dst.canonical)
    raise ValueError(
        f"unsupported unit conversion from {src.label!r} to {dst.label!r}"
    )

def per_100g(value: object, portion_grams: object) -> Decimal:
    """Scale ``value`` from a positive gram portion onto a per-100 g basis.

    ``portion_grams`` must be a verified gram weight: a finite positive
    ``Decimal``, ``int``, numeric string, or quantity whose unit is ``g``
    (for example ``"50 g"``). Zero, negative weights, milligrams, micrograms,
    and household measures raise ``ValueError`` and are not converted into
    grams. Qualifiers raise ``ValueError`` and are not treated as zero.

    The result is an exact ``Decimal`` scaling of the number,
    ``value * 100 / portion_grams``. It is still expressed in the unit of
    ``value``. This does not rewrite nutrient rows or set a storage basis.

    >>> per_100g(Decimal("25"), Decimal("50"))
    Decimal('50')
    >>> per_100g("10", "50 g")
    Decimal('20')
    """
    amount = _quantitative_number(value)
    grams = _require_grams(portion_grams)
    return _scale(amount, Decimal(100), grams)

def _convert_iu(
    amount: Decimal,
    src: _ParsedUnit,
    dst: _ParsedUnit,
    tags: set[str],
) -> Decimal:
    if tags & _VITAMIN_A_TAGS:
        raise ValueError(
            "ambiguous vitamin A IU conversion is refused; "
            "retinol, carotenoid, RE, and RAE definitions are preserved and not merged"
        )
    if tags & _VITAMIN_E_TAGS:
        raise ValueError(
            "ambiguous vitamin E IU conversion is refused; "
            "natural and synthetic vitamin E definitions are preserved and not merged"
        )
    if tags & _FOLATE_TAGS:
        raise ValueError(
            "folate DFE and folic acid conversions are refused; "
            "definitions are preserved and not merged"
        )
    if tags <= VITAMIN_D_DEFINITIONS and len(tags) > 1:
        shown = " and ".join(sorted(tags))
        raise ValueError(f"definitions differ and will not be merged: {shown}")
    pair = {src.canonical, dst.canonical}
    if pair == {"IU", "ug"} and len(tags) == 1 and tags <= VITAMIN_D_DEFINITIONS:
        if src.canonical == "IU":
            return _scale(amount, Decimal(1), IU_PER_MICROGRAM_VITAMIN_D)
        return _scale(amount, IU_PER_MICROGRAM_VITAMIN_D, Decimal(1))
    if len(tags) == 1 and tags <= VITAMIN_D_DEFINITIONS:
        raise ValueError("vitamin D IU converts only with micrograms; 1 µg = 40 IU")
    if not tags:
        raise ValueError(
            "IU conversion requires definition vitamin_D, vitamin_D2, or vitamin_D3"
        )
    raise ValueError(
        f"unsupported unit conversion from {src.label!r} to {dst.label!r}"
    )

def _convert_energy(amount: Decimal, src: str, dst: str) -> Decimal:
    if src == dst:
        return amount
    if src == "kcal" and dst == "kJ":
        return _scale(amount, KJ_PER_KCAL, Decimal(1))
    if src == "kJ" and dst == "kcal":
        return _scale(amount, Decimal(1), KJ_PER_KCAL)
    raise ValueError(f"dimension mismatch: cannot convert {src} to {dst}")

def _raise_definition_conflict(left: str, right: str) -> None:
    pair = {left, right}
    if pair == {"RE", "RAE"}:
        raise ValueError(
            "incompatible RE/RAE conversion; definitions are preserved and not merged"
        )
    if pair <= _FOLATE_TAGS and len(pair) > 1:
        raise ValueError(
            "folate DFE and folic acid conversions are refused; "
            "definitions are preserved and not merged"
        )
    shown = " and ".join(sorted(pair))
    raise ValueError(f"definitions differ and will not be merged: {shown}")

def _scale(amount: Decimal, numerator: Decimal, denominator: Decimal) -> Decimal:
    with decimal.localcontext() as ctx:
        ctx.traps[decimal.DivisionByZero] = False
        ctx.traps[decimal.InvalidOperation] = False
        ctx.traps[decimal.Overflow] = False
        result = amount * numerator / denominator
    if not result.is_finite():
        raise ValueError("conversion is not finite")
    return result

def _dimension(canonical: str) -> str:
    if canonical in _MASS_TO_UG:
        return "mass"
    if canonical in {"kcal", "kJ"}:
        return "energy"
    if canonical == "IU":
        return "activity"
    raise ValueError(f"unsupported unit: {canonical!r}")

def _parse_unit(unit: object) -> _ParsedUnit:
    if not isinstance(unit, str):
        raise TypeError("unit must be a string")
    label = _prepare_unit_text(unit)
    if not label:
        raise ValueError("unit is blank")
    phrase = label.casefold()
    if phrase in _PHRASE_UNITS:
        canonical = _PHRASE_UNITS[phrase]
        return _ParsedUnit(canonical, canonical, None, label)
    if " " not in phrase:
        compact = phrase.replace(".", "")
        canonical = _UNIT_ALIASES.get(compact)
        if canonical is not None:
            return _ParsedUnit(canonical, canonical, None, label)
    def_key = _definition_key(label)
    if def_key in _DEFINITIONS:
        definition = _DEFINITIONS[def_key]
        return _ParsedUnit(None, f"definition:{definition}", definition, label)
    token, _, remainder = label.partition(" ")
    token_key = token.casefold().replace(".", "")
    canonical = _UNIT_ALIASES.get(token_key)
    if remainder and canonical is not None:
        remainder_key = _definition_key(remainder)
        if remainder_key in _DEFINITIONS:
            definition = _DEFINITIONS[remainder_key]
            return _ParsedUnit(canonical, canonical, definition, label)
        return _ParsedUnit(None, phrase, None, label)
    if canonical is not None and not remainder:
        return _ParsedUnit(canonical, canonical, None, label)
    return _ParsedUnit(None, phrase, None, label)

def _prepare_unit_text(unit: str) -> str:
    text = unit.strip().translate(_CHAR_MAP)
    text = text.replace("\u338d", "ug").replace("\u338e", "mg")
    text = _IU_DOT_RE.sub("IU", text)
    return re.sub(r"\s+", " ", text).strip()

def _definition_key(text: str) -> str:
    folded = text.strip().translate(_CHAR_MAP).casefold()
    folded = folded.replace("_", " ").replace("-", " ").replace(".", "")
    return re.sub(r"\s+", " ", folded).strip()

def _fold_phrase(text: str) -> str:
    folded = text.strip().casefold().translate(_CHAR_MAP)
    folded = folded.replace(".", "")
    return re.sub(r"\s+", " ", folded).strip()

def _is_missing_text(text: str) -> bool:
    return text.strip().casefold() in _MISSING_TEXT

def _decimal_from_text(text: str) -> Decimal:
    raw = text.strip().translate(_CHAR_MAP)
    if not raw or not _NUMBER_RE.fullmatch(raw):
        raise ValueError(f"not a quantitative number: {text!r}")
    try:
        return Decimal(raw.replace(",", ""))
    except decimal.InvalidOperation as exc:
        raise ValueError(f"not a quantitative number: {text!r}") from exc

def _without_thousands_commas(text: str) -> str:
    if "," not in text:
        return text
    if re.search(r",\d{1,2}(?:\D|$)", text) or not re.search(r"\d,\d{3}(?:\D|$)", text):
        raise ValueError(f"unrecognized quantity: {text!r}")
    return re.sub(r",(?=\d{3}(?:\D|$))", "", text)

def _parse_numeric_body(text: str, qualifier: str | None, raw: str) -> QualifiedQuantity:
    body = _without_thousands_commas(text.strip())
    match = _OBSERVATION_RE.fullmatch(body)
    if match is None:
        raise ValueError(f"unrecognized quantity: {raw!r}")
    op = match.group("op")
    if op is not None and qualifier is not None:
        raise ValueError(f"unrecognized quantity: {raw!r}")
    if qualifier is None and op is not None:
        qualifier = _OPS[op]
    rest = match.group("rest")
    if rest and rest[0].isdigit():
        raise ValueError(f"unrecognized quantity: {raw!r}")
    if rest in {"*", "**", "†", "‡"}:
        raise ValueError(f"unrecognized quantity: {raw!r}")
    number = Decimal(match.group("number"))
    if not number.is_finite():
        raise ValueError(f"unrecognized quantity: {raw!r}")
    unit: str | None = None
    definition: str | None = None
    if rest:
        parsed = _parse_unit(rest)
        definition = parsed.definition
        if parsed.canonical is not None:
            unit = parsed.canonical
        elif parsed.definition is None:
            unit = parsed.label
    if qualifier is None:
        return QualifiedQuantity(number, unit, None, None, definition, raw)
    return QualifiedQuantity(None, unit, qualifier, number, definition, raw)

def _quantitative_number(value: object) -> Decimal:
    if isinstance(value, str):
        if _is_missing_text(value):
            raise ValueError("value must be an unqualified finite number")
        try:
            return to_decimal(value)
        except ValueError:
            parsed = parse_qualified(value)
        if not parsed.quantitative or parsed.amount is None:
            raise ValueError("value must be an unqualified finite number")
        return parsed.amount
    return to_decimal(value)

def _require_grams(portion_grams: object) -> Decimal:
    message = "portion_grams must be a positive verified gram weight"
    if isinstance(portion_grams, str):
        text = portion_grams.strip()
        if not text or _is_missing_text(text):
            raise ValueError(message)
        try:
            grams = to_decimal(text)
        except ValueError:
            try:
                parsed = parse_qualified(text)
            except (TypeError, ValueError) as exc:
                raise ValueError(message) from exc
            if (
                not parsed.quantitative
                or parsed.amount is None
                or parsed.definition is not None
                or parsed.unit != "g"
            ):
                raise ValueError(message)
            grams = parsed.amount
        except TypeError as exc:
            raise ValueError(message) from exc
    else:
        try:
            grams = to_decimal(portion_grams)
        except (TypeError, ValueError) as exc:
            raise ValueError(message) from exc
    if grams <= 0:
        raise ValueError(message)
    return grams
