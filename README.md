# LayLife 数据层（阶段 1）

在源码检出根目录操作。本阶段交付 PostgreSQL `public` 中的官方食物数据、导入、检索命令和核对报告。条数、覆盖和差异只引用当次报告，不在本文写死，也不在本文声明测试结果。

## 布局

- `laylife/`：包。`sources`、`parse`、`searchnames`、`loader`、`cli`
- `data/raw/`：当前原始归档。文件名以该目录中的实际文件为准
- `data/index/`：检索索引，含 `foundation-zh.tsv`
- `docs/server-access.md`：具体部署与外部账户
- `docs/data-dictionary.md`：字段与视图
- `docs/research-verified.md`：已核对的研究记录
- `docs/tfda-source.md`：台湾食物成分来源
- `scripts/verify_official_values.py`、`scripts/verify_usda.sql`、`scripts/verify_tfda_values.py`
- `reports/`：报告输出。验收记录为 `reports/acceptance.md`

## 安装

Windows，在检出根目录：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

PowerShell 里 extras 要加引号，即 `pip install -e .[dev]`。若激活脚本被执行策略拦住，仅当前窗口执行 `Set-ExecutionPolicy -Scope Process Bypass` 后再激活。

已安装 uv 时可选：`uv venv`，然后 `uv pip install -e ".[dev]"`。

## 数据库账户

账户由外部环境发放，不写入仓库。部署以 [docs/server-access.md](docs/server-access.md) 为准。

- `DATABASE_URL`：`laylife` 使用的库
- `TEST_DATABASE_URL`：pytest 使用的独立库

两个值只放在进程环境中。源码、仓库文件和命令输出都不包含它们，连接串不要打印。

```powershell
$env:DATABASE_URL = "<连接串>"
$env:TEST_DATABASE_URL = "<测试库连接串>"
```

## 迁移、下载、导入

```powershell
python -m laylife migrate
python -m laylife sources
python -m laylife download sr
python -m laylife download foundation
python -m laylife download tfda
python -m laylife import sr
python -m laylife import foundation
python -m laylife import tfda
```

`download` 使用本地缓存、流式传输和重试，并做 SHA-256 与 ZIP 完整性校验。每次 `import` 再独立核哈希。

## 检索、明细、质量与报告

`laylife` 与 `python -m laylife` 相同。

```powershell
laylife search 米饭 --limit 5
laylife search 西紅柿 --limit 5
laylife search tudou --limit 5
laylife detail tfda A0550601
laylife provenance tfda A0550601
laylife detail sr 168878
laylife provenance sr 168878
laylife quality
laylife coverage
laylife report --output reports/database.json
```

数量与覆盖读 `reports/database.json`。验收结论读 [reports/acceptance.md](reports/acceptance.md)。

## 测试与官方值核对

先按连接说明配置正式库及测试库的环境变量。若测试库刚创建，在独立 PowerShell 窗口将 `DATABASE_URL` 指向 `TEST_DATABASE_URL`，运行 `python -m laylife migrate`。原档对账应在 `DATABASE_URL` 指向已导入数据的正式库的窗口运行。

```powershell
python -m pytest
python scripts/verify_official_values.py scripts/verify_usda.sql --output reports/usda-reconciliation.json
python scripts/verify_tfda_values.py --output reports/tfda-reconciliation.json
```

核对结果读 `reports/usda-reconciliation.json` 和 `reports/tfda-reconciliation.json`。

## 更新、发布、重试、回滚

`laylife update` 下载清单里已经钉住的版本。

改清单之前，操作者核对官方发布、版本、许可和哈希。版本以清单为准。

1. 将不可变归档及其 sha256 钉进清单。
2. 在独立数据库上导入并完成核对。
3. 完整校验通过后发布，事务更新该来源的 `active_releases`。
4. 传输或导入失败时重试。校验失败则事务不提交，原发布保持不变。
5. 失败回滚由数据库事务完成。历史版本可以继续查阅，重跑旧版保留当前生效版本。

同一版本且哈希相同：跳过。同一版本且哈希不同：拒绝。一个发布批次内的官方食物行和营养行不可变。同一来源跨版本用 `food_key` 关联。`sr`、`foundation`、`tfda` 相互独立。

已导入版本用 `laylife versions` 查看。

## 活动快照、历史、地区、名称、零与未知

- 活动：每个来源在 `active_releases` 中只有一个当前版本。`current_foods`、`current_nutrients` 只含该版本，并带上 `foods.source_code`、`foods.food_key`。
- 历史：`data_source_versions` 以及带 `version_id` 的食物、营养、份量和别名保留已导入批次。
- 地区：来源按机构和地区分开。食物只按原始身份或显式审核关系关联，不按译名合并。
- 名称：模型或索引生成的中文名、拼音和同义词只写入别名，只用于检索。官方身份是 `food_key` 与原始字段。翻译不改变官方记录身份。`data/index/foundation-zh.tsv` 与审定抽样键同样只服务检索。
- 零与未知：`value_status` 与 `method` 分列。`amount` 只存可定量数值。未决的零和未知保留 `raw_value`，`amount` 为空。可定量数值的 `basis` 为 `per_100g_edible`。比例、比重等用各自的基准。

## 代码接口

数据表、字段和查询示例见[数据字典](docs/data-dictionary.md)。解析器和导入器的接口见[实现约定](docs/implementation-contract.md)。

## iOS 手动记餐

iOS 项目和只读 API 的启动、驱动数据及测试见[联调说明](docs/phase-two-development.md)。

GitHub Actions 构建、未签名 IPA 下载及校验方法见[构建说明](BUILD.md)。
