# 数据字典

PostgreSQL `public` 中的规范化食物成分数据。当前读数走 `active_releases` 指向的那一版；历史版按 `version_id` 原样保留。官方食物行与营养行在所属发布内不改写。跨版本用同一来源的 `food_key` 对齐；不同 `source_code` 互不合并。切换当前发布在同一事务内完成写入与校验，失败则原 `active_releases` 不变。本文不记载行数、散列原文或测试结果；散列以 `data_source_versions.sha256` 与当次导入校验为准。

## 来源与发布

`data_sources.code` 是数据集主键。当前固定来源为 `sr`、`foundation`、`tfda`。`institution` 只是机关属性。`sr` 与 `foundation` 的机关都是 U.S. Department of Agriculture，仍是两条来源；食物、营养和当前发布都按 `code` 关联。

| code | 固定包身份 | institution | title | region |
|---|---|---|---|---|
| `sr` | version `2018-04`，`FoodData_Central_sr_legacy_food_csv_2018-04.zip` | U.S. Department of Agriculture | FoodData Central SR Legacy | US |
| `foundation` | version `2026-10-29`，`FoodData_Central_foundation_food_json_2026-10-29.zip` | U.S. Department of Agriculture | FoodData Central Foundation Foods | US |
| `tfda` | version `2026-12-04`，`TFDA_8543_2026-12-04.zip` | 衛生福利部食品藥物管理署 | 食品營養成分資料庫 | TW |

`tfda` 的 `version` 是本地快照日期。`license`、`homepage` 与下载 URL 写在来源行和版本行上，不代替授权页原文。

`data_source_versions` 一行是一个不可变发布：`official_url`、`sha256`、`archive_name`、`imported_at`。唯一键是 `(source_code, version)`。同一版本、同一 SHA-256 再导入则跳过，不复制行，也不改当前指针。同一版本、不同 SHA-256 拒绝。`(source_code, id)` 同时唯一，因此 `active_releases` 不能把 A 来源的 `version_id` 挂到 B 来源。

`active_releases` 每个 `source_code` 一行，指向当前 `version_id`。更旧的版本可以入库，但不能把已生效的指针拨回去。`current_foods`、`current_nutrients`、`food_categories`、`food_processing_states`、`canonical_current_nutrients`、`current_food_matches` 都只反映当前指针。读历史时显式连接 `food_source_records` 或 `food_nutrients` 的 `version_id`。

## 食物身份与快照

`foods` 是稳定身份：`(source_code, food_key)` → `id`。食物只按这组身份，或按 `reviewed_food_links` 的显式关系关联。名称、别名、分类相同都不构成同一食物。

`food_source_records` 是该身份在一个 `version_id` 上的快照，主键 `(version_id, food_id)`。`content_hash` 覆盖食物字段、营养行和份量，供版本间判断新增、修改、退出。别名不进入该散列。

代表键：

- FDC（`sr` 与 `foundation`）的 `food_key` 是 `fdc_id` / `fdcId` 的十进制文本，例如 `168462`、`168878`。SR 的 `NDB_number` 留在 `raw`，不是 `food_key`。
- TFDA 的 `food_key` 是 `整合編號` 文本，例如 `E5000101`、`A0550601`。

## 营养素定义与来源映射

`nutrients` 是成分定义：`code`、`name`、`unit`。USDA 两个数据集共用官方营养素 ID，写成 `usda:1003` 这种 `usda:` 加 ID。台湾每个「分析项 + 原始单位」单独一条，写成 `tw:分析项:原始单位`，例如 `tw:水分:g`。维生素 A 的 RE 与 RAE、叶酸形态、维生素 E 形态、能量的不同计算，各自保持独立 `code`。

`nutrient_mappings` 把某一发布里的 `source_nutrient_key` 映到 `nutrient_code`，并保留 `source_name`、`source_unit`。主键是 `(version_id, source_nutrient_key)`。定义表跨版本复用；映射表属于该发布。USDA 的 `source_nutrient_key` 是营养素 ID 文本；观测上的 `nutrient_code` 才带 `usda:` 前缀。TFDA 的 `source_nutrient_key` 与 `nutrient_code` 同为 `tw:分析项:原始单位`。

## 观测行

`food_nutrients` 主键是 `(version_id, food_id, row_key)`。`row_key` 只在该来源、该食物、该发布内唯一，不能跨来源或跨食物拿来对齐。

- FDC：`row_key` 是食物营养行自己的来源 id，不是营养素 ID。
- TFDA：`row_key` 为 `分析项|原始单位`（竖线）。

`amount` 只存可定量数值，单位在 `unit`。`raw_value` 与 `raw_unit` 保留来源格子。`raw` 保留来源元数据（FDC 的 `min`、`max`、`median`、`data_points`、脚注、推导说明等；TFDA 的整行，含未换算的每单位含量列）。`value_status` 与 `method` 分列：状态描述数值含义，方法只记录来源给出的推导或计算标记。USDA 的 `method` 是官方推导说明原文；TFDA 仅对分析项 `熱量`、`修正熱量`（含括号后缀）把 `method` 标为 `calculated`，其余已解析数值的 `method` 为 `source_reported`，来源所印的 0 则为 `unknown`。

数值型含量的 `basis` 为 `per_100g_edible`，含义是每 100 g 可食部。下列基准独立，不换算进每 100 g：

| basis | 含义 |
|---|---|
| `per_100g_edible` | 每 100 g 可食部标量 |
| `specific_gravity` | 比重。USDA 名称或单位为 specific gravity、`sp gr`、`sp. gr.`、`spgr` 等 |
| `ratio` | 无量纲比值 |
| `percent` | 百分数 |
| `ph` | pH |
| `per_100ml` | 每 100 mL 或按 mL |

TFDA 在含量单位为空，且分析项压缩后含 `P/M/S`，或为 `P/S`、`P/S比`、`P/S比值` 时，`basis` 为 `ratio`。该格不是十进制标量：`amount` 为空，`value_status` 为 `non_scalar`。比重不使用这个比值基准。

## 零、空、痕量、检出限与定量限

没有观测行表示该发布未给出该格。有观测行而 `amount` 为空表示未形成可定量数值。二者都不是数值 0。

| 情形 | amount | value_status | 操作 |
|---|---|---|---|
| 来源格空白 | NULL | USDA `not_reported`；TFDA `missing` | 不补 0 |
| 有原文但不是数 | NULL | USDA `not_quantitative`；TFDA `non_scalar` | 原文留在 `raw_value` |
| 正数有限值 | 该数值 | USDA `quantitative`；TFDA `reported` | 可进入每 100 g 标量 |
| SR 声明的数值 0，且无检出/定量/痕量标记 | 0 | `quantitative` | 来源声明的 0 |
| 推导或脚注写明 inherently zero、known to be zero、true zero、quantified zero 或 measured as zero | 0 | `quantitative` | 来源把 0 说死 |
| Foundation 的数值 0，没有上述措辞，也没有 LOQ/LOD/痕量标记 | NULL | `reported_zero_unresolved` | 未决零。`raw_value` 保留字面 0；`raw` 里的 min、max、median、data points 仍是来源统计，不用它们回填 `amount`，也不取中点 |
| TFDA 整格就是十进制 0（含 `0.00`） | 0 | `reported_zero` | 来源印了 0。`method` 不是测定声明 |
| 痕量（trace、TR，或相应推导码） | NULL | `trace` | 定性痕量 |
| 低于检出限（LOD、ND、BLD，或 limit of detection、below detection、not detected） | NULL | `below_detection_limit` | 未检出 |
| 低于定量限（LOQ、BLQ、BQL，或 limit of quantification、below quantification） | NULL | `below_quantification_limit` | 未定量 |

非零有限数值保持定量；旁边文字提到限值也不改写该数值。检出限、定量限和痕量标记作用于 0、空白和非数字结果。低于检出限与低于定量限是两种状态。未决零、痕量、两种「低于」的 `amount` 都为空。

## 高风险单位

比较和摄入都带着 `unit` 与 `basis`，不按名称合并。

- 质量是 `g`、`mg`、`µg`。TFDA 规范化微克可能写成 `ug`。µ、μ 与 `ug` 都是微克量级，不是毫克。
- `kcal` 与 `kJ` 分列。导入不换算。
- `IU` 与 TFDA 的 `I.U.` 不是质量。不与 `µg` 相加。
- `%`、`ratio`、`specific_gravity`、`ph`、`per_100ml` 不是每 100 g 质量。
- 定义单位、`nutrient_mappings.source_unit`、`food_nutrients.unit`、`raw_unit` 可以不同。USDA 把 `ug`/`mcg` 收到观测 `unit` 的 `µg`，`raw_unit` 仍是原文。审核连接用观测 `unit`，并且只在 `lower(unit)` 等于 `expected_unit` 时成立。

`laylife.units` 的换算不回写 `food_nutrients`。

## 份量与每 100 g 可食部

`food_portions` 主键 `(version_id, food_id, portion_key)`。`grams` 的单位是 g。FDC 的 `portion_key` 是份量行 id；没有 id 时用 `seq:` 加序号。`grams` 来自 `gram_weight`，解析不了则为 NULL。TFDA 只在整格明确为正数克重时产生份量；空白和 `0克` 不产生份量行。每单位含量三列留在 `raw`，不换成每 100 g，也不当成份量。

`edible_fraction` 是无量纲可食部比例，约束为 NULL 或 0 到 1。TFDA 仅在废弃率是 0 到 100 的数时写入 `(100 - 废弃率) / 100`。空、文字、负数、大于 100 则为 NULL。USDA 写入 NULL。可食比例不回乘 `amount`。

膳食摄入只数同时满足的观测：`amount` 非空，`basis = 'per_100g_edible'`，单位是质量或能量标量（`g`、`mg`、`µg`、`ug`、`kcal`、`kJ`）。份量克数只用于把这类每 100 g 标量换到一份，结果不写回表。比重、P/M/S 与其他比值、百分数、pH、每 100 mL、IU 不进入该合计。

## 别名、分类、加工状态

`food_aliases` 主键 `(version_id, food_id, alias, kind)`。`kind` 为 `original`、`en`、`zh`、`zh-Hant`、`pinyin`、`synonym`。别名只用于检索。中文名和别名不改变 `food_key`。Foundation 中文只在 `data/index/foundation-zh.tsv` 里 `fdc_id` 与英文来源名同时命中时采用。

`food_categories` 是当前快照里非空 `category` 的去重：`source_code`、`category`。`food_processing_states` 同样给出非空 `state`。它们是当前用词列表，不是受控词表。USDA 的 `state` 只从描述里的 raw、cooked 得出；uncooked 不算 cooked，dehydrated 不算 raw，冲突则 `state` 为空。TFDA 的 `state` 来自样品状态。

## 导入任务与质量问题

`import_tasks`：`id`、`source_code`、`version`、`status`、`message`、`created_at`、`added`、`modified`、`retired`。`status` 从 `started` 到 `ok`、`skipped` 或 `failed`。这条记账在数据事务之外，失败任务可以留下 `failed`，同时库内仍是原来的当前发布。`added`、`modified`、`retired` 是相对当时当前版、按 `food_key` 与 `content_hash` 计的食物数，不是营养行数。尚无当前版时，`added` 为本次食物数，修改和退出为 0。

`data_quality_issues`：`version_id`、`food_id`、`row_key`、`issue`、`detail`。`detail` 截断到 240 字符。`issue` 为 `negative`、`missing_basis`、`missing_unit`、`nonquantified`、`unknown`、`suspicious_g_per_100g`（每 100 g 超过 100 g）、`implausible_kcal`（每 100 g 超过 1000 kcal）。比值、比重、密度一类基准不要求补 `basis` 或 `unit`。问题行不改 `amount`，也不阻塞「更旧版本不得回退」这条规则；事务若整体失败，新版本与指针一起回滚。

## 审核链接

`reviewed_nutrient_links` 不复制含量。主键 `source_nutrient_code`。两边都映到 USDA 代码，且 `expected_unit` 与观测 `unit` 在小写比较下一致时，`canonical_current_nutrients` 才采用 `canonical_code` 与 `canonical_label`；否则沿用该行自己的 `nutrient_code` 与 `nutrients.name`。不换算、不抄数值。

已审核的是同一官方成分、同一单位。水分与下列元素是选定集合；胆固醇一并在表中，但它不是矿物质。标签用库内原文。

| 成分 | 单位 | 台湾 code | USDA code | canonical_label |
|---|---|---|---|---|
| 水 | g | `tw:水分:g` | `usda:1051` | Water |
| 钙 Ca | mg | `tw:鈣:mg` | `usda:1087` | Calcium |
| 铁 Fe | mg | `tw:鐵:mg` | `usda:1089` | Iron |
| 镁 Mg | mg | `tw:鎂:mg` | `usda:1090` | Mg |
| 磷 P | mg | `tw:磷:mg` | `usda:1091` | P |
| 钾 K | mg | `tw:鉀:mg` | `usda:1092` | K |
| 钠 Na | mg | `tw:鈉:mg` | `usda:1093` | Na |
| 锌 Zn | mg | `tw:鋅:mg` | `usda:1095` | Zn |
| 铜 Cu | mg | `tw:銅:mg` | `usda:1098` | Cu |
| 锰 Mn | mg | `tw:錳:mg` | `usda:1101` | Mn |
| 胆固醇 | mg | `tw:膽固醇:mg` | `usda:1253` | cholesterol |

碳水化合物、维生素 A 的 RE 与 RAE、叶酸形态、维生素 E 形态、能量计算方法未链接。

`reviewed_food_links` 唯一键是两端 `(left_source, left_key, right_source, right_key)`。`current_food_matches` 只在两端都处于当前发布时出现，`evidence` 对外列名为 `reason`。已审核关系：

| 左 | 右 | relationship |
|---|---|---|
| `sr` `168462` | `tfda` `E5000101` | `related_raw_spinach` |
| `sr` `168878` | `tfda` `A0550601` | `related_cooked_rice` |

关系只说明可对照。两端食物不相等，矿物质与水分逐行并列，不做平均。

## 覆盖率

三类分开计，未观测不写成 0。

- **defined**：`nutrients` 里有该 `code`。
- **observed**：当前发布存在该 `nutrient_code` 的 `food_nutrients` 行，不论 `value_status`，不论 `amount` 是否为空。
- **quantifiable**：observed，且 `amount` 非空，且 `basis = 'per_100g_edible'`，且单位是 `g`、`mg`、`µg`、`ug`、`kcal`、`kJ`。

膳食摄入的分子只用 quantifiable。比值、比重和其他非每 100 g 基准即使 `amount` 非空也不计入。`defined` 的分母是定义数；食物覆盖的分母是当前食物数。不要把「无观测」和「定量为 0」放进同一个计数。

## 只读查询

当前来源与发布身份：

```sql
SELECT
    ds.code,
    ds.institution,
    ds.title,
    ds.region,
    ds.license,
    ds.homepage,
    v.id AS version_id,
    v.version,
    v.official_url,
    v.sha256,
    v.archive_name,
    v.imported_at,
    f.food_key,
    r.name_original,
    r.content_hash
FROM public.active_releases AS ar
JOIN public.data_sources AS ds ON ds.code = ar.source_code
JOIN public.data_source_versions AS v ON v.id = ar.version_id
JOIN public.foods AS f ON f.source_code = ar.source_code
JOIN public.food_source_records AS r
    ON r.version_id = v.id AND r.food_id = f.id
WHERE ar.source_code = 'sr'
  AND f.food_key = '168462';
```

已审核食物的水分与矿物质，左右并列，不聚合：

```sql
SELECT
    m.relationship,
    m.left_source,
    m.left_key,
    l.row_key AS left_row_key,
    l.canonical_code,
    l.canonical_label,
    l.amount AS left_amount,
    l.unit AS left_unit,
    l.value_status AS left_value_status,
    l.basis AS left_basis,
    m.right_source,
    m.right_key,
    r.row_key AS right_row_key,
    r.amount AS right_amount,
    r.unit AS right_unit,
    r.value_status AS right_value_status,
    r.basis AS right_basis
FROM public.current_food_matches AS m
JOIN public.canonical_current_nutrients AS l
    ON l.source_code = m.left_source
   AND l.food_key = m.left_key
   AND l.basis = 'per_100g_edible'
   AND l.canonical_code IN (
       'usda:1051', 'usda:1087', 'usda:1089', 'usda:1090', 'usda:1091',
       'usda:1092', 'usda:1093', 'usda:1095', 'usda:1098', 'usda:1101'
   )
JOIN public.canonical_current_nutrients AS r
    ON r.source_code = m.right_source
   AND r.food_key = m.right_key
   AND r.canonical_code = l.canonical_code
   AND r.basis = 'per_100g_edible'
   AND lower(r.unit) = lower(l.unit);
```

同一 `canonical_code` 若有多条 `row_key`，结果保持多行。版本史：

```sql
SELECT
    v.source_code,
    v.id AS version_id,
    v.version,
    v.sha256,
    v.archive_name,
    v.official_url,
    v.imported_at,
    (ar.version_id = v.id) AS is_active
FROM public.data_source_versions AS v
LEFT JOIN public.active_releases AS ar
    ON ar.source_code = v.source_code
   AND ar.version_id = v.id
ORDER BY v.source_code, v.id;
```

```sql
SELECT
    v.id AS version_id,
    v.version,
    v.sha256,
    (ar.version_id = v.id) AS is_active,
    r.name_original,
    r.name_zh,
    r.category,
    r.state,
    r.edible_fraction,
    r.content_hash
FROM public.foods AS f
JOIN public.food_source_records AS r ON r.food_id = f.id
JOIN public.data_source_versions AS v ON v.id = r.version_id
LEFT JOIN public.active_releases AS ar
    ON ar.source_code = f.source_code
   AND ar.version_id = v.id
WHERE f.source_code = 'tfda'
  AND f.food_key = 'E5000101'
ORDER BY v.id;
```

空值与状态计数（结果取决于库内当前发布，本文不预填数字）：

```sql
SELECT
    source_code,
    value_status,
    basis,
    count(*) AS rows,
    count(*) FILTER (WHERE amount IS NULL) AS amount_null,
    count(*) FILTER (WHERE amount = 0) AS amount_zero,
    count(*) FILTER (
        WHERE raw_value IS NULL OR btrim(raw_value) = ''
    ) AS raw_blank
FROM public.current_nutrients
GROUP BY source_code, value_status, basis
ORDER BY source_code, value_status, basis;
```

## 字段

数值字段的单位写在「单位」列。文本与标识无物理单位。

### data_sources

| 字段 | 单位或类型 |
|---|---|
| code | 文本，主键。`sr`、`foundation`、`tfda` |
| institution | 文本 |
| title | 文本 |
| region | 文本 |
| license | 文本 |
| homepage | 文本 |

### data_source_versions

| 字段 | 单位或类型 |
|---|---|
| id | bigint |
| source_code | 文本，引用 `data_sources.code` |
| version | 文本 |
| official_url | 文本 |
| sha256 | 文本，档案 SHA-256 |
| archive_name | 文本 |
| imported_at | timestamptz |

### active_releases

| 字段 | 单位或类型 |
|---|---|
| source_code | 文本，主键 |
| version_id | bigint，且必须属于该 `source_code` |

### foods

| 字段 | 单位或类型 |
|---|---|
| id | bigint |
| source_code | 文本 |
| food_key | 文本。与 `source_code` 唯一 |

### food_source_records

| 字段 | 单位或类型 |
|---|---|
| version_id | bigint |
| food_id | bigint |
| name_original | 文本 |
| name_zh | 文本 |
| name_en | 文本 |
| category | 文本 |
| state | 文本 |
| description | 文本 |
| edible_fraction | 无量纲，0–1，或 NULL |
| raw | jsonb |
| content_hash | 文本 |

### nutrients

| 字段 | 单位或类型 |
|---|---|
| code | 文本，主键 |
| name | 文本 |
| unit | 该定义的单位文本，如 `g`、`mg`、`µg`、`kcal`、`kJ`、`IU` |

### nutrient_mappings

| 字段 | 单位或类型 |
|---|---|
| version_id | bigint |
| source_nutrient_key | 文本 |
| nutrient_code | 文本，可空 |
| source_name | 文本 |
| source_unit | 来源单位原文 |

### food_nutrients

| 字段 | 单位或类型 |
|---|---|
| version_id | bigint |
| food_id | bigint |
| row_key | 文本 |
| source_nutrient_key | 文本 |
| nutrient_code | 文本 |
| raw_value | 文本 |
| raw_unit | 文本 |
| amount | numeric。配合 `unit`；只在可定量时有值 |
| unit | 文本 |
| value_status | 文本 |
| method | 文本 |
| basis | 文本 |
| raw | jsonb |

### food_portions

| 字段 | 单位或类型 |
|---|---|
| version_id | bigint |
| food_id | bigint |
| portion_key | 文本 |
| label | 文本 |
| grams | g，或 NULL |
| raw | jsonb |

### food_aliases

| 字段 | 单位或类型 |
|---|---|
| version_id | bigint |
| food_id | bigint |
| alias | 文本 |
| kind | `original`、`en`、`zh`、`zh-Hant`、`pinyin`、`synonym` |

### import_tasks

| 字段 | 单位或类型 |
|---|---|
| id | bigint |
| source_code | 文本 |
| version | 文本 |
| status | `started`、`ok`、`skipped`、`failed` |
| message | 文本 |
| created_at | timestamptz |
| added | 食物个数 |
| modified | 食物个数 |
| retired | 食物个数 |

### data_quality_issues

| 字段 | 单位或类型 |
|---|---|
| version_id | bigint |
| food_id | bigint，可空 |
| row_key | 文本 |
| issue | 文本 |
| detail | 文本 |

### reviewed_nutrient_links

| 字段 | 单位或类型 |
|---|---|
| source_nutrient_code | 文本，主键 |
| canonical_code | 文本 |
| canonical_label | 文本 |
| expected_unit | 文本，如 `g`、`mg` |
| evidence | 文本 |

### reviewed_food_links

| 字段 | 单位或类型 |
|---|---|
| left_source | 文本 |
| left_key | 文本，`food_key` |
| right_source | 文本 |
| right_key | 文本，`food_key` |
| relationship | 文本 |
| evidence | 文本 |

### 视图

`current_foods`：`food_source_records` 的全部列，加 `source_code`、`food_key`。

`current_nutrients`：`food_nutrients` 的全部列，加 `source_code`、`food_key`。

`food_categories`：`source_code`、`category`。

`food_processing_states`：`source_code`、`state`。

`canonical_current_nutrients`：`current_nutrients` 的全部列，加 `canonical_code`、`canonical_label`。

`current_food_matches`：`left_food_id`、`left_source`、`left_key`、`right_food_id`、`right_source`、`right_key`、`relationship`、`reason`。

### 导入前的记录字段

解析结果在入库前使用这些键。`foods`：`food_key`、`name_original`、`name_zh`、`name_en`、`category`、`state`、`description`、`edible_fraction`、`raw`。`nutrients`：`source_nutrient_key`、`nutrient_code`、`name`、`unit`、`source_name`、`source_unit`。`observations`：`food_key`、`row_key`、`source_nutrient_key`、`nutrient_code`、`raw_value`、`raw_unit`、`amount`、`unit`、`value_status`、`method`、`basis`、`raw`。`portions`：`food_key`、`portion_key`、`label`、`grams`、`raw`。`aliases`：`food_key`、`alias`、`kind`。
