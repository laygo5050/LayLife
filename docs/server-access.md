# 在本机连接 LayLife 数据库

数据库运行于既有 Docker 容器 `postgres` 中。创建后通过各自的专用账号实测连接，服务器返回 PostgreSQL 18.6。正式库为 `laylife_nutrition`，测试库为 `laylife_nutrition_test`。对应登录角色分别以 `_app` 结尾，均不具备超级用户、建库、建角色或复制权限。每个角色最多同时建立 8 条连接。

## 建立维护连接

1. 在有权限的 Windows 用户会话中打开 PowerShell。填入自己的 SSH 登录目标，通过既有主机密钥验证服务器。执行下面的只读命令取得 PostgreSQL 容器的内网地址。

   ```powershell
   $sshTarget = 'your-user@your-server'
   ssh $sshTarget "docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' postgres"
   ```

2. 在一个 PowerShell 窗口保持回环隧道运行。SSH 会使用本机已经配置的认证方式。

   ```powershell
   $containerAddress = '<PostgreSQL 容器的内网地址>'
   ssh -N -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=45 -L "127.0.0.1:55439:${containerAddress}:5432" $sshTarget
   ```

3. 在第二个窗口进入项目目录，加载当前 Windows 用户的 DPAPI 加密凭据。

   ```powershell
   Set-Location D:\Code\LayLife
   . .\scripts\Use-LayLife.ps1
   ```

   凭据保存在当前 Windows 用户的 `%LOCALAPPDATA%\LayLife\nutrition\` 目录。脚本只为当前进程设置 `DATABASE_URL` 和 `TEST_DATABASE_URL`。更换 Windows 用户或电脑时，应重新配置凭据。

4. 使用 README 中的 CLI。维护结束后关闭这两个窗口，或在隧道窗口按 Ctrl+C。测试通过测试库账号执行；正式库操作使用正式库账号。全程无需新增公网数据库监听端口。
