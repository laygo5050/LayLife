# 数据层实现约定

库内用 PostgreSQL 的 public schema。发布批次内所有官方食物和营养行均不可变。跨版本同一来源的 food_key 用于关联；不同来源独立。切换当前生效发布的事务包括完整数据校验，失败不改变原有发布。

## 关系与公开字段

- data_sources(code text PK, institution text, title text, region text, license text, homepage text)
- data_source_versions(id bigint identity PK, source_code FK, version text, official_url text, sha256 text, archive_name text, imported_at timestamptz, UNIQUE(source_code,version))
- active_releases(source_code PK, version_id FK)，每个来源只有一个当前版本。
- foods(id bigint identity PK, source_code FK, food_key text, UNIQUE(source_code,food_key))。食品实体只按原始身份或显式审核关系关联。
- food_source_records(version_id,food_id,name_original,name_zh,name_en,category,state,description,edible_fraction numeric,raw jsonb,content_hash text,PRIMARY KEY(version_id,food_id))。hash 包括营养、份量及原始食物字段，用于更新差异。
- nutrients(code text PK,name text,unit text)。USDA 两个数据集按官方营养素 ID 关联，code 为 usda:1003 等；台湾用 tw:分析项:原始单位 单列。
- nutrient_mappings(version_id,source_nutrient_key,nutrient_code,source_name,source_unit)，主键为版本和来源营养素 key；不同活性当量分开。
- food_nutrients(version_id,food_id,row_key text,source_nutrient_key text,nutrient_code text,raw_value text,raw_unit text,amount numeric,unit text,value_status text,method text,basis text,raw jsonb)，主键 (version_id,food_id,row_key)。amount 只存可定量数值。未决零保留 raw_value，amount 为空。basis 对数值为“per_100g_edible”；比例、比重等采用独立基准。method 和 value_status 分开。
- food_portions(version_id,food_id,portion_key text,label text,grams numeric,raw jsonb)，主键版本、食物与原始份量键。
- food_aliases(version_id,food_id,alias text,kind text)，主键包含四列。kind 包括 original、en、zh、zh-Hant、pinyin、synonym。别名只用于检索。
- import_tasks(id bigint identity PK,source_code,version,status,message,created_at,added int,modified int,retired int)。
- data_quality_issues(version_id,food_id,row_key text,issue text,detail text)，索引 version_id。food_categories、food_processing_states 可由有索引的当前食物记录提供逻辑视图。
- current_foods 视图显示 active_releases 中的 food_source_records 全部列，以及 foods.source_code,foods.food_key；current_nutrients 视图显示 active_releases 中的 food_nutrients 全部列及 foods.source_code,foods.food_key。

## 本地代码接口

- 包名 laylife。laylife.sources.SOURCES 为字典，key 为 sr、foundation、tfda。每个值为字典，至少有 institution,title,region,license,homepage,version,url,filename,sha256。当前原始文件在 data/raw，文件名见实际目录。
- laylife.sources.download(code,raw_dir) -> Path，实现下载缓存、流式重试、SHA-256+ZIP 完整性校验；每次导入也独立验 hash。
- laylife.parse.read_dataset(code,path,index_dir) -> (foods,nutrients,observations,portions,aliases)。五者均可迭代，每条是 dict。foods 字段 food_key,name_original,name_zh,name_en,category,state,description,edible_fraction,raw。nutrients 字段 source_nutrient_key,nutrient_code,name,unit,source_name,source_unit。observations 字段 food_key,row_key,source_nutrient_key,nutrient_code,raw_value,raw_unit,amount,unit,value_status,method,basis,raw。portions 字段 food_key,portion_key,label,grams,raw。aliases 字段 food_key,alias,kind。
- laylife.searchnames.aliases_for(food_key,original,zh,en,synonyms) -> iterable of alias dicts。laylife.searchnames.names_for(code,food_key,original,index_dir) -> (zh or None,list of synonyms)。key 以字符串传递。收录审定抽样键及 data/index/foundation-zh.tsv，翻译绝不改变官方记录身份。
- laylife.loader.import_release(dsn,code,path,*,source=None,index_dir=Path("data/index")) -> dict。source 默认为 SOURCES[code]，测试可传不同版本及测试 zip 的真实 sha256。调用 read_dataset。每次导入统计的 raw 哈希指文件来源。重复导入同一版本、同一哈希跳过，同版本异哈希拒绝。旧版重跑不能使活动版本回退。
- laylife.cli 通过 python -m laylife 提供 sources,download,migrate,import,update,search,detail,provenance,versions,quality,coverage,report。配置读取 DATABASE_URL。测试使用单独 TEST_DATABASE_URL。
- 运行时适配层、中文索引和 CLI 参数及代码以正式验收过的实现为准。验收必须覆盖当前版本过滤、空值、来源原档、回滚和重复导入。
