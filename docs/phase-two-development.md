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

## iOS 连接地址

本地同机模拟器可用 `http://127.0.0.1:8765`。在 Mac 上使用模拟器而 API 在 Windows 上时，可以转发 Windows 服务到 Mac 的回环地址，或使用受控环境中提供的 HTTPS 服务地址。设备内的饮食日志只保存于本地。

在 Mac 上用 Xcode 打开 `ios/LayLife.xcodeproj`，选择共享的 LayLife scheme 和 iOS 17 或更高版本的模拟器。点击运行，在页面设置中填入实际服务地址。真机运行需要本机 Apple 开发签名。搜索食物并输入可食部分克重，即可在所选日期查看汇总。

核心数据模型使用独立 Swift 包。先保存真实 API 核对报告，再从项目根目录运行模型测试。

```bash
LAYLIFE_API_VERIFICATION_REPORT="$PWD/reports/phase-two-api.json" swift test --package-path ios
```

验收记录见[第二阶段验收](../reports/phase-two-acceptance.md)。
