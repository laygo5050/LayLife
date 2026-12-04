# 在 GitHub 构建 LayLife

将 LayLife 源码提交到你的 GitHub 仓库，默认分支使用 `main`。推送到 `main` 或向 `main` 提交拉取请求时会触发 **LayLife iOS CI**。工作流进入默认分支后，也可以从 **Actions → LayLife iOS CI → Run workflow** 手动执行。提交时保留 `ios/`、`Build/`、`.github/workflows/` 和 `reports/phase-two-api.json`。

构建使用 GitHub 的 `macos-15-intel` runner 和仓库里的 `ios/LayLife.xcodeproj`。它会运行 Swift 包测试，编译并启动模拟器 App，然后编译 Release 设备版本并检查随包食物目录。GitHub runner 使用仓库中的验收数据快照和食物目录，无需访问营养数据库。

运行结束后在 **Artifacts** 下载：

| 产物 | 内容 |
|---|---|
| `LayLife-unsigned-ipa` | `LayLife-unsigned.ipa` 与 `LayLife-unsigned.ipa.sha256` |
| `xcode-build-logs` | Swift 测试和 Xcode 构建日志 |

解压 GitHub 下载的产物后，在包含 IPA 的目录核对文件。

```bash
shasum -a 256 -c LayLife-unsigned.ipa.sha256
```

IPA 为未签名设备构建，安装真机前需要用适用的 Apple 开发凭据签名。模拟器构建用于 CI 启动检查。

在带 Xcode 的 Mac 上，从项目根目录运行同一脚本。产物在 `release/`，日志在 `build-output/logs/`。

```bash
bash Build/build_ios.sh
```
