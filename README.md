**简体中文** | [English](README.en.md) | [日本語](README.ja.md)

# Codex 额度查看器

一个 Windows 桌面小工具：**同时查看多个 ChatGPT 账号的 Codex 额度**，5 小时额度、每周额度还剩多少、什么时候重置、是否已经恢复，一眼看清；还能**一键把 Codex 切到某个号**，不用再输密码和验证码。

![界面截图](docs/screenshot.png)

## 功能

- **多账号额度一览**：每个号一张卡片，5 小时 / 每周两条进度条，显示剩余百分比、重置时间、倒计时。
- **恢复提醒**：重置时间一到立即显示「已恢复」并自动复查；某个号从用完变回可用时右下角弹通知。
- **顶部汇总**：几个号可用、下一个恢复的是谁、哪个号最宽裕。
- **一键切换 Codex 账号**：关掉 Codex → 写入这个号的登录 → 自动重新打开 Codex。切换前自动备份，可撤销。
- **隐藏名称**：一键隐藏全部账号名和邮箱（截图、录屏用），也可以单个隐藏。
- **多种登录方式**：默认浏览器、只复制登录链接、直接在 **AdsPower** 已打开的环境里打开登录页（免费版可用，不需要付费 API）。
- 自动刷新（默认 5 分钟）、缩到托盘后台盯着。
- 查询走的是 Codex 自己 `/status` 用的接口，**只读，不消耗额度**。

## 下载使用

到 [Releases](../../releases) 下载 `CodexQuotaViewer-*-win64.zip`，解压后双击 `CodexQuotaViewer.exe`。

1. 点「＋ 浏览器登录新账号」，在浏览器里登录要加的 ChatGPT 账号，登录完自动出现在列表里。（也可以「导入 Codex 当前登录」）
2. 想让 Codex 用某个号：点那张卡片上的「用这个号登录 Codex」。
3. 「更多 → 设置」里可改刷新间隔、通知、登录方式（含 AdsPower）。

### ⚠ 重要：换号请用本工具，别在 Codex 里点「退出登录」

在 Codex 里退出登录时，OpenAI 会把那份登录注销。用「导入 Codex 当前登录」加的号和 Codex 共用这份登录，会跟着失效（卡片显示「需要重新登录」）。
所以：加号优先用「浏览器登录新账号」（独立的一份登录），换号用「用这个号登录 Codex」（不经过退出登录，不注销任何登录）。

### 用 AdsPower 等指纹浏览器登录

真机浏览器登录太多号被限制时，可以在 AdsPower 环境里登录：

1. 「更多 → 设置」→「浏览器登录新账号时」选「直接在 AdsPower 环境里打开」，确定（密钥、环境可不填）。
2. 在 AdsPower 里先「打开」登录用的环境，再在本工具点「浏览器登录新账号」，登录页会出现在那个环境的浏览器里。
3. 若那边登录完显示打不开网页，把地址栏整串地址复制回来，点「粘贴登录后的地址…」。

原理：读取 AdsPower 浏览器的远程调试端口（`DevToolsActivePort`），通过 Chrome DevTools `/json/new` 新开标签页，不需要 AdsPower 付费版的 Local API。

## 数据与安全

- 登录令牌用 **Windows DPAPI 加密**存放在 `%LOCALAPPDATA%\CodexQuotaViewer\accounts.dat`，只有本机当前 Windows 用户能解开，不上传任何地方。
- 只和 OpenAI 官方的 `auth.openai.com`、`chatgpt.com` 通信（以及本机的 AdsPower 浏览器）。
- 切换账号时只改 `~/.codex/auth.json` 里的令牌字段，并先加密备份（保留最近 20 份）。
- Codex 当前正在用的号，本工具只读不续期，不会把 Codex 挤下线。

## 从源码运行 / 打包

需要 Windows + Python 3.11+。

```powershell
pip install -r requirements.txt
python app.py          # 运行
build.bat              # 打包成 dist\CodexQuotaViewer\CodexQuotaViewer.exe
```

## 声明

- 本项目是个人工具，**与 OpenAI 无关，也未获其认可**。
- 使用的额度接口和登录流程是 Codex 客户端自己用的非公开接口，OpenAI 随时可能更改，届时本工具可能失效。
- 请只登录你自己拥有的账号，并遵守 OpenAI 的使用条款。

## 许可证

[GNU AGPL-3.0](LICENSE)。你可以自由使用、修改、分发；**基于本项目修改后的版本（包括通过网络提供服务）必须同样以 AGPL-3.0 开源**。
