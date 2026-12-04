"""Add curated Chinese search aliases without changing official records.

Verified colloquial names stay in an auxiliary table. Search reads them only
when the current food's original name matches exactly. Downgrade removes
only that view and table.
"""

from __future__ import annotations

from alembic import op

from laylife.searchnames import aliases_for

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_SKIP_KINDS = frozenset({"original", "en"})

# source_code, food_key, expected_original, colloquial synonyms.
# expected_original is compared with current_foods.name_original exactly.
_VERIFIED_ALIASES = (
    ("tfda", "E2600201", "韮菜", ("韭菜",)),
    ("tfda", "E3300104", "包心白菜", ("白菜", "大白菜")),
    ("tfda", "B0700201", "馬鈴薯", ("土豆", "洋芋")),
    ("tfda", "B0400401", "紅肉甘藷", ("红薯", "地瓜", "红肉甘薯")),
    ("tfda", "E6400101", "胡瓜", ("黄瓜",)),
    ("tfda", "E7500101", "甜椒(青皮)", ("青椒", "青甜椒")),
    ("tfda", "E5800402", "青花菜(2021年取樣)", ("西兰花", "西蓝花")),
    ("tfda", "H1150201", "豆漿(無糖)", ("无糖豆浆",)),
    ("tfda", "L01021", "全脂鮮乳平均值", ("全脂牛奶",)),
    (
        "sr",
        "171077",
        "Chicken, broiler or fryers, breast, skinless, boneless, meat only, raw",
        ("鸡胸", "生鸡胸肉"),
    ),
    (
        "sr",
        "169980",
        "Cabbage, chinese (pe-tsai), cooked, boiled, drained, without salt",
        ("水煮大白菜", "熟大白菜"),
    ),
)

_ALIAS_INSERT = """
INSERT INTO public.curated_food_aliases (
    source_code,
    food_key,
    expected_original,
    alias,
    kind
) VALUES (%s, %s, %s, %s, %s)
ON CONFLICT DO NOTHING
"""


def _alias_rows() -> list[tuple[str, str, str, str, str]]:
    rows: list[tuple[str, str, str, str, str]] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    for source_code, food_key, expected_original, synonyms in _VERIFIED_ALIASES:
        generated = aliases_for(food_key, "", "", "", synonyms)
        for item in generated:
            kind = item["kind"]
            if kind in _SKIP_KINDS:
                continue
            alias = item["alias"]
            if not alias:
                continue
            row = (source_code, food_key, expected_original, alias, kind)
            if row in seen:
                continue
            seen.add(row)
            rows.append(row)
    return rows


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE public.curated_food_aliases (
            source_code text NOT NULL,
            food_key text NOT NULL,
            expected_original text NOT NULL,
            alias text NOT NULL,
            kind text NOT NULL,
            CONSTRAINT curated_food_aliases_pkey PRIMARY KEY (
                source_code,
                food_key,
                expected_original,
                alias,
                kind
            )
        )
        """
    )
    raw_connection = op.get_bind().connection.driver_connection
    with raw_connection.cursor() as cursor:
        cursor.executemany(_ALIAS_INSERT, _alias_rows())
    op.execute(
        """
        CREATE VIEW public.search_food_aliases AS
        SELECT
            food_aliases.version_id,
            food_aliases.food_id,
            food_aliases.alias,
            food_aliases.kind,
            false AS curated
        FROM public.food_aliases
        UNION ALL
        SELECT
            current_foods.version_id,
            current_foods.food_id,
            curated_food_aliases.alias,
            curated_food_aliases.kind,
            true AS curated
        FROM public.curated_food_aliases
        JOIN public.current_foods
            ON current_foods.source_code = curated_food_aliases.source_code
           AND current_foods.food_key = curated_food_aliases.food_key
           AND current_foods.name_original = curated_food_aliases.expected_original
        """
    )


def downgrade() -> None:
    op.execute("DROP VIEW public.search_food_aliases")
    op.execute("DROP TABLE public.curated_food_aliases")
