"""Read USDA SR Legacy and Foundation Foods archives into laylife records."""

from __future__ import annotations

import codecs
import csv
import io
import json
import re
import zipfile
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath

from laylife.searchnames import aliases_for, names_for

__all__ = ["read_usda"]

QUANTITATIVE = "quantitative"
NOT_REPORTED = "not_reported"
NOT_QUANTITATIVE = "not_quantitative"
REPORTED_ZERO_UNRESOLVED = "reported_zero_unresolved"
BELOW_QUANTIFICATION_LIMIT = "below_quantification_limit"
BELOW_DETECTION_LIMIT = "below_detection_limit"
TRACE = "trace"
BASIS_PER_100G = "per_100g_edible"
BASIS_SPECIFIC_GRAVITY = "specific_gravity"

_FOOD_FIELDS = (
    "fdc_id",
    "data_type",
    "description",
    "food_category_id",
    "publication_date",
)
_LEGACY_FIELDS = ("fdc_id", "NDB_number")
_NUTRIENT_FIELDS = ("id", "name", "unit_name", "nutrient_nbr", "rank")
_DERIVATION_FIELDS = ("id", "code", "description", "source_id")
_CATEGORY_FIELDS = ("id", "code", "description")
_MEASURE_FIELDS = ("id", "name")
_OBSERVATION_FIELDS = (
    "id",
    "fdc_id",
    "nutrient_id",
    "amount",
    "data_points",
    "derivation_id",
    "min",
    "max",
    "median",
    "footnote",
    "min_year_acquired",
)
_PORTION_FIELDS = (
    "id",
    "fdc_id",
    "seq_num",
    "amount",
    "measure_unit_id",
    "portion_description",
    "modifier",
    "gram_weight",
    "data_points",
    "footnote",
    "min_year_acquired",
)
_SAMPLE_TYPES = {
    "sample",
    "sample_food",
    "sub_sample",
    "sub_sample_food",
    "subsample",
    "agricultural_acquisition",
    "market_acquisition",
}
_MICRO = str.maketrans({"µ": "u", "μ": "u", "Μ": "u"})
_UNIT_EQUIVALENTS = {
    "g": "g",
    "gm": "g",
    "gram": "g",
    "grams": "g",
    "mg": "mg",
    "ug": "µg",
    "mcg": "µg",
    "microgram": "µg",
    "micrograms": "µg",
    "kcal": "kcal",
    "kj": "kJ",
    "iu": "IU",
    "i.u.": "IU",
    "i.u": "IU",
}
_SPECIFIC_GRAVITY_UNITS = {
    "sp gr",
    "sp. gr.",
    "sp. gr",
    "spgr",
    "specific gravity",
    "specific_gravity",
}
_LOQ_CODES = {"loq", "blq", "bql"}
_TRACE_CODES = {"tr", "trace"}
_LOD_CODES = {"lod", "nd", "bld"}
_LOQ_TEXT = re.compile(
    r"\bloq\b|limit of quantification|below quantification",
    re.IGNORECASE,
)
_TRACE_TEXT = re.compile(r"\btrace\b", re.IGNORECASE)
_LOD_TEXT = re.compile(
    r"\blod\b|limit of detection|below detection|\bnot detected\b",
    re.IGNORECASE,
)
_RELIABLE_ZERO = re.compile(
    r"\b(inherently zero|known to be zero|true zero|quantified zero|measured as zero)\b",
    re.IGNORECASE,
)
_STATE_WORD = re.compile(
    r"\b(uncooked|cooked|raw|dehydrated)\b",
    re.IGNORECASE,
)

def read_usda(code, path, index_dir):
    """Return foods, nutrients, observations, portions, and aliases for one USDA archive."""
    dataset = str(code).strip().lower()
    archive = Path(path)
    if not archive.is_file():
        raise FileNotFoundError(str(archive))
    if dataset == "sr":
        return _read_csv_dataset(
            archive,
            index_dir,
            "sr",
            "sr_legacy_food.csv",
            _LEGACY_FIELDS,
            "sr_legacy_food",
            False,
        )
    if dataset == "foundation":
        with zipfile.ZipFile(archive) as bundle:
            json_name = _json_member(bundle)
            basenames = _basenames(bundle)
        if json_name is not None:
            return _read_foundation_json(archive, index_dir)
        if "food.csv" in basenames and "foundation_food.csv" in basenames:
            return _read_csv_dataset(
                archive,
                index_dir,
                "foundation",
                "foundation_food.csv",
                ("fdc_id",),
                "foundation_food",
                True,
            )
        raise FileNotFoundError(
            "foundation archive has no FoundationFoods JSON and no food.csv"
        )
    raise ValueError(f"unsupported USDA dataset: {code}")

def _read_csv_dataset(
    path,
    index_dir,
    dataset,
    link_basename,
    link_fields,
    link_raw_key,
    skip_samples,
):
    with zipfile.ZipFile(path) as bundle:
        food_rows = _load_csv(bundle, "food.csv", _FOOD_FIELDS)
        link_rows = _load_csv(bundle, link_basename, link_fields)
        nutrient_rows = _load_csv(bundle, "nutrient.csv", _NUTRIENT_FIELDS)
        category_rows = _load_csv(bundle, "food_category.csv", _CATEGORY_FIELDS)
        measure_rows = _load_csv(bundle, "measure_unit.csv", _MEASURE_FIELDS)
        try:
            derivation_rows = _load_csv(
                bundle, "food_nutrient_derivation.csv", _DERIVATION_FIELDS
            )
        except FileNotFoundError:
            if dataset != "foundation":
                raise
            derivation_rows = []
        observation_encoding = _prepare_scan(
            bundle, "food_nutrient.csv", _OBSERVATION_FIELDS
        )
        portion_encoding = _prepare_scan(bundle, "food_portion.csv", _PORTION_FIELDS)

    links = _first_index(link_rows, "fdc_id")
    categories = _first_index(category_rows, "id")
    measures = _first_index(measure_rows, "id")
    derivations = _first_index(derivation_rows, "id")
    nutrients = _nutrient_catalog(nutrient_rows)
    selected = _select_food_rows(food_rows, set(links), skip_samples)
    records = [
        _csv_food_record(row, links[row_id], categories, link_raw_key)
        for row_id, row in selected.items()
    ]
    foods, aliases = _publish(dataset, index_dir, records)
    food_ids = {food["food_key"] for food in foods}
    observations = _Scan(
        path,
        "food_nutrient.csv",
        _OBSERVATION_FIELDS,
        observation_encoding,
        _csv_observation(dataset, food_ids, nutrients, derivations),
    )
    portions = _Scan(
        path,
        "food_portion.csv",
        _PORTION_FIELDS,
        portion_encoding,
        _csv_portion(food_ids, measures),
    )
    nutrient_list = sorted(
        nutrients.values(),
        key=lambda item: _sort_key(item["source_nutrient_key"]),
    )
    return foods, nutrient_list, observations, portions, aliases

def _read_foundation_json(path, index_dir):
    with zipfile.ZipFile(path) as bundle:
        member = _json_member(bundle)
        if member is None:
            raise FileNotFoundError("foundation JSON member is missing")
        encoding = _choose_encoding(bundle, member)
        with _open_text(bundle, member, encoding, newline=None) as text:
            payload = json.load(text, parse_float=Decimal)
    foods_raw = payload.get("FoundationFoods") if isinstance(payload, dict) else None
    if not isinstance(foods_raw, list):
        raise ValueError("foundation JSON missing FoundationFoods list")

    catalog = {}
    selected = {}
    observations = []
    portions = []
    seen_rows = set()
    seen_portions = set()
    for food in foods_raw:
        if not isinstance(food, dict):
            raise ValueError("foundation food is not an object")
        if _is_sample_food(food):
            continue
        food_key = _id_text(food.get("fdcId"))
        if food_key not in selected:
            selected[food_key] = food
        for item in _object_list(food.get("foodNutrients"), "foodNutrients"):
            observation = _json_observation(food_key, item, catalog, seen_rows)
            if observation is not None:
                observations.append(observation)
        for index, portion in enumerate(
            _object_list(food.get("foodPortions"), "foodPortions")
        ):
            built = _json_portion(food_key, portion, index, seen_portions)
            if built is not None:
                portions.append(built)

    records = [_json_food_record(food_key, food) for food_key, food in selected.items()]
    foods, aliases = _publish("foundation", index_dir, records)
    nutrient_list = sorted(
        catalog.values(),
        key=lambda item: _sort_key(item["source_nutrient_key"]),
    )
    return foods, nutrient_list, observations, portions, aliases

class _Scan:
    """Reopen a CSV member on every iteration and yield one transformed row at a time."""

    def __init__(self, path, basename, required, encoding, transform):
        self.path = Path(path)
        self.basename = basename
        self.required = required
        self.encoding = encoding
        self.transform = transform

    def __iter__(self):
        with zipfile.ZipFile(self.path) as bundle:
            member = _member(bundle, self.basename)
            seen = set()
            with _open_text(bundle, member, self.encoding) as text:
                reader = csv.DictReader(text)
                _require_fields(reader.fieldnames, self.required, self.basename)
                for row in reader:
                    item = self.transform(row)
                    if item is None:
                        continue
                    identity, record = item
                    if identity in seen:
                        continue
                    seen.add(identity)
                    yield record

def _csv_observation(dataset, food_ids, nutrients, derivations):
    def transform(row):
        food_key = _optional_id(row.get("fdc_id"))
        if food_key is None or food_key not in food_ids:
            return None
        row_key = _id_text(row.get("id"))
        nutrient_key = _id_text(row.get("nutrient_id"))
        definition = nutrients.get(nutrient_key)
        if definition is None:
            raise ValueError(f"nutrient_id {nutrient_key} has no definition")
        deriv_key = _token(row.get("derivation_id"))
        derivation = derivations.get(deriv_key) if deriv_key else None
        deriv_code = _token(derivation.get("code")) if derivation else None
        description = _method(derivation.get("description") if derivation else None)
        footnote = _marker_text(row.get("footnote"))
        raw_value, number = _parse_reported(row.get("amount"))
        amount, status, method = _classify(
            dataset,
            raw_value,
            number,
            deriv_code,
            description,
            footnote,
            _has_loq(row),
        )
        source_unit = definition["source_unit"]
        return row_key, {
            "food_key": food_key,
            "row_key": row_key,
            "source_nutrient_key": nutrient_key,
            "nutrient_code": f"usda:{nutrient_key}",
            "raw_value": raw_value,
            "raw_unit": source_unit,
            "amount": amount,
            "unit": _normalize_unit(source_unit),
            "value_status": status,
            "method": method,
            "basis": _basis(source_unit, definition["name"]),
            "raw": _json_safe(dict(row)),
        }

    return transform

def _csv_portion(food_ids, measures):
    def transform(row):
        food_key = _optional_id(row.get("fdc_id"))
        if food_key is None or food_key not in food_ids:
            return None
        portion_key = _id_text(row.get("id"))
        unit_row = measures.get(_token(row.get("measure_unit_id")) or "")
        unit_name = None if unit_row is None else _optional_exact(unit_row.get("name"))
        gram_text, grams = _parse_reported(row.get("gram_weight"))
        label = _portion_label(
            _optional_exact(row.get("portion_description")),
            _optional_exact(row.get("amount")),
            unit_name,
            _optional_exact(row.get("modifier")),
            gram_text,
        )
        return f"{food_key}\0{portion_key}", {
            "food_key": food_key,
            "portion_key": portion_key,
            "label": label,
            "grams": grams,
            "raw": _json_safe(dict(row)),
        }

    return transform

def _json_observation(food_key, item, catalog, seen_rows):
    if not isinstance(item, dict):
        raise ValueError(f"food {food_key} has a nutrient row that is not an object")
    row_key = _id_text(item.get("id"))
    if row_key in seen_rows:
        return None
    nutrient = item.get("nutrient")
    if not isinstance(nutrient, dict):
        raise ValueError(f"food nutrient {row_key} is missing nutrient metadata")
    nutrient_key = _remember_nutrient(catalog, nutrient)
    definition = catalog[nutrient_key]
    source_unit = _clean_unit(nutrient.get("unitName"))
    if source_unit is None:
        source_unit = _clean_unit(nutrient.get("unit_name"))
    if source_unit is None:
        source_unit = definition["source_unit"]
    name = nutrient.get("name")
    nutrient_name = name if isinstance(name, str) and name != "" else definition["name"]
    deriv_code, description = _derivation_text(item.get("foodNutrientDerivation"))
    raw_value, number = _parse_reported(item.get("amount"))
    amount, status, method = _classify(
        "foundation",
        raw_value,
        number,
        deriv_code,
        description,
        _marker_text(item.get("footnote")),
        _loq_present(item.get("loq")),
    )
    seen_rows.add(row_key)
    return {
        "food_key": food_key,
        "row_key": row_key,
        "source_nutrient_key": nutrient_key,
        "nutrient_code": f"usda:{nutrient_key}",
        "raw_value": raw_value,
        "raw_unit": source_unit,
        "amount": amount,
        "unit": _normalize_unit(source_unit),
        "value_status": status,
        "method": method,
        "basis": _basis(source_unit, nutrient_name),
        "raw": _json_safe(item),
    }

def _json_portion(food_key, portion, index, seen_portions):
    if not isinstance(portion, dict):
        raise ValueError(f"food {food_key} has a portion that is not an object")
    if portion.get("id") not in (None, ""):
        portion_key = _id_text(portion.get("id"))
    else:
        sequence = portion.get("sequenceNumber", portion.get("seq_num"))
        portion_key = (
            f"seq:{_id_text(sequence)}" if sequence not in (None, "") else f"seq:{index}"
        )
    identity = f"{food_key}\0{portion_key}"
    if identity in seen_portions:
        return None
    measure = portion.get("measureUnit")
    unit_name = None
    if isinstance(measure, dict):
        unit_name = _optional_exact(measure.get("name"))
    amount_value = portion.get("amount") if portion.get("amount") is not None else portion.get("value")
    gram_text, grams = _parse_reported(portion.get("gramWeight", portion.get("gram_weight")))
    seen_portions.add(identity)
    return {
        "food_key": food_key,
        "portion_key": portion_key,
        "label": _portion_label(
            _optional_exact(portion.get("portionDescription") or portion.get("portion_description")),
            _plain(amount_value),
            unit_name,
            _optional_exact(portion.get("modifier")),
            gram_text,
        ),
        "grams": grams,
        "raw": _json_safe(portion),
    }

def _publish(dataset, index_dir, records):
    foods = []
    aliases = []
    index = Path(index_dir)
    ordered = sorted(records, key=lambda item: _sort_key(item["food_key"]))
    for record in ordered:
        original = record["original"]
        food_key = record["food_key"]
        zh, synonyms = names_for(dataset, food_key, original, index)
        if synonyms is None:
            synonyms = []
        else:
            synonyms = list(synonyms)
        foods.append(
            {
                "food_key": food_key,
                "name_original": original,
                "name_zh": zh,
                "name_en": original,
                "category": record["category"],
                "state": record["state"],
                "description": original,
                "edible_fraction": None,
                "raw": record["raw"],
            }
        )
        aliases.extend(aliases_for(food_key, original, zh, original, synonyms))
    return foods, aliases

def _csv_food_record(row, link_row, categories, link_raw_key):
    food_key = _id_text(row.get("fdc_id"))
    original = _exact(row.get("description"))
    return {
        "food_key": food_key,
        "original": original,
        "category": _category_name(categories, row.get("food_category_id")),
        "state": _detect_state(original),
        "raw": {
            "food": _json_safe(dict(row)),
            link_raw_key: _json_safe(dict(link_row)),
        },
    }

def _json_food_record(food_key, food):
    original = _exact(food.get("description"))
    return {
        "food_key": food_key,
        "original": original,
        "category": _json_category(food.get("foodCategory")),
        "state": _detect_state(original),
        "raw": _json_safe(food),
    }

def _select_food_rows(food_rows, link_ids, skip_samples):
    selected = {}
    for row in food_rows:
        food_key = _optional_id(row.get("fdc_id"))
        if food_key is None or food_key not in link_ids or food_key in selected:
            continue
        if skip_samples and _is_sample_type(row.get("data_type")):
            continue
        selected[food_key] = row
    return selected

def _nutrient_catalog(rows):
    catalog = {}
    for row in rows:
        key = _id_text(row.get("id"))
        if key in catalog:
            continue
        source_unit = _clean_unit(row.get("unit_name"))
        name = _exact(row.get("name"))
        catalog[key] = {
            "source_nutrient_key": key,
            "nutrient_code": f"usda:{key}",
            "name": name,
            "unit": _normalize_unit(source_unit),
            "source_name": name,
            "source_unit": source_unit,
        }
    return catalog

def _remember_nutrient(catalog, nutrient):
    key = _id_text(nutrient.get("id"))
    if key in catalog:
        return key
    source_unit = _clean_unit(nutrient.get("unitName"))
    if source_unit is None:
        source_unit = _clean_unit(nutrient.get("unit_name"))
    name = nutrient.get("name")
    name_text = name if isinstance(name, str) else ("" if name is None else str(name))
    catalog[key] = {
        "source_nutrient_key": key,
        "nutrient_code": f"usda:{key}",
        "name": name_text,
        "unit": _normalize_unit(source_unit),
        "source_name": name_text,
        "source_unit": source_unit,
    }
    return key

def _first_index(rows, key):
    indexed = {}
    for row in rows:
        identity = _optional_id(row.get(key))
        if identity is None or identity in indexed:
            continue
        indexed[identity] = row
    return indexed

def _classify(dataset, raw_value, number, deriv_code, description, footnote, loq_hit):
    """Separate a reported literal from the normalized numeric amount.

    A nonzero finite amount stays quantitative even when nearby text mentions a
    limit. Explicit LOQ, trace, and detection markers apply to zero, blank, and
    non-numeric results. Foundation zeros without that evidence keep the literal
    and clear the normalized amount. SR declared zeros stay numeric unless a
    below-limit marker is present. Method text is the official derivation
    description; a broad analytical-or-derived source is not used.
    """
    method = _method(description)
    if number is not None and number != 0:
        return number, QUANTITATIVE, method
    if loq_hit:
        return None, BELOW_QUANTIFICATION_LIMIT, method
    explicit = _explicit_status(deriv_code, description, footnote, raw_value)
    if explicit is not None:
        return None, explicit, method
    if number is None:
        status = NOT_REPORTED if raw_value is None else NOT_QUANTITATIVE
        return None, status, method
    if dataset == "sr" or _reliable_zero(description, footnote):
        return number, QUANTITATIVE, method
    return None, REPORTED_ZERO_UNRESOLVED, method

def _explicit_status(deriv_code, description, footnote, amount_text):
    code_key = (deriv_code or "").strip().casefold()
    if code_key in _LOQ_CODES:
        return BELOW_QUANTIFICATION_LIMIT
    if code_key in _TRACE_CODES:
        return TRACE
    if code_key in _LOD_CODES:
        return BELOW_DETECTION_LIMIT
    blob = " ".join(part for part in (description, footnote, amount_text) if part)
    if not blob:
        return None
    if _LOQ_TEXT.search(blob):
        return BELOW_QUANTIFICATION_LIMIT
    if _TRACE_TEXT.search(blob):
        return TRACE
    if _LOD_TEXT.search(blob):
        return BELOW_DETECTION_LIMIT
    return None

def _reliable_zero(description, footnote):
    blob = " ".join(part for part in (description, footnote) if part)
    return bool(blob and _RELIABLE_ZERO.search(blob))

def _method(description):
    if description is None or isinstance(description, bool):
        return None
    text = description if isinstance(description, str) else str(description)
    text = text.strip()
    return text or None

def _derivation_text(value):
    if not isinstance(value, dict):
        return None, None
    return _token(value.get("code")), _method(value.get("description"))

def _detect_state(description):
    """Return raw or cooked from explicit words. uncooked is not cooked; dehydrated is not raw."""
    if not description:
        return None
    state = None
    dehydrated = False
    for match in _STATE_WORD.finditer(description):
        word = match.group(1).lower()
        if word == "dehydrated":
            dehydrated = True
            if state == "raw":
                state = None
        elif word == "uncooked":
            if state == "cooked":
                state = None
        elif word == "cooked":
            state = "cooked"
        elif word == "raw" and not dehydrated:
            state = "raw"
    return state

def _normalize_unit(unit):
    if unit is None:
        return None
    key = unit.translate(_MICRO).casefold()
    return _UNIT_EQUIVALENTS.get(key, unit)

def _basis(unit, name):
    unit_key = (unit or "").strip().casefold()
    name_key = (name or "").strip().casefold()
    compact = unit_key.replace(" ", "")
    if (
        name_key == "specific gravity"
        or name_key.startswith("specific gravity ")
        or unit_key in _SPECIFIC_GRAVITY_UNITS
        or "specific gravity" in unit_key
    ):
        return BASIS_SPECIFIC_GRAVITY
    if unit_key == "ph" or name_key == "ph":
        return "ph"
    if "100ml" in compact or compact.endswith("/ml") or compact.endswith("perml"):
        return "per_100ml"
    if unit_key == "ratio":
        return "ratio"
    if unit_key in {"%", "percent", "percentage"}:
        return "percent"
    return BASIS_PER_100G

def _portion_label(description, amount, unit, modifier, grams_text):
    parts = []
    if description:
        parts.append(description)
    measure = " ".join(bit for bit in (amount, unit, modifier) if bit)
    if measure and (not description or measure not in description):
        parts.append(measure)
    label = " ".join(parts).strip()
    if grams_text:
        shown = f"({grams_text} g)"
        label = f"{label} {shown}".strip() if label else f"{grams_text} g"
    return label

def _parse_reported(value):
    if value is None or isinstance(value, bool):
        return None, None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None, None
        try:
            number = Decimal(text)
        except InvalidOperation:
            return text, None
        if not number.is_finite():
            return text, None
        return text, number
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None, None
        return format(value, "f"), value
    if isinstance(value, int):
        return str(value), Decimal(value)
    if isinstance(value, float):
        if value != value or value in {float("inf"), float("-inf")}:
            return None, None
        number = Decimal(str(value))
        if not number.is_finite():
            return None, None
        return format(number, "f"), number
    text = str(value).strip()
    if not text:
        return None, None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return text, None
    if not number.is_finite():
        return text, None
    return text, number

def _plain(value):
    text, _number = _parse_reported(value)
    return text

def _json_safe(value):
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        return format(value, "f")
    if isinstance(value, float):
        if value != value or value in {float("inf"), float("-inf")}:
            return None
        return format(Decimal(str(value)), "f")
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8-sig")
        except UnicodeDecodeError:
            return value.decode("latin-1")
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item) for item in value]
    return str(value)

def _json_category(value):
    if isinstance(value, dict):
        return _optional_exact(value.get("description"))
    return _optional_exact(value)

def _category_name(categories, category_id):
    identity = _token(category_id)
    if identity is None:
        return None
    row = categories.get(identity)
    if row is None:
        return None
    return _optional_exact(row.get("description"))

def _is_sample_food(food):
    for key in ("dataType", "data_type", "foodClass", "food_class"):
        if _is_sample_type(food.get(key)):
            return True
    return False

def _is_sample_type(value):
    token = _type_token(value)
    if not token:
        return False
    if token in _SAMPLE_TYPES:
        return True
    return token.startswith("sample") or "sub_sample" in token

def _type_token(value):
    if value is None or isinstance(value, bool):
        return ""
    text = value if isinstance(value, str) else str(value)
    text = text.strip().lower().replace("-", " ").replace("_", " ")
    return "_".join(text.split())

def _object_list(value, label):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    raise ValueError(f"{label} is not a list")

def _has_loq(row):
    if "loq" in row:
        return _loq_present(row.get("loq"))
    if "LOQ" in row:
        return _loq_present(row.get("LOQ"))
    return False

def _loq_present(value):
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True

def _marker_text(value):
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return _token(value)

def _id_text(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("missing id")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-integral id")
        integral = value.to_integral_value()
        if value != integral:
            raise ValueError("non-integral id")
        return str(int(integral))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("missing id")
        return text
    raise ValueError("missing id")

def _optional_id(value):
    try:
        return _id_text(value)
    except ValueError:
        return None

def _token(value):
    if value is None or isinstance(value, bool):
        return None
    text = value.strip() if isinstance(value, str) else str(value).strip()
    return text or None

def _exact(value):
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return str(value)

def _optional_exact(value):
    if value is None or isinstance(value, bool):
        return None
    text = value if isinstance(value, str) else str(value)
    if not text.strip():
        return None
    return text

def _clean_unit(value):
    if value is None or isinstance(value, bool):
        return None
    text = value if isinstance(value, str) else str(value)
    text = text.strip()
    return text or None

def _sort_key(value):
    try:
        return (0, int(value))
    except (TypeError, ValueError):
        return (1, str(value))

def _basenames(bundle):
    names = set()
    for info in bundle.infolist():
        if not _is_dir(info):
            names.add(PurePosixPath(info.filename).name)
    return names

def _member(bundle, basename):
    matches = [
        info.filename
        for info in bundle.infolist()
        if not _is_dir(info) and PurePosixPath(info.filename).name == basename
    ]
    if not matches:
        raise FileNotFoundError(f"{basename} is not in the archive")
    if len(matches) > 1:
        raise ValueError(f"multiple archive members named {basename}")
    return matches[0]

def _json_member(bundle):
    names = [
        info.filename
        for info in bundle.infolist()
        if not _is_dir(info) and PurePosixPath(info.filename).name.lower().endswith(".json")
    ]
    if not names:
        return None
    foundation = [
        name for name in names if "foundation" in PurePosixPath(name).name.lower()
    ]
    pool = foundation or names
    return max(pool, key=lambda name: bundle.getinfo(name).file_size)

def _is_dir(info):
    if info.filename.endswith("/"):
        return True
    checker = getattr(info, "is_dir", None)
    return bool(checker()) if callable(checker) else False

def _load_csv(bundle, basename, required):
    member = _member(bundle, basename)
    data = bundle.read(member)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    _require_fields(reader.fieldnames, required, basename)
    return [dict(row) for row in reader]

def _prepare_scan(bundle, basename, required):
    member = _member(bundle, basename)
    encoding = _choose_encoding(bundle, member)
    with _open_text(bundle, member, encoding) as text:
        reader = csv.DictReader(text)
        _require_fields(reader.fieldnames, required, basename)
    return encoding

def _choose_encoding(bundle, member):
    decoder = codecs.getincrementaldecoder("utf-8-sig")("strict")
    with bundle.open(member) as binary:
        try:
            while True:
                chunk = binary.read(1024 * 1024)
                if not chunk:
                    decoder.decode(b"", True)
                    return "utf-8-sig"
                decoder.decode(chunk)
        except UnicodeDecodeError:
            return "latin-1"

@contextmanager
def _open_text(bundle, member, encoding, newline=""):
    wrapper = io.TextIOWrapper(
        bundle.open(member),
        encoding=encoding,
        errors="strict",
        newline=newline,
    )
    try:
        yield wrapper
    finally:
        wrapper.close()

def _require_fields(fieldnames, required, basename):
    if not fieldnames:
        raise ValueError(f"{basename} has no header")
    missing = [name for name in required if name not in fieldnames]
    if missing:
        raise ValueError(f"{basename} missing columns: {', '.join(missing)}")
