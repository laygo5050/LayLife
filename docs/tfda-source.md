# 台湾食药署食品营养成分解析

这份说明只覆盖 `adapters/tfda.py`。导入主程序和总命令行不属于这里。后续接入时直接调用 `parse_rows`。

## 来源

| 项 | 值 |
|---|---|
| 机关 | 衛生福利部食品藥物管理署 |
| 数据集 | [data.gov.tw/dataset/8543](https://data.gov.tw/dataset/8543) |
| 授权条款 | [data.gov.tw/license](https://data.gov.tw/license) |
| CSV 下载 | [data.fda.gov.tw/.../20/csv](https://data.fda.gov.tw/data/opendata/export/20/csv) |
| 元数据日期 | 2026-10-05 |
| 本地下载日期 | 2026-12-04 |
| 本地文件 | `data/raw/TFDA_8543_2026-12-04.zip` |
| SHA-256 | `9aeb0cdbefad3f82be9b4089f044c8d0bc087a6b7453ba96832d126ff6ea3aa1` |
| 包内文件 | 仅 `20_2.csv`，UTF-8，带 BOM |
| 行数 | 230,152 |
| 整合编号 | 2,213 |
| 分析项与单位 | 104 对 |

元数据日期是数据集页面上的更新时间。下载日期是取得这份 ZIP 的日期。两个日期都要保留。这份台湾数据不能代替中国大陆食物成分数据的授权。

授权以 [政府资料开放授权条款页面](https://data.gov.tw/license) 的当时文本为准。使用和再散布需要按该页履行署名，并且不要额外添加会挡住他人依同一条款使用的限制。

## 解析结果

`parse_rows(path)` 用标准库 `zipfile` 和 `csv.DictReader` 逐行产出 `TfdaRecord`，数值用 `Decimal`。描述字段按原文字保存，只在判断数值时对副本做 strip。

| 记录字段 | 来源 |
|---|---|
| `source_key` | `整合編號` |
| `food_name` | `樣品名稱` |
| `nutrient_name` | `分析項` |
| `unit` | `含量單位` |
| `original_amount` | `每100克含量` 原文 |
| `parsed_amount` | 可解释的数值，否则 `None` |
| `value_status` | `zero`、`missing`、`quantified`、`trace`、`below-limit`、`unknown` |
| `raw` | 全部 17 列，含 `內容物描述` |
| `preparation` | `內容物描述` |
| `synonyms` | `俗名`，保持繁体 |
| `edible_fraction` | 仅在废弃率是合法百分数时有值 |
| `flags` | 脚注符号，或无法当作含量的原文 |
| `zero_is_reported` | 仅状态为 `zero` 时为真 |

`raw` 同时保留 `每單位含量`、`每單位重`、`每單位重含量`。解析器不把这三列换算成每 100 克，也不把它们当作份量。

营养素名称停留在来源的 `分析項` 原文。这里没有跨数据库的营养素对照，也没有能量或维生素当量换算。

## 含量状态

空白或只有空白字符的 `每100克含量` 是 `missing`。`parsed_amount` 为 `None`。旁边的每单位列即使写着 0，也不填补这个空值。

纯数字 0，包括 `0.00`，状态是 `zero`，`parsed_amount` 为对应的 `Decimal`，`zero_is_reported` 为真。这表示来源印了 0。解析器不把它记成实测为零。

正数是 `quantified`。负数不是含量，状态是 `unknown`，`parsed_amount` 为 `None`。

`Tr`、`trace`、`痕跡`、`痕量`、`微量` 是 `trace`。`N.D.`、`未檢出`、`<0.1`、`低於0.1`，以及检测词和限值写在一起的单元格，是 `below-limit`。破折号、星号、`n/a`、区间和其他无法解释的文字是 `unknown`。这三类的 `parsed_amount` 都是 `None`。

数字后面的 `*`、`#`、`※` 留在 `flags`。全角数字会转成 `parsed_amount`。这两种情况都不是干净标量：`clean_scalar_amount` 只在去掉首尾空白后的整格文本本身就是有限 `Decimal` 时返回数值。摄入计算用 `clean_scalar_amount`。干净的来源 0 会返回该 `Decimal`，同时 `zero_is_reported` 仍为真。

这份 ZIP 的四档实测按同一整格规则计数：空值 65,196，来源所报 0 为 41,828，正数 121,447，非标量 1,681。`--validate` 核对这四档，加上散列、行数、2,213 个整合编号和 104 个（分析项, 单位）对。`status_trace`、`status_below_limit` 和 `status_unknown` 是非标量内部的分类。

## 废弃率与俗名

`廢棄率` 是废弃百分数。只有去掉空白和可选百分号之后，能读成 0 到 100 的普通十进制数时，才计算可食比例 `(100 - 废弃率) / 100`。空值、文字、负数和超过 100 的单元格给出 `None`，不当成 0% 废弃。可食比例不回乘营养数值。

`俗名` 按 `、`，`，`，`,`，`；`，`;`，`/`，`|` 切开。每一段保持原文和繁体，不翻译，不删段内空格。

## 命令行

在仓库根目录：

```text
python adapters/tfda.py
python adapters/tfda.py --validate
python adapters/tfda.py path\to\file.zip
```

默认读取 `data/raw/TFDA_8543_2026-12-04.zip`，并打印：

- `distinct_identities`：非空白 `整合編號` 的个数
- `duplicates`：同一整合编号、分析项、单位重复出现的多余行数
- `missing`：`整合編號` 为空白的行数

空白含量另记为 `missing_amounts`，不计入 `missing`，也不计入 `reported_zeros`。同一整合编号若食物名称、俗名、英文名、内容物描述、废弃率或分类不一致，记入 `conflicting_identities`，解析器仍逐行原样输出。

`--validate` 再与上面的官方合同比对。不一致时退出码为 1。文件打不开或不是单一的 `20_2.csv` 时退出码为 2。

## 测试

```text
python -m pytest tests/test_tfda_parser.py
```

夹具是手工行，不预填官方营养值。官方 ZIP 存在时，合同测试会核对散列和上述计数，并确认验收样本编号 `A0550601`、`R4700901`、`R4701201`、`R5000101`、`E5000101` 能被读出。
