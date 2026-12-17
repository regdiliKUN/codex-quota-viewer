[简体中文](README.md) | **English** | [日本語](README.ja.md)

# Codex Quota Viewer

A small Windows desktop tool that **shows the Codex usage limits of many ChatGPT accounts at once**: how much of the 5-hour and weekly limits is left, when each resets, and whether it has recovered. It can also **switch Codex to any saved account in one click**, with no password or verification code.

> The app UI is currently in Simplified Chinese.

![Screenshot](docs/screenshot.png)

## Features

- **All accounts at a glance**: one card per account with 5-hour and weekly bars, remaining percentage, reset time and countdown.
- **Recovery alerts**: shows "recovered" the moment a window resets and re-checks automatically; a tray notification pops up when an exhausted account becomes usable again.
- **Summary line**: how many accounts are usable, which one recovers next, which one has the most headroom.
- **One-click Codex account switch**: closes Codex → writes that account's login → reopens Codex. The previous login is backed up first and can be restored.
- **Hide names**: mask all account names and emails with one click (for screenshots / recordings), or per account.
- **Login options**: default browser, copy the login link only, or open the login page directly inside an already-open **AdsPower** profile (works on the free plan, no paid API needed).
- Auto refresh (every 5 minutes by default) and runs in the tray.
- Usage is read from the same endpoint Codex's own `/status` uses: **read-only, consumes no quota**.

## Download

Get `CodexQuotaViewer-*-win64.zip` from [Releases](../../releases), unzip, and run `CodexQuotaViewer.exe`.

1. Click "＋ 浏览器登录新账号" (log in a new account in the browser) and sign in; the account appears in the list. (Or "导入 Codex 当前登录" to import Codex's current login.)
2. To make Codex use an account, click "用这个号登录 Codex" on its card.
3. "更多 → 设置" (More → Settings) has refresh interval, notifications and the login method (including AdsPower).

### ⚠ Important: switch accounts with this tool, do not "Log out" in Codex

Logging out in Codex makes OpenAI revoke that login. Accounts added with "import Codex's current login" share that login with Codex and will stop working too (the card shows "需要重新登录" / needs re-login).
So add accounts via the browser login (an independent login of their own), and switch with "用这个号登录 Codex" (no logout, nothing gets revoked).

### Logging in through AdsPower or other anti-detect browsers

If your real browser is blocked from logging in more accounts, log in inside an AdsPower profile:

1. Settings → login method → "直接在 AdsPower 环境里打开" (open in AdsPower profile), OK. API key and profile can stay empty.
2. In AdsPower, "Open" the profile first, then click the browser-login button here; the login page opens in that profile's browser.
3. If the browser shows "can't reach this page" after login, copy the whole address-bar URL and use "粘贴登录后的地址…" (paste the URL after login).

How it works: it reads the profile browser's remote debugging port (`DevToolsActivePort`) and opens a tab through Chrome DevTools `/json/new`, so AdsPower's paid Local API is not required.

## Data and security

- Tokens are encrypted with **Windows DPAPI** in `%LOCALAPPDATA%\CodexQuotaViewer\accounts.dat`; only the current Windows user on this machine can decrypt them. Nothing is uploaded anywhere.
- It only talks to OpenAI's `auth.openai.com` and `chatgpt.com` (and the local AdsPower browser).
- Switching only replaces the token fields in `~/.codex/auth.json`, after an encrypted backup (last 20 kept).
- The account Codex is currently using is read only and never refreshed by this tool, so Codex is not logged out.

## Run from source / build

Windows + Python 3.11+.

```powershell
pip install -r requirements.txt
python app.py          # run
build.bat              # build dist\CodexQuotaViewer\CodexQuotaViewer.exe
```

## Disclaimer

- Personal project, **not affiliated with or endorsed by OpenAI**.
- It uses the non-public usage endpoint and login flow that the Codex client itself uses; OpenAI may change them at any time and break this tool.
- Only log in accounts you own, and follow OpenAI's terms of use.

## License

[GNU AGPL-3.0](LICENSE). You may use, modify and distribute it freely; **modified versions (including ones offered over a network) must also be released under AGPL-3.0**.
