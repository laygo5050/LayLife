# 手动记餐联调

## 查询服务

在项目根目录为独立 Python 环境安装 API 依赖。

```powershell
uv pip install --python .venv/Scripts/python.exe -e ".[api,dev]"
```

按[服务器连接说明](server-access.md)启用本机 SSH 隧道。数据库迁移由维护账号执行，API 使用单独的查询账号。在 API 的 PowerShell 窗口加载该账号后启动服务。

```powershell
. .\scripts\Use-LayLifeApi.ps1
.\.venv\Scripts\python.exe -m uvicorn laylife.api:app --host 127.0.0.1 --port 8765
```

其他环境通过进程变量 `API_DATABASE_URL` 提供只读连接。API 只需要 food_aliases、search_food_aliases、foods、active_releases、food_source_records、data_source_versions、data_sources、food_nutrients、current_foods、current_nutrients 及其查询依赖的读取权限。新建数据库须先完成 Alembic 迁移。能量和三大营养素返回 Decimal 字符串，缺失以 JSON null 表示。连接服务后在第二个终端运行：

```powershell
.\.venv\Scripts\python.exe scripts/verify_food_api.py
```

此检查直接读取官方压缩包比对三种食物的原值，并用 150 g 白饭、100 g 生鸡胸肉和 100 g 生西兰花核对汇总。真实数据的接口结果保存在 `reports/phase-two-api.json`。

## iOS 食物查询

0.2.3 的 GitHub 构建默认通过 `https://laygo.cn/laylife` 查询服务器 PostgreSQL。除热量和三大营养素外，还能查询膳食纤维、钠、钾、钙、铁和维生素 C。缺失值按未知处理。设置里可填写其他 HTTPS 地址，清空地址可改用随包食物目录。在线搜索失败时，可在搜索页切换到本机目录。饮食日志保存于设备本地。

正式 API 的容器构建定义位于 `Deploy/Dockerfile`。容器与 PostgreSQL 同用 `app_backend` Docker 网络，应用端口只映射到宿主机的 `127.0.0.1:8765`。已有 TLS 代理只转发 `/laylife/health` 和 `/laylife/v1/foods` 及食物详情，并移除 `/laylife/` 前缀。容器进程从服务器上的环境文件读取专用只读账号。可从手机网络请求 `https://laygo.cn/laylife/health` 检查 HTTPS 入口，再用搜索和详情确认数据库查询。

在 Mac 上用 Xcode 打开 `ios/LayLife.xcodeproj`，选择共享的 LayLife scheme 和 iOS 17 或更高版本的模拟器。联调同机 API 时，可以在模拟器设置里手动填入 `http://127.0.0.1:8765`。真机运行需要 Apple 开发签名。搜索食物并输入可食部分克重，即可在所选日期查看汇总。

更新随包目录时，在项目根目录运行以下命令。生成器校验三个官方原始压缩包的 SHA-256，并把来源、版本和官方链接写入每条记录。

```powershell
.\.venv\Scripts\python.exe -m laylife download
.\.venv\Scripts\python.exe scripts/build_food_catalog.py
```

核心数据模型使用独立 Swift 包。先保存真实 API 核对报告，再从项目根目录运行模型测试。

```bash
LAYLIFE_API_VERIFICATION_REPORT="$PWD/reports/phase-two-api.json" swift test --package-path ios
```

验收记录见[第二阶段验收](../reports/phase-two-acceptance.md)。
