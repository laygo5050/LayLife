"""Add reviewed cross-source links without changing raw observations.

Approved nutrient identities and food relationships are queryable beside
the immutable source tables. Downgrade removes only these auxiliary objects.
"""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_NOT_EQUIVALENT = (
    "Carbohydrate, vitamin A RE versus RAE, folate forms, vitamin E forms, "
    "and energy calculation methods are not the same component and are not linked."
)

_VERIFIED_NUTRIENTS = (
    ("水分", "g", "1051", "Water"),
    ("鈣", "mg", "1087", "Calcium"),
    ("鐵", "mg", "1089", "Iron"),
    ("鎂", "mg", "1090", "Mg"),
    ("磷", "mg", "1091", "P"),
    ("鉀", "mg", "1092", "K"),
    ("鈉", "mg", "1093", "Na"),
    ("鋅", "mg", "1095", "Zn"),
    ("銅", "mg", "1098", "Cu"),
    ("錳", "mg", "1101", "Mn"),
    ("膽固醇", "mg", "1253", "cholesterol"),
)

_NUTRIENT_INSERT = """
INSERT INTO public.reviewed_nutrient_links (
    source_nutrient_code,
    canonical_code,
    canonical_label,
    expected_unit,
    evidence
) VALUES (%s, %s, %s, %s, %s)
"""

_FOOD_INSERT = """
INSERT INTO public.reviewed_food_links (
    left_source,
    left_key,
    right_source,
    right_key,
    relationship,
    evidence
) VALUES (%s, %s, %s, %s, %s, %s)
"""

_FOOD_LINKS = (
    (
        "sr",
        "168462",
        "tfda",
        "E5000101",
        "related_raw_spinach",
        "TFDA E5000101 native description confirms raw spinach with the root "
        "removed. USDA SR Legacy 168462 is raw spinach from a different region. "
        "related_raw_spinach is a reviewed relationship only; do not equate "
        "these foods or average their nutrient values.",
    ),
    (
        "sr",
        "168878",
        "tfda",
        "A0550601",
        "related_cooked_rice",
        "USDA SR Legacy 168878 is enriched long-grain rice, cooked. "
        "TFDA A0550601 is rice cooked in a rice cooker. "
        "related_cooked_rice is a reviewed relationship only; do not equate "
        "these foods or average their nutrient values.",
    ),
)

def _nutrient_rows() -> list[tuple[str, str, str, str, str]]:
    rows: list[tuple[str, str, str, str, str]] = []
    for name, unit, usda_id, label in _VERIFIED_NUTRIENTS:
        tw_code = f"tw:{name}:{unit}"
        usda_code = f"usda:{usda_id}"
        evidence = (
            f"{tw_code} and {usda_code} ({label}) are the same chemical "
            f"component in the official TW and USDA dictionaries, with matching "
            f"unit {unit} compared case-insensitively. No amount is converted "
            f"or copied. {_NOT_EQUIVALENT}"
        )
        rows.append((tw_code, usda_code, label, unit, evidence))
        rows.append((usda_code, usda_code, label, unit, evidence))
    return rows

def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE public.reviewed_nutrient_links (
            source_nutrient_code text PRIMARY KEY,
            canonical_code text NOT NULL,
            canonical_label text,
            expected_unit text,
            evidence text
        )
        """
    )
    op.execute(
        """
        CREATE INDEX reviewed_nutrient_links_canonical_code_idx
            ON public.reviewed_nutrient_links (canonical_code)
        """
    )
    op.execute(
        """
        CREATE TABLE public.reviewed_food_links (
            left_source text NOT NULL,
            left_key text NOT NULL,
            right_source text NOT NULL,
            right_key text NOT NULL,
            relationship text NOT NULL,
            evidence text,
            CONSTRAINT reviewed_food_links_endpoints_key UNIQUE (
                left_source,
                left_key,
                right_source,
                right_key
            )
        )
        """
    )
    op.execute(
        """
        CREATE INDEX reviewed_food_links_right_end_idx
            ON public.reviewed_food_links (right_source, right_key)
        """
    )
    raw_connection = op.get_bind().connection.driver_connection
    with raw_connection.cursor() as cursor:
        cursor.executemany(_NUTRIENT_INSERT, _nutrient_rows())
        cursor.executemany(_FOOD_INSERT, _FOOD_LINKS)
    op.execute(
        """
        CREATE VIEW public.canonical_current_nutrients AS
        SELECT
            current_nutrients.*,
            COALESCE(
                reviewed_nutrient_links.canonical_code,
                current_nutrients.nutrient_code
            ) AS canonical_code,
            COALESCE(
                reviewed_nutrient_links.canonical_label,
                nutrients.name
            ) AS canonical_label
        FROM public.current_nutrients
        LEFT JOIN public.nutrients
            ON nutrients.code = current_nutrients.nutrient_code
        LEFT JOIN public.reviewed_nutrient_links
            ON reviewed_nutrient_links.source_nutrient_code
                = current_nutrients.nutrient_code
           AND lower(current_nutrients.unit)
                = lower(reviewed_nutrient_links.expected_unit)
        """
    )
    op.execute(
        """
        CREATE VIEW public.current_food_matches AS
        SELECT
            left_food.food_id AS left_food_id,
            left_food.source_code AS left_source,
            left_food.food_key AS left_key,
            right_food.food_id AS right_food_id,
            right_food.source_code AS right_source,
            right_food.food_key AS right_key,
            reviewed_food_links.relationship,
            reviewed_food_links.evidence AS reason
        FROM public.reviewed_food_links
        JOIN public.current_foods AS left_food
            ON left_food.source_code = reviewed_food_links.left_source
           AND left_food.food_key = reviewed_food_links.left_key
        JOIN public.current_foods AS right_food
            ON right_food.source_code = reviewed_food_links.right_source
           AND right_food.food_key = reviewed_food_links.right_key
        """
    )

def downgrade() -> None:
    op.execute("DROP VIEW public.current_food_matches")
    op.execute("DROP VIEW public.canonical_current_nutrients")
    op.execute("DROP TABLE public.reviewed_food_links")
    op.execute("DROP TABLE public.reviewed_nutrient_links")
