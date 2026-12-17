# SPDX-License-Identifier: AGPL-3.0-or-later
"""Codex 多账号额度查看器 - 核心逻辑（账号存储、令牌续期、额度查询）。

账号令牌用 Windows DPAPI 加密存放在 %LOCALAPPDATA%\\CodexQuotaViewer\\accounts.dat，
只有当前 Windows 用户能解开。查询额度用的是 Codex 自己 /status 用的同一个接口，
只读，不消耗额度。
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
import http.server
import json
import os
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path

CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"  # Codex 官方客户端 ID
AUTH_BASE = "https://auth.openai.com"
USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
REDIRECT_PORT = 1455
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/auth/callback"
UA = "codex_cli_rs/0.60.0 (Windows; x86_64) CodexQuotaViewer/1.0"

DATA_DIR = Path(os.environ.get("CODEX_QUOTA_DATA") or (Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "CodexQuotaViewer"))
STORE_FILE = DATA_DIR / "accounts.dat"
SETTINGS_FILE = DATA_DIR / "settings.json"


def codex_home() -> Path:
    env = os.environ.get("CODEX_HOME")
    return Path(env) if env else Path.home() / ".codex"


def codex_auth_file() -> Path:
    return codex_home() / "auth.json"


# ---------------------------------------------------------------- DPAPI
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    src, out = _blob(data), _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out))
    if not ok:
        raise OSError("DPAPI 加解密失败")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


# ---------------------------------------------------------------- JWT
def jwt_claims(token: str | None) -> dict:
    if not token or token.count(".") < 2:
        return {}
    part = token.split(".")[1]
    part += "=" * (-len(part) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(part))
    except Exception:
        return {}


def token_identity(tokens: dict) -> dict:
    """从 id_token 里取邮箱、用户 ID、套餐、工作区。"""
    c = jwt_claims(tokens.get("id_token"))
    auth = c.get("https://api.openai.com/auth", {}) or {}
    return {
        "email": c.get("email") or "",
        "user_id": auth.get("chatgpt_user_id") or auth.get("user_id") or c.get("sub") or "",
        "plan": auth.get("chatgpt_plan_type") or "",
        "account_id": tokens.get("account_id") or auth.get("chatgpt_account_id") or "",
    }


def access_expires_at(tokens: dict) -> float:
    return float(jwt_claims(tokens.get("access_token")).get("exp") or 0)


# ---------------------------------------------------------------- 数据结构
@dataclass
class Window:
    used_percent: float
    window_seconds: int
    reset_at: float  # unix 秒

    @property
    def label(self) -> str:
        s = self.window_seconds
        if 17000 <= s <= 19000:
            return "5 小时"
        if 600000 <= s <= 610000:
            return "每周"
        if s % 86400 == 0:
            return f"{s // 86400} 天"
        if s % 3600 == 0:
            return f"{s // 3600} 小时"
        return f"{round(s / 3600, 1)} 小时"

    def effective_used(self, now: float | None = None) -> float:
        """过了重置时间就当作已恢复（还没来得及重新查询时也能正确显示）。"""
        now = now or time.time()
        return 0.0 if self.reset_at and now >= self.reset_at else self.used_percent


@dataclass
class Usage:
    fetched_at: float
    plan: str = ""
    windows: list[Window] = field(default_factory=list)
    limit_reached: bool = False
    allowed: bool = True
    credits_balance: str | None = None


@dataclass
class Account:
    id: str
    name: str
    email: str = ""
    user_id: str = ""
    account_id: str = ""
    plan: str = ""
    tokens: dict = field(default_factory=dict)
    source: str = "login"  # login=本工具登录（独立令牌） / codex=从 Codex 导入
    hidden: bool = False   # 界面上隐藏名称和邮箱
    codex_shared: bool = False  # 本工具把这份令牌写给了 Codex（和 Codex 共用一套，要跟着同步）
    added_at: float = field(default_factory=time.time)
    # 运行时字段（也存盘，方便启动时立即显示上次结果）
    last_usage: dict | None = None
    last_error: str = ""

    def usage(self) -> Usage | None:
        if not self.last_usage:
            return None
        u = dict(self.last_usage)
        u["windows"] = [Window(**w) for w in u.get("windows", [])]
        return Usage(**u)


# ---------------------------------------------------------------- 存储
class Store:
    def __init__(self, path: Path = STORE_FILE):
        self.path = path
        self.lock = threading.RLock()
        self.accounts: list[Account] = []
        self.load()

    def load(self):
        with self.lock:
            if not self.path.exists():
                self.accounts = []
                return
            raw = _dpapi(self.path.read_bytes(), protect=False)
            data = json.loads(raw.decode("utf-8"))
            self.accounts = [Account(**a) for a in data.get("accounts", [])]

    def save(self):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            raw = json.dumps({"version": 1, "accounts": [asdict(a) for a in self.accounts]},
                             ensure_ascii=False).encode("utf-8")
            tmp = self.path.with_suffix(".tmp")
            tmp.write_bytes(_dpapi(raw, protect=True))
            if self.path.exists():
                shutil.copy2(self.path, self.path.with_suffix(".bak"))
            os.replace(tmp, self.path)

    def find_same(self, ident: dict) -> Account | None:
        for a in self.accounts:
            if a.account_id == ident["account_id"] and (
                    not ident["user_id"] or not a.user_id or a.user_id == ident["user_id"]):
                return a
        return None

    def add_or_update(self, tokens: dict, source: str, name: str | None = None) -> tuple[Account, bool]:
        ident = token_identity(tokens)
        if not ident["account_id"]:
            raise ValueError("登录信息里没有 account_id，可能不是 ChatGPT 登录（API Key 模式不能查额度）")
        with self.lock:
            acc = self.find_same(ident)
            created = acc is None
            if not created and source == "codex" and acc.source == "login" and not acc.last_error \
                    and acc.tokens.get("refresh_token"):
                # 已有自己独立的登录且没失效：不换成 Codex 那套（Codex 退出登录会把那套作废）
                return acc, False
            if created:
                acc = Account(id=uuid.uuid4().hex[:12],
                              name=name or (ident["email"].split("@")[0] if ident["email"] else f"账号{len(self.accounts) + 1}"))
                self.accounts.append(acc)
            acc.tokens = {k: tokens.get(k) for k in ("id_token", "access_token", "refresh_token", "account_id")}
            acc.email, acc.user_id = ident["email"] or acc.email, ident["user_id"] or acc.user_id
            acc.account_id, acc.plan = ident["account_id"], ident["plan"] or acc.plan
            acc.source = source
            acc.codex_shared = False
            acc.last_error = ""
            self.save()
            return acc, created

    def remove(self, acc_id: str):
        with self.lock:
            self.accounts = [a for a in self.accounts if a.id != acc_id]
            self.save()

    def move(self, acc_id: str, delta: int):
        with self.lock:
            i = next(i for i, a in enumerate(self.accounts) if a.id == acc_id)
            j = max(0, min(len(self.accounts) - 1, i + delta))
            self.accounts.insert(j, self.accounts.pop(i))
            self.save()


def load_settings() -> dict:
    d = {"refresh_minutes": 5, "notify": True, "minimize_to_tray": True, "login_copy_only": True}
    try:
        d.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    return d


def save_settings(d: dict):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- 读 Codex 当前登录
def read_codex_tokens(path: Path | None = None) -> dict | None:
    p = path or codex_auth_file()
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return None
    t = d.get("tokens") or {}
    return t if t.get("access_token") else None


def live_matches(acc: Account) -> dict | None:
    """若这个账号就是 Codex 当前登录的号，返回 Codex 的最新令牌。"""
    t = read_codex_tokens()
    if not t:
        return None
    ident = token_identity(t)
    if ident["account_id"] == acc.account_id and (not acc.user_id or not ident["user_id"] or ident["user_id"] == acc.user_id):
        return t
    return None


# ---------------------------------------------------------------- HTTP
class AuthExpired(Exception):
    pass


def _post_json(url: str, body: dict, form: bool = False) -> dict:
    if form:
        data = urllib.parse.urlencode(body).encode()
        ctype = "application/x-www-form-urlencoded"
    else:
        data = json.dumps(body).encode()
        ctype = "application/json"
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": ctype, "Accept": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")[:400]
        if e.code in (400, 401):
            raise AuthExpired(f"续期失败（{e.code}）：{txt}") from None
        raise RuntimeError(f"HTTP {e.code}：{txt}") from None


def refresh_tokens(tokens: dict) -> dict:
    r = _post_json(f"{AUTH_BASE}/oauth/token", {
        "client_id": CLIENT_ID, "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"], "scope": "openid profile email"})
    new = dict(tokens)
    for k in ("id_token", "access_token", "refresh_token"):
        if r.get(k):
            new[k] = r[k]
    return new


def fetch_usage_raw(tokens: dict) -> dict:
    req = urllib.request.Request(USAGE_URL, headers={
        "Authorization": "Bearer " + tokens["access_token"],
        "ChatGPT-Account-Id": tokens.get("account_id") or "",
        "User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise AuthExpired(f"令牌无效（{e.code}）") from None
        raise RuntimeError(f"HTTP {e.code}：{e.read().decode('utf-8', 'replace')[:300]}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络错误：{e.reason}") from None


def parse_usage(d: dict, now: float | None = None) -> Usage:
    now = now or time.time()
    rl = d.get("rate_limit") or {}
    wins = []
    for key in ("primary_window", "secondary_window"):
        w = rl.get(key)
        if not w:
            continue
        reset_at = w.get("reset_at") or (now + (w.get("reset_after_seconds") or 0))
        wins.append(Window(float(w.get("used_percent") or 0), int(w.get("limit_window_seconds") or 0), float(reset_at)))
    wins.sort(key=lambda w: w.window_seconds)
    cr = d.get("credits") or {}
    bal = cr.get("balance") if cr.get("has_credits") else None
    return Usage(fetched_at=now, plan=d.get("plan_type") or "", windows=wins,
                 limit_reached=bool(rl.get("limit_reached")), allowed=bool(rl.get("allowed", True)),
                 credits_balance=str(bal) if bal not in (None, "") else None)


def _follows_codex(acc: Account) -> bool:
    """这个号保存的令牌是否就是 Codex 手里那套（是才需要跟着 Codex 同步）。
    本工具浏览器登录的独立令牌不跟：否则 Codex 一退出登录，本工具这份也跟着作废。"""
    return acc.source == "codex" or acc.codex_shared or not acc.tokens.get("refresh_token")


def friendly_auth_error(msg: str) -> str:
    m = msg.lower()
    if "refresh_token_invalidated" in m or "session has ended" in m or "refresh_token_reused" in m \
            or "invalid_grant" in m or "令牌无效" in msg:
        return ("这个号保存的登录已被注销（多半是在 Codex 里点了退出登录，或在别处登录挤掉了）。"
                "用「＋ 浏览器登录新账号」重新登录这个号，这张卡片会自动更新。")
    return msg[:160]


def query_account(store: Store, acc: Account) -> Usage:
    """查一个账号。Codex 当前登录的号直接用 Codex 的令牌、绝不替它续期（避免把 Codex 挤下线）。"""
    live = live_matches(acc)
    if live:
        tokens, is_live = live, True
    else:
        tokens, is_live = acc.tokens, False

    if not is_live and access_expires_at(tokens) < time.time() + 120 and tokens.get("refresh_token"):
        tokens = refresh_tokens(tokens)
        with store.lock:
            acc.tokens = tokens
            store.save()

    try:
        raw = fetch_usage_raw(tokens)
    except AuthExpired:
        if is_live:
            raise AuthExpired("Codex 当前登录的令牌已过期，打开一下 Codex 让它自动续期后再刷新")
        if not tokens.get("refresh_token"):
            raise
        tokens = refresh_tokens(tokens)
        with store.lock:
            acc.tokens = tokens
            store.save()
        raw = fetch_usage_raw(tokens)

    u = parse_usage(raw)
    with store.lock:
        if is_live and _follows_codex(acc):
            # 和 Codex 共用的那套令牌：Codex 续期后顺手同步一份（以后切走了也能接着用）
            acc.tokens = {k: tokens.get(k) for k in ("id_token", "access_token", "refresh_token", "account_id")}
        acc.plan = u.plan or acc.plan
        acc.last_usage = asdict(u)
        acc.last_error = ""
        store.save()
    return u


class _ExclusiveServer(http.server.HTTPServer):
    """独占 1455 端口。Python 默认开 SO_REUSEADDR，在 Windows 上会和 Codex 的登录同时占住
    同一端口，Codex 的登录回调被本工具抢走（就会出现 state 不一致、Codex 也登不上）。"""
    allow_reuse_address = False

    def server_bind(self):
        import socket
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


# ---------------------------------------------------------------- 浏览器登录（PKCE，和 Codex 登录同一流程）
class LoginFlow:
    """在浏览器里登录一个 ChatGPT 账号，拿到一套独立令牌（不影响 Codex 自己的登录）。"""

    def __init__(self):
        self.verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(b"=").decode()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()
        self.state = secrets.token_urlsafe(32)
        q = {
            "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI,
            "scope": "openid profile email offline_access",
            "code_challenge": challenge, "code_challenge_method": "S256",
            "id_token_add_organizations": "true", "codex_cli_simplified_flow": "true",
            "state": self.state, "prompt": "login",
        }
        self.url = f"{AUTH_BASE}/oauth/authorize?" + urllib.parse.urlencode(q)
        self.result: dict | None = None
        self.error: str = ""
        self.done = threading.Event()
        self.server: http.server.HTTPServer | None = None

    def start(self):
        flow = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _page(self, code: int, msg: str):
                body = (f"<html><head><meta charset='utf-8'><title>Codex 额度查看器</title></head>"
                        f"<body style='font-family:sans-serif;text-align:center;padding-top:80px'>"
                        f"<h2>{msg}</h2><p>可以关掉这个网页了。</p></body></html>").encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                if u.path != "/auth/callback":
                    self._page(404, "页面不存在")
                    return
                code, msg = flow.handle_query(u.query)
                self._page(code, msg)

        try:
            self.server = _ExclusiveServer(("127.0.0.1", REDIRECT_PORT), H)
        except OSError:
            raise RuntimeError(f"本机 {REDIRECT_PORT} 端口被占用（多半是 Codex 正在登录），关掉那个登录窗口后再试")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def handle_query(self, query: str) -> tuple[int, str]:
        """处理登录回调（浏览器回到 localhost，或用户手动粘贴登录后的地址）。"""
        q = urllib.parse.parse_qs(query)
        if self.done.is_set() and self.result:
            return 200, "这个号已经添加好了 ✓"
        if q.get("state", [""])[0] != self.state:
            return 400, ("这个登录页已经过期（state 不一致）<br>"
                         "<small>请回到额度查看器重新点「浏览器登录新账号」，用新打开的登录页登录。</small>")
        if "error" in q:
            self.error = q.get("error_description", q["error"])[0]
            self.done.set()
            return 400, "登录被取消或失败：" + self.error
        if "code" not in q:
            return 400, "地址里没有登录结果（缺 code）"
        try:
            r = _post_json(f"{AUTH_BASE}/oauth/token", {
                "grant_type": "authorization_code", "code": q["code"][0],
                "redirect_uri": REDIRECT_URI, "client_id": CLIENT_ID,
                "code_verifier": self.verifier}, form=True)
            ident = token_identity({"id_token": r.get("id_token")})
            self.result = {"id_token": r.get("id_token"), "access_token": r.get("access_token"),
                           "refresh_token": r.get("refresh_token"), "account_id": ident["account_id"]}
            self.done.set()
            return 200, "登录成功，已添加到额度查看器 ✓"
        except Exception as e:
            self.error = str(e)
            self.done.set()
            return 500, "换取令牌失败：" + self.error

    def handle_pasted(self, text: str) -> tuple[int, str]:
        text = text.strip()
        if "?" not in text:
            return 400, "粘贴的不是登录后的地址（应以 http://localhost:1455/auth/callback?code=… 开头）"
        return self.handle_query(urllib.parse.urlparse(text).query)

    def stop(self):
        if self.server:
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            self.server = None


# ---------------------------------------------------------------- 切换 Codex 登录
import subprocess
from datetime import datetime, timezone

BACKUP_DIR = DATA_DIR / "codex_auth_backups"
CODEX_AUMID = "OpenAI.Codex_2p2nqsd0c76g0!App"
_NOWIN = 0x08000000  # CREATE_NO_WINDOW


def sync_live_into_store(store: Store) -> Account | None:
    """把 Codex 当前登录的最新令牌（Codex 可能已经续期轮换过）同步回本工具里的同一个号。"""
    t = read_codex_tokens()
    if not t:
        return None
    acc = store.find_same(token_identity(t))
    if acc and _follows_codex(acc):
        with store.lock:
            acc.tokens = {k: t.get(k) for k in ("id_token", "access_token", "refresh_token", "account_id")}
            store.save()
    return acc


def backup_codex_auth() -> Path | None:
    src = codex_auth_file()
    if not src.exists():
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    dst = BACKUP_DIR / f"auth-{datetime.now():%Y%m%d-%H%M%S}.json"
    # 备份也含令牌，用 DPAPI 加密存
    dst.with_suffix(".dat").write_bytes(_dpapi(src.read_bytes(), protect=True))
    olds = sorted(BACKUP_DIR.glob("auth-*.dat"))
    for p in olds[:-20]:
        p.unlink(missing_ok=True)
    return dst.with_suffix(".dat")


def restore_codex_auth(backup: Path):
    raw = _dpapi(backup.read_bytes(), protect=False)
    _atomic_write(codex_auth_file(), raw)


def _atomic_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".cqv-tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_codex_auth(tokens: dict):
    """把账号令牌写进 Codex 的 auth.json，保留本机自己的字段（oauth_provenance、login_owner_id 等）。"""
    p = codex_auth_file()
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        d = {}
    old_t = d.get("tokens") or {}
    new_t = {k: v for k, v in old_t.items() if k not in ("id_token", "access_token", "refresh_token", "account_id")}
    new_t.update({k: tokens.get(k) for k in ("id_token", "access_token", "refresh_token", "account_id")})
    if "oauth_provenance" not in new_t:
        new_t["oauth_provenance"] = {"issuer": AUTH_BASE, "client_id": CLIENT_ID}
    d["auth_mode"] = "chatgpt"
    d["OPENAI_API_KEY"] = None
    d["tokens"] = new_t
    d["last_refresh"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    _atomic_write(p, json.dumps(d, indent=2, ensure_ascii=False).encode("utf-8"))


def _ps(cmd: str) -> str:
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=_NOWIN)
    return r.stdout.strip()


def codex_desktop_pids() -> list[int]:
    out = _ps("Get-Process ChatGPT -ErrorAction SilentlyContinue | "
              "Where-Object { $_.Path -like '*WindowsApps*OpenAI.Codex*' } | ForEach-Object { $_.Id }")
    return [int(x) for x in out.split() if x.isdigit()]


def stop_codex_desktop(timeout: float = 15) -> bool:
    pids = codex_desktop_pids()
    if not pids:
        return False
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=_NOWIN)
    end = time.time() + timeout
    while time.time() < end and codex_desktop_pids():
        time.sleep(0.5)
    time.sleep(1.0)
    return True


def _codex_aumid() -> str:
    fam = _ps("(Get-AppxPackage OpenAI.Codex | Select-Object -First 1).PackageFamilyName")
    return f"{fam}!App" if fam else CODEX_AUMID


def start_codex_desktop():
    """按应用 ID 启动 Codex（开始菜单的 Codex.lnk 可能还指向更新前的旧版本目录，会启动失败）。"""
    subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + _codex_aumid()], creationflags=_NOWIN)
    end = time.time() + 20
    while time.time() < end:
        if codex_desktop_pids():
            return
        time.sleep(1)
    raise RuntimeError("已发出启动命令，但 20 秒内没看到 Codex 起来")


def switch_codex_to(store: Store, acc: Account, restart: bool = True) -> str:
    """把 Codex 登录切到 acc。返回给用户看的结果说明。"""
    live = live_matches(acc)
    if live:
        return "already"
    was_running = stop_codex_desktop() if restart else False
    # Codex 关掉后再同步，确保拿到它最后一次续期的令牌
    prev = sync_live_into_store(store)
    if prev and prev.codex_shared:
        # 切走以后这套令牌只剩本工具在用，回到独立状态
        prev.codex_shared = False
        prev.source = "login"
    tokens = acc.tokens
    if not tokens.get("access_token"):
        raise ValueError("这个号没有保存登录令牌，请先用「浏览器登录新账号」登录一次")
    if access_expires_at(tokens) < time.time() + 600 and tokens.get("refresh_token"):
        tokens = refresh_tokens(tokens)
        with store.lock:
            acc.tokens = tokens
            store.save()
    backup_codex_auth()
    write_codex_auth(tokens)
    # 写完校验一遍
    chk = read_codex_tokens()
    if not chk or token_identity(chk)["account_id"] != acc.account_id:
        raise RuntimeError("写入 Codex 登录文件后校验失败")
    with store.lock:
        acc.codex_shared = True
        store.save()
    if restart:
        try:
            start_codex_desktop()
        except Exception:
            return "nostart"  # 登录已切好，只是 Codex 没自动打开
    return "restarted" if was_running else "started" if restart else "written"


# ---------------------------------------------------------------- AdsPower 本地接口
ADSPOWER_BASE = "http://127.0.0.1:50325"


def protect_str(s: str) -> str:
    return base64.b64encode(_dpapi(s.encode("utf-8"), protect=True)).decode() if s else ""


def unprotect_str(s: str) -> str:
    try:
        return _dpapi(base64.b64decode(s), protect=False).decode("utf-8") if s else ""
    except Exception:
        return ""


class AdsPowerError(Exception):
    pass


class AdsPower:
    """AdsPower 本地 API（设置→API 里开启，需接口密钥）。接口每秒限 1 次，调用间自动间隔。"""
    _last = 0.0
    _lock = threading.Lock()

    def __init__(self, api_key: str, base: str = ADSPOWER_BASE):
        self.key = api_key.strip()
        self.base = (base or ADSPOWER_BASE).rstrip("/")

    def _get(self, path: str, params: dict | None = None) -> dict:
        p = dict(params or {})
        if self.key:
            p["api_key"] = self.key
        url = f"{self.base}{path}" + ("?" + urllib.parse.urlencode(p) if p else "")
        headers = {"Accept": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        with AdsPower._lock:
            wait = AdsPower._last + 1.1 - time.time()
            if wait > 0:
                time.sleep(wait)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                    d = json.load(r)
            except urllib.error.URLError as e:
                raise AdsPowerError(f"连不上 AdsPower（{e.reason}）。请确认 AdsPower 已打开、设置里的 API 已开启") from None
            finally:
                AdsPower._last = time.time()
        if d.get("code") != 0:
            msg = d.get("msg") or str(d)
            if "api-key" in msg.lower() or "api_key" in msg.lower():
                msg = f"AdsPower 接口密钥不对或没填（{msg}）"
            raise AdsPowerError(msg)
        return d.get("data") or {}

    def status(self) -> bool:
        self._get("/status")
        return True

    def list_profiles(self) -> list[dict]:
        out, page = [], 1
        while True:
            d = self._get("/api/v1/user/list", {"page": page, "page_size": 100})
            lst = d.get("list") or []
            out += [{"user_id": u.get("user_id"), "serial": str(u.get("serial_number") or ""),
                     "name": u.get("name") or "", "group": u.get("group_name") or ""} for u in lst]
            if len(lst) < 100 or page >= 20:
                return out
            page += 1

    def _debug_port(self, user_id: str) -> str:
        try:
            d = self._get("/api/v1/browser/active", {"user_id": user_id})
            if d.get("status") == "Active" and d.get("debug_port"):
                return str(d["debug_port"])
        except AdsPowerError:
            pass
        d = self._get("/api/v1/browser/start", {"user_id": user_id, "open_tabs": 1})
        port = d.get("debug_port") or ""
        if not port:
            ws = (d.get("ws") or {}).get("puppeteer") or ""
            port = ws.split("127.0.0.1:")[-1].split("/")[0] if "127.0.0.1:" in ws else ""
        if not port:
            raise AdsPowerError("AdsPower 启动了环境但没返回调试端口")
        return str(port)

    def open_url(self, user_id: str, url: str):
        """打开（必要时启动）指定环境，并在里面新开一个标签页打开 url。"""
        port = self._debug_port(user_id)
        # 整条链接要编码：原样传，浏览器会在第一个 & 处截断（登录页报缺少参数）
        endpoint = f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(url, safe='')}"
        last = None
        for _ in range(10):  # 刚启动的浏览器调试口可能还没就绪
            for method in ("PUT", "GET"):
                try:
                    with urllib.request.urlopen(urllib.request.Request(endpoint, method=method), timeout=10) as r:
                        r.read()
                    return
                except urllib.error.HTTPError as e:
                    last = f"HTTP {e.code}"
                except urllib.error.URLError as e:
                    last = str(e.reason)
            time.sleep(1)
        raise AdsPowerError(f"环境已打开，但新开标签页失败（{last}）")


# ---- 免费版也能用：直接找 AdsPower 已打开的浏览器，用它的调试端口开标签页（不需要付费 API）
_ADS_EXE_HINTS = ("sunbrowser", "flowerbrowser", "adspower")


def adspower_open_browsers() -> list[dict]:
    """列出 AdsPower 当前打开的环境浏览器：[{uid, dir, port}]，按启动时间新的在前。"""
    cmd = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'user-data-dir' "
           "-and $_.CommandLine -notmatch '--type=' } | ForEach-Object { "
           "$_.ProcessId.ToString() + '|' + $_.CreationDate.ToString('o') + '|' + $_.ExecutablePath + '|' + $_.CommandLine }")
    out = []
    for line in _ps(cmd).splitlines():
        parts = line.split("|", 3)
        if len(parts) < 4:
            continue
        _pid, created, exe, cl = parts
        if not any(h in (exe or "").lower() for h in _ADS_EXE_HINTS):
            continue
        import re
        m = re.search(r'--user-data-dir=(?:"([^"]+)"|(\S+))', cl)
        if not m:
            continue
        d = Path(m.group(1) or m.group(2))
        port = ""
        try:
            port = (d / "DevToolsActivePort").read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
        except Exception:
            pass
        mp = re.search(r"--remote-debugging-port=(\d+)", cl)
        if mp and mp.group(1) != "0":
            port = mp.group(1)
        if not port.isdigit():
            continue
        out.append({"uid": d.name.split("_")[0], "dir": str(d), "port": port, "created": created})
    out.sort(key=lambda x: x["created"], reverse=True)
    return out


def _cdp_new_tab(port: str, url: str):
    # 整条链接要编码：原样传，浏览器会在第一个 & 处截断（登录页报缺少参数）
    endpoint = f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(url, safe='')}"
    last = None
    for _ in range(10):
        for method in ("PUT", "GET"):
            try:
                with urllib.request.urlopen(urllib.request.Request(endpoint, method=method), timeout=10) as r:
                    r.read()
                return
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}"
            except urllib.error.URLError as e:
                last = str(e.reason)
        time.sleep(1)
    raise AdsPowerError(f"找到了 AdsPower 浏览器，但新开标签页失败（{last}）")


def open_in_adspower(url: str, api_key: str = "", prefer_uid: str = "") -> str:
    """在 AdsPower 环境里打开 url。优先用已打开的环境（免费版可用）；
    都没开且填了付费版接口密钥时，用接口启动选定的环境。返回用到的环境 ID。"""
    browsers = adspower_open_browsers()
    if browsers:
        b = next((x for x in browsers if prefer_uid and x["uid"] == prefer_uid), browsers[0])
        _cdp_new_tab(b["port"], url)
        return b["uid"]
    if api_key and prefer_uid:
        AdsPower(api_key).open_url(prefer_uid, url)
        return prefer_uid
    raise AdsPowerError("AdsPower 里还没有打开的环境。先在 AdsPower 环境列表里点「打开」登录用的环境，再点「浏览器登录新账号」")
