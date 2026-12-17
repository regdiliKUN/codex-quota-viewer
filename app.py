# SPDX-License-Identifier: AGPL-3.0-or-later
"""Codex 多账号额度查看器 - 界面。"""
from __future__ import annotations

import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QObject, Signal
from PySide6.QtGui import QIcon, QAction, QPixmap, QPainter, QColor, QFont
from PySide6.QtWidgets import (
    QApplication, QWidget, QMainWindow, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QFrame, QProgressBar, QMessageBox, QInputDialog, QFileDialog, QMenu,
    QSystemTrayIcon, QSpinBox, QSizePolicy, QComboBox, QLineEdit, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QToolButton,
)

import quota_core as qc

APP_NAME = "Codex 额度查看器"
VERSION = "1.5.3"

PLAN_NAMES = {"plus": "Plus", "pro": "Pro $200", "prolite": "Pro $100", "team": "Team", "business": "Business",
              "enterprise": "Enterprise", "edu": "Edu", "free": "Free", "go": "Go"}

QSS = """
QMainWindow, QWidget#root { background: #f4f5f7; }
QFrame#card { background: #ffffff; border: 1px solid #e2e4e8; border-radius: 10px; }
QFrame#card[state="ok"] { border-left: 5px solid #22a06b; }
QFrame#card[state="low"] { border-left: 5px solid #e2a03f; }
QFrame#card[state="out"] { border-left: 5px solid #d9534f; }
QFrame#card[state="err"] { border-left: 5px solid #8a8f98; }
QLabel#name { font-size: 15px; font-weight: 600; color: #1f2328; }
QLabel#sub { color: #6b7280; }
QLabel#badge { border-radius: 9px; padding: 2px 10px; color: white; font-weight: 600; }
QLabel#winlabel { color: #374151; font-weight: 600; min-width: 46px; }
QLabel#reset { color: #4b5563; }
QLabel#err { color: #b42318; }
QLabel#summary { font-size: 14px; color: #1f2328; }
QProgressBar { border: none; background: #eceef1; border-radius: 6px; height: 12px; text-align: center; }
QProgressBar::chunk { border-radius: 6px; }
QPushButton { padding: 6px 14px; border-radius: 6px; border: 1px solid #d0d4da; background: white; }
QPushButton:hover { background: #f0f3f7; }
QPushButton#primary { background: #2563eb; color: white; border: none; }
QPushButton#primary:hover { background: #1d4ed8; }
QToolButton { border: none; padding: 4px; border-radius: 4px; }
QToolButton:hover { background: #eef0f3; }
QToolButton::menu-indicator { image: none; width: 0; }
QPushButton::menu-indicator { image: none; width: 0; }
"""


def mask_text(t: str) -> str:
    t = t or ""
    if len(t) <= 2:
        return "*" * max(len(t), 3)
    keep = 2 if len(t) > 5 else 1
    return t[:keep] + "***" + t[-1]


def mask_email(e: str) -> str:
    if not e:
        return ""
    if "@" not in e:
        return mask_text(e)
    local, dom = e.split("@", 1)
    return mask_text(local) + "@" + (dom[0] + "***" if dom else "")


def dn(acc) -> str:
    """界面显示用的名称（隐藏时打码）。"""
    return mask_text(acc.name) if acc.hidden else acc.name


def de(acc) -> str:
    return mask_email(acc.email) if acc.hidden else acc.email


def fmt_left(sec: float) -> str:
    sec = int(max(0, sec))
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    if d:
        return f"{d} 天 {h} 小时"
    if h:
        return f"{h} 小时 {m} 分"
    if m:
        return f"{m} 分 {s:02d} 秒"
    return f"{s} 秒"


WEEK = "一二三四五六日"


def fmt_time(ts: float) -> str:
    t = datetime.fromtimestamp(ts)
    now = datetime.now()
    if t.date() == now.date():
        return f"今天 {t:%H:%M}"
    if (t.date() - now.date()).days == 1:
        return f"明天 {t:%H:%M}"
    return f"{t:%m-%d} 周{WEEK[t.weekday()]} {t:%H:%M}"


def bar_color(remain: float) -> str:
    if remain <= 0:
        return "#d9534f"
    if remain < 25:
        return "#e2a03f"
    return "#22a06b"


def make_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#2563eb"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(2, 2, 60, 60, 14, 14)
    p.setBrush(QColor("#ffffff"))
    for i, h in enumerate((22, 36, 48)):
        p.drawRoundedRect(12 + i * 15, 54 - h, 10, h, 3, 3)
    p.end()
    return QIcon(pm)


def account_state(acc: qc.Account, now: float) -> tuple[str, str, float | None]:
    """返回 (状态键, 文字, 恢复时间)。"""
    if acc.last_error and not acc.last_usage:
        return "err", "查询失败", None
    u = acc.usage()
    if not u:
        return "err", "未查询", None
    exhausted = [w for w in u.windows if w.effective_used(now) >= 100]
    if exhausted:
        w = max(exhausted, key=lambda w: w.reset_at)
        return "out", f"{w.label}额度用完", w.reset_at
    if not u.windows:
        return ("out", "不可用", None) if not u.allowed else ("ok", "可用", None)
    low = min(100 - w.effective_used(now) for w in u.windows)
    if low < 25:
        return "low", "快用完", None
    return "ok", "可用", None


BADGE_COLORS = {"ok": "#22a06b", "low": "#d08a1f", "out": "#d9534f", "err": "#8a8f98"}


class Bus(QObject):
    updated = Signal(str)          # 账号 id
    finished = Signal()
    login_done = Signal(object, str)   # tokens / error
    switch_done = Signal(str, str, str)  # 账号 id / 结果 / 错误
    ads_done = Signal(str)  # AdsPower 打开结果（空=成功）


class WindowRow(QWidget):
    def __init__(self):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.lab = QLabel(objectName="winlabel")
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setFixedHeight(14)
        self.bar.setTextVisible(False)
        self.pct = QLabel()
        self.pct.setMinimumWidth(70)
        self.reset = QLabel(objectName="reset")
        self.reset.setMinimumWidth(220)
        lay.addWidget(self.lab)
        lay.addWidget(self.bar, 1)
        lay.addWidget(self.pct)
        lay.addWidget(self.reset)

    def set(self, w: qc.Window, now: float):
        used = w.effective_used(now)
        remain = max(0.0, 100 - used)
        self.lab.setText(w.label)
        self.bar.setValue(int(round(remain)))
        self.bar.setStyleSheet(f"QProgressBar::chunk {{ background: {bar_color(remain)}; }}")
        self.pct.setText(f"剩 <b>{remain:.0f}%</b>")
        if w.reset_at and now >= w.reset_at:
            self.reset.setText("<span style='color:#22a06b'><b>已恢复</b></span>（等待刷新确认）")
        elif used <= 0:
            self.reset.setText("满额")
        else:
            self.reset.setText(f"{fmt_time(w.reset_at)} 重置 · 还有 {fmt_left(w.reset_at - now)}")


class Card(QFrame):
    def __init__(self, win: "MainWin", acc: qc.Account):
        super().__init__(objectName="card")
        self.win, self.acc_id = win, acc.id
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 12, 12)
        lay.setSpacing(6)
        top = QHBoxLayout()
        self.name = QLabel(objectName="name")
        self.badge = QLabel(objectName="badge")
        self.sub = QLabel(objectName="sub")
        self.sub.setMinimumWidth(10)
        self.sub.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top.addWidget(self.name)
        top.addWidget(self.badge)
        top.addSpacing(8)
        top.addWidget(self.sub, 1)
        self.refresh_btn = QToolButton(text="⟳")
        self.refresh_btn.setStyleSheet("font-size:16px")
        self.refresh_btn.setToolTip("只刷新这个号")
        self.refresh_btn.clicked.connect(lambda: win.refresh([self.acc_id]))
        self.menu_btn = QToolButton(text="⋯")
        self.menu_btn.setStyleSheet("font-size:16px; font-weight:700")
        self.menu_btn.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(self)
        m.addAction("改名", lambda: win.rename(self.acc_id))
        m.addAction("上移", lambda: win.move(self.acc_id, -1))
        m.addAction("下移", lambda: win.move(self.acc_id, 1))
        m.addSeparator()
        m.addAction("删除这个账号", lambda: win.remove(self.acc_id))
        self.menu_btn.setMenu(m)
        self.switch_btn = QPushButton("用这个号登录 Codex")
        self.switch_btn.setToolTip("把 Codex 的登录切到这个号并重启 Codex，不用再输密码")
        self.switch_btn.clicked.connect(lambda: win.switch_to(self.acc_id))
        top.addWidget(self.switch_btn)
        self.eye_btn = QToolButton()
        self.eye_btn.setStyleSheet("font-size:15px")
        self.eye_btn.clicked.connect(lambda: win.toggle_hide(self.acc_id))
        top.addWidget(self.eye_btn)
        top.addWidget(self.refresh_btn)
        top.addWidget(self.menu_btn)
        lay.addLayout(top)
        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(4)
        lay.addLayout(self.rows_box)
        self.rows: list[WindowRow] = []
        self.err = QLabel(objectName="err")
        self.err.setWordWrap(True)
        lay.addWidget(self.err)

    def update_view(self, acc: qc.Account, now: float, live_id: str | None, busy: bool):
        state, text, _ = account_state(acc, now)
        if acc.last_error.startswith("登录失效"):
            state, text = "err", "需要重新登录"
        self.setProperty("state", state)
        self.style().unpolish(self)
        self.style().polish(self)
        self.name.setText(dn(acc))
        self.eye_btn.setText("🙈" if acc.hidden else "👁")
        self.eye_btn.setToolTip("显示这个号的名称和邮箱" if acc.hidden else "隐藏这个号的名称和邮箱")
        self.badge.setText(text)
        self.badge.setStyleSheet(f"background:{BADGE_COLORS[state]};")
        u = acc.usage()
        plan = PLAN_NAMES.get((u.plan if u else acc.plan) or "", (u.plan if u else acc.plan) or "")
        bits = [b for b in (de(acc), plan) if b]
        is_live = live_id == acc.id
        self.switch_btn.setVisible(not is_live)
        self.switch_btn.setEnabled(not win_switching(self))
        if is_live:
            bits.append("<span style='color:#2563eb'>Codex 正在用</span>")
        if u:
            bits.append(("刷新中…" if busy else f"{datetime.fromtimestamp(u.fetched_at):%H:%M} 查询"))
        elif busy:
            bits.append("刷新中…")
        self.sub.setText(" · ".join(bits))
        wins = u.windows if u else []
        while len(self.rows) < len(wins):
            r = WindowRow()
            self.rows.append(r)
            self.rows_box.addWidget(r)
        for i, r in enumerate(self.rows):
            r.setVisible(i < len(wins))
            if i < len(wins):
                r.set(wins[i], now)
        if u and u.credits_balance:
            self.err.setStyleSheet("color:#4b5563")
        self.err.setText(acc.last_error)
        self.err.setVisible(bool(acc.last_error))


def win_switching(card: "Card") -> bool:
    return bool(getattr(card.win, "switching", False))


def ask(parent, title: str, text: str, yes: str = "确定", no: str = "取消") -> bool:
    """不带图标的确认框（带图标的会叮一声）。"""
    m = QMessageBox(parent)
    m.setWindowTitle(title)
    m.setText(text)
    m.setIcon(QMessageBox.NoIcon)
    by = m.addButton(yes, QMessageBox.AcceptRole)
    m.addButton(no, QMessageBox.RejectRole)
    m.exec()
    return m.clickedButton() is by


def tell(parent, title: str, text: str):
    m = QMessageBox(parent)
    m.setWindowTitle(title)
    m.setText(text)
    m.setIcon(QMessageBox.NoIcon)
    m.exec()


class SettingsDlg(QDialog):
    MODES = [("copy", "只复制登录链接（自己粘到别的浏览器里）"),
             ("adspower", "直接在 AdsPower 环境里打开"),
             ("browser", "打开本机默认浏览器")]

    def __init__(self, parent, s: dict):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setMinimumWidth(560)
        f = QFormLayout(self)
        self.minutes = QSpinBox(minimum=1, maximum=120, value=int(s["refresh_minutes"]), suffix=" 分钟")
        self.notify = QCheckBox("额度恢复时弹通知", checked=bool(s["notify"]))
        self.tray = QCheckBox("关闭窗口时缩到托盘继续盯着", checked=bool(s["minimize_to_tray"]))
        f.addRow("自动刷新间隔", self.minutes)
        f.addRow(self.notify)
        f.addRow(self.tray)

        self.mode = QComboBox()
        for k, t in self.MODES:
            self.mode.addItem(t, k)
        self.mode.setCurrentIndex(max(0, [k for k, _ in self.MODES].index(login_mode(s))))
        f.addRow("「浏览器登录新账号」时", self.mode)

        self.ads_box = QWidget()
        af = QFormLayout(self.ads_box)
        af.setContentsMargins(0, 0, 0, 0)
        self.ads_key = QLineEdit(qc.unprotect_str(s.get("ads_key_enc", "")))
        self.ads_key.setEchoMode(QLineEdit.Password)
        self.ads_key.setPlaceholderText("可不填（免费版不用）。付费版填了可在环境没打开时自动启动")
        af.addRow("AdsPower 接口密钥", self.ads_key)
        row = QHBoxLayout()
        self.ads_profile = QComboBox()
        self.ads_profile.setMinimumWidth(300)
        if s.get("ads_profile"):
            self.ads_profile.addItem(s.get("ads_profile_label") or s["ads_profile"], s["ads_profile"])
        b = QPushButton("读取环境列表")
        b.clicked.connect(self.load_profiles)
        row.addWidget(self.ads_profile, 1)
        row.addWidget(b)
        af.addRow("优先用哪个环境", row)
        self.ads_msg = QLabel()
        self.ads_msg.setWordWrap(True)
        self.ads_msg.setStyleSheet("color:#6b7280")
        af.addRow(self.ads_msg)
        tip = QLabel("用法：先在 AdsPower 里「打开」登录用的环境，再点「浏览器登录新账号」，"
                     "查看器会在这个已打开的浏览器里新开标签页。免费版就能用，下面两项可以不管。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#1e3a8a")
        af.insertRow(0, tip)
        f.addRow(self.ads_box)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self._mode_changed()

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def _mode_changed(self):
        self.ads_box.setVisible(self.mode.currentData() == "adspower")
        self.adjustSize()

    def load_profiles(self):
        self.ads_msg.setText("正在读取…")
        QApplication.processEvents()
        try:
            profs = qc.AdsPower(self.ads_key.text()).list_profiles()
        except Exception as e:
            self.ads_msg.setText(f"<span style='color:#b42318'>{e}</span>")
            return
        cur = self.ads_profile.currentData()
        self.ads_profile.clear()
        for pf in profs:
            label = f"#{pf['serial']} {pf['name'] or '(未命名)'}" + (f"  [{pf['group']}]" if pf["group"] else "")
            self.ads_profile.addItem(label, pf["user_id"])
            if pf["user_id"] == cur:
                self.ads_profile.setCurrentIndex(self.ads_profile.count() - 1)
        self.ads_msg.setText(f"读到 {len(profs)} 个环境，选一个用来登录 ChatGPT 的。")

    def values(self) -> dict:
        return {"refresh_minutes": self.minutes.value(), "notify": self.notify.isChecked(),
                "minimize_to_tray": self.tray.isChecked(), "login_mode": self.mode.currentData(),
                "ads_key_enc": qc.protect_str(self.ads_key.text().strip()),
                "ads_profile": self.ads_profile.currentData() or "",
                "ads_profile_label": self.ads_profile.currentText() or ""}


def login_mode(s: dict) -> str:
    m = s.get("login_mode")
    if m in ("copy", "adspower", "browser"):
        return m
    return "copy" if s.get("login_copy_only", True) else "browser"


class MainWin(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{VERSION}")
        self.setWindowIcon(make_icon())
        self.resize(860, 640)
        self.store = qc.Store()
        self.settings = qc.load_settings()
        self.bus = Bus()
        self.bus.updated.connect(self.on_updated)
        self.bus.finished.connect(self.on_finished)
        self.bus.login_done.connect(self.on_login_done)
        self.bus.switch_done.connect(self.on_switch_done)
        self.bus.ads_done.connect(self.on_ads_done)
        self.switching = False
        self.busy: set[str] = set()
        self.cards: dict[str, Card] = {}
        self.prev_state: dict[str, str] = {}
        self.login_flow: qc.LoginFlow | None = None
        self.quitting = False

        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(14, 12, 14, 12)
        bar = QHBoxLayout()
        b_login = QPushButton("＋ 浏览器登录新账号", objectName="primary")
        b_login.clicked.connect(self.login_new)
        b_imp = QPushButton("导入 Codex 当前登录")
        b_imp.clicked.connect(self.import_codex)
        b_more = QPushButton("更多 ▾")
        mm = QMenu(self)
        mm.addAction("从 auth.json 文件导入…", self.import_file)
        mm.addAction("撤销上一次切换（恢复 Codex 原登录）", self.undo_switch)
        mm.addAction("设置…", self.open_settings)
        mm.addAction("打开数据文件夹", lambda: webbrowser.open(str(qc.DATA_DIR)))
        mm.addSeparator()
        mm.addAction("退出", self.quit_app)
        b_more.setMenu(mm)
        self.b_refresh = QPushButton("全部刷新")
        self.b_refresh.clicked.connect(lambda: self.refresh())
        bar.addWidget(b_login)
        bar.addWidget(b_imp)
        bar.addWidget(b_more)
        bar.addStretch(1)
        self.b_hide_all = QPushButton("隐藏全部名称")
        self.b_hide_all.setToolTip("一键隐藏/显示所有账号的名称和邮箱（截图、录屏时用）")
        self.b_hide_all.clicked.connect(self.toggle_all)
        bar.addWidget(self.b_hide_all)
        bar.addWidget(self.b_refresh)
        v.addLayout(bar)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("background:#e8f0fe; color:#1e3a8a; border-radius:6px; padding:6px 10px;")
        self.hint.hide()
        v.addWidget(self.hint)
        self.login_bar = QWidget()
        lb = QHBoxLayout(self.login_bar)
        lb.setContentsMargins(0, 0, 0, 0)
        b_copy = QPushButton("复制登录链接")
        b_copy.setToolTip("复制后粘贴到别的浏览器（比如 AdsPower 开的浏览器）里登录")
        b_copy.clicked.connect(self.copy_login_url)
        b_paste = QPushButton("粘贴登录后的地址…")
        b_paste.setToolTip("别的浏览器登录完如果显示「无法访问此网站」，把地址栏整串地址复制过来")
        b_paste.clicked.connect(self.paste_callback)
        b_cancel = QPushButton("取消登录")
        b_cancel.clicked.connect(self.cancel_login)
        lb.addWidget(b_copy)
        lb.addWidget(b_paste)
        lb.addStretch(1)
        lb.addWidget(b_cancel)
        self.login_bar.hide()
        v.addWidget(self.login_bar)
        self.summary = QLabel(objectName="summary")
        self.summary.setTextFormat(Qt.RichText)
        v.addWidget(self.summary)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_w = QWidget(objectName="root")
        self.list_v = QVBoxLayout(self.list_w)
        self.list_v.setContentsMargins(0, 4, 0, 4)
        self.list_v.setSpacing(10)
        self.list_v.addStretch(1)
        self.scroll.setWidget(self.list_w)
        v.addWidget(self.scroll, 1)
        self.empty = QLabel("还没有账号。\n\n点「＋ 浏览器登录新账号」逐个登录你的 ChatGPT 账号，"
                            "或者先在 Codex 里登录某个号，再点「导入 Codex 当前登录」。")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setStyleSheet("color:#6b7280; font-size:14px;")
        self.empty.setWordWrap(True)
        v.addWidget(self.empty)

        self.tray = QSystemTrayIcon(make_icon(), self)
        tm = QMenu()
        tm.addAction("显示窗口", self.show_normal)
        tm.addAction("全部刷新", lambda: self.refresh())
        tm.addSeparator()
        tm.addAction("退出", self.quit_app)
        self.tray.setContextMenu(tm)
        self.tray.activated.connect(lambda r: self.show_normal() if r in (
            QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
        self.tray.show()

        self.tick = QTimer(self, interval=1000, timeout=self.on_tick)
        self.tick.start()
        self.auto = QTimer(self, timeout=lambda: self.refresh(quiet=True))
        self.apply_settings()
        self.rebuild()
        for a in self.store.accounts:
            self.prev_state[a.id] = account_state(a, time.time())[0]
        QTimer.singleShot(300, lambda: self.refresh(quiet=True))

    # ------------------------------------------------ 列表
    def live_id(self) -> str | None:
        t = qc.read_codex_tokens()
        if not t:
            return None
        ident = qc.token_identity(t)
        a = self.store.find_same(ident)
        return a.id if a else None

    def rebuild(self):
        for c in self.cards.values():
            c.setParent(None)
            c.deleteLater()
        self.cards.clear()
        for i, a in enumerate(self.store.accounts):
            c = Card(self, a)
            self.cards[a.id] = c
            self.list_v.insertWidget(i, c)
        self.empty.setVisible(not self.store.accounts)
        self.scroll.setVisible(bool(self.store.accounts))
        self._live = self.live_id()
        self.redraw()

    def toggle_hide(self, acc_id):
        a = self._acc(acc_id)
        a.hidden = not a.hidden
        self.store.save()
        self.redraw()

    def toggle_all(self):
        accs = self.store.accounts
        hide = not all(a.hidden for a in accs) if accs else True
        for a in accs:
            a.hidden = hide
        self.store.save()
        self.redraw()

    def redraw(self):
        now = time.time()
        if hasattr(self, "b_hide_all"):
            all_hidden = bool(self.store.accounts) and all(a.hidden for a in self.store.accounts)
            self.b_hide_all.setText("显示全部名称" if all_hidden else "隐藏全部名称")
        for a in self.store.accounts:
            c = self.cards.get(a.id)
            if c:
                c.update_view(a, now, self._live, a.id in self.busy)
        self.update_summary(now)

    def update_summary(self, now: float):
        accs = self.store.accounts
        if not accs:
            self.summary.setText("")
            self.tray.setToolTip(APP_NAME)
            return
        ok = [a for a in accs if account_state(a, now)[0] in ("ok", "low")]
        waits = [(account_state(a, now)[2], a) for a in accs if account_state(a, now)[0] == "out"]
        waits = [(t, a) for t, a in waits if t]
        txt = f"可用 <b style='color:#22a06b'>{len(ok)}</b> / {len(accs)} 个账号"
        tip = f"{APP_NAME}\n可用 {len(ok)}/{len(accs)}"
        if waits:
            t, a = min(waits, key=lambda x: x[0])
            txt += f"　·　下一个恢复：<b>{dn(a)}</b> {fmt_time(t)}（还有 {fmt_left(t - now)}）"
            tip += f"\n下一个恢复：{dn(a)} {fmt_time(t)}"
        # 选哪个号：剩余 5 小时额度最多的可用号
        best = None
        for a in ok:
            u = a.usage()
            if u and u.windows:
                rem = min(100 - w.effective_used(now) for w in u.windows)
                if best is None or rem > best[0]:
                    best = (rem, a)
        if best and len(accs) > 1:
            txt += f"　·　最宽裕：<b>{dn(best[1])}</b>"
        self.summary.setText(txt)
        self.tray.setToolTip(tip[:127])

    def on_tick(self):
        now = time.time()
        self.redraw()
        # 检查状态变化 -> 通知；到点的窗口自动复查
        due = []
        for a in self.store.accounts:
            st = account_state(a, now)[0]
            prev = self.prev_state.get(a.id)
            if prev == "out" and st in ("ok", "low"):
                self.notify(f"{dn(a)} 额度已恢复", "可以切到这个号继续用了。")
            self.prev_state[a.id] = st
            u = a.usage()
            if u and a.id not in self.busy:
                for w in u.windows:
                    if w.reset_at and w.used_percent > 0 and w.reset_at + 20 <= now <= w.reset_at + 25 \
                            and u.fetched_at < w.reset_at:
                        due.append(a.id)
        if due:
            self.refresh(list(set(due)), quiet=True)

    def notify(self, title: str, msg: str):
        if self.settings.get("notify", True):
            self.tray.showMessage(title, msg, make_icon(), 8000)

    # ------------------------------------------------ 刷新
    def refresh(self, ids: list[str] | None = None, quiet: bool = False):
        ids = [i for i in (ids or [a.id for a in self.store.accounts]) if i not in self.busy]
        if not ids:
            return
        self.busy.update(ids)
        self.b_refresh.setEnabled(False)
        self.redraw()

        def work():
            for i in ids:
                acc = next((a for a in self.store.accounts if a.id == i), None)
                if not acc:
                    continue
                try:
                    qc.query_account(self.store, acc)
                except qc.AuthExpired as e:
                    acc.last_error = str(e) if "Codex 当前登录" in str(e) \
                        else "登录失效：" + qc.friendly_auth_error(str(e))
                except Exception as e:
                    acc.last_error = "查询失败：" + str(e)[:160]
                    traceback.print_exc()
                with self.store.lock:
                    try:
                        self.store.save()
                    except Exception:
                        pass
                self.bus.updated.emit(i)
            self.bus.finished.emit()

        threading.Thread(target=work, daemon=True).start()

    def on_updated(self, acc_id: str):
        self.busy.discard(acc_id)
        self.redraw()

    def on_finished(self):
        if not self.busy:
            self.b_refresh.setEnabled(True)
        self._live = self.live_id()
        self.redraw()

    # ------------------------------------------------ 添加账号
    def login_new(self):
        if self.login_flow and not self.login_flow.done.is_set():
            # 已有一个登录在等：沿用它，别作废（否则旧登录页回来会 state 不一致）
            self._open_login(self.login_flow.url)
            return
        flow = qc.LoginFlow()
        port_note = ""
        try:
            flow.start()
        except RuntimeError as e:
            port_note = f"（{e}；登录完请用「粘贴登录后的地址」）"
        self.login_flow = flow
        mode = self._open_login(flow.url)

        def wait():
            ok = flow.done.wait(600)
            flow.stop()
            if flow is not self.login_flow:
                return
            self.bus.login_done.emit(flow.result, flow.error or ("" if ok else "等了 10 分钟没完成登录，已取消"))

        threading.Thread(target=wait, daemon=True).start()
        if mode == "adspower":
            head = ("正在 AdsPower 已打开的环境里新开标签页到 ChatGPT 登录页（AdsPower 里要先「打开」一个环境），"
                    "登录要添加的号，登录完这里会自动出现。")
        elif mode == "copy":
            head = ("<b>登录链接已复制到剪贴板</b>：到 AdsPower 等虚拟浏览器的地址栏里粘贴（Ctrl+V）打开，登录要添加的号，"
                    "登录完这里会自动出现。")
        else:
            head = ("已在默认浏览器打开 ChatGPT 登录页，登录完成后这里会自动出现这个号。"
                    "想在别的浏览器（如 AdsPower）登录：点「复制登录链接」粘过去登录。")
        self.hint.setText(head + "那边登录完若显示打不开网页，把地址栏整串复制回来点「粘贴登录后的地址」。"
                          "（等待登录期间会占用 1455 端口，要在 Codex 里登录请先点「取消登录」。）" + port_note)
        self.hint.show()
        self.login_bar.show()

    def _open_login(self, url: str) -> str:
        """按设置打开登录页，返回实际用的方式：copy / browser / adspower。"""
        mode = login_mode(self.settings)
        if mode == "adspower":
            key = qc.unprotect_str(self.settings.get("ads_key_enc", ""))
            uid = self.settings.get("ads_profile", "")

            def work():
                try:
                    qc.open_in_adspower(url, key, uid)
                    self.bus.ads_done.emit("")
                except Exception as e:
                    self.bus.ads_done.emit(str(e))

            threading.Thread(target=work, daemon=True).start()
            return mode
        if mode == "browser":
            webbrowser.open(url)
            return mode
        QApplication.clipboard().setText(url)
        return "copy"

    def on_ads_done(self, err: str):
        if not err or not self.login_flow:
            return
        QApplication.clipboard().setText(self.login_flow.url)
        self.hint.setText(f"<span style='color:#b42318'>AdsPower 打开失败：{err}</span><br>"
                          "登录链接已复制到剪贴板，可以手动粘到 AdsPower 浏览器地址栏里打开。")

    def copy_login_url(self):
        if self.login_flow:
            QApplication.clipboard().setText(self.login_flow.url)
            self.notify_force("登录链接已复制", "粘贴到要用的浏览器地址栏里打开。")

    def paste_callback(self):
        flow = self.login_flow
        if not flow:
            return
        text, ok = QInputDialog.getText(self, "粘贴登录后的地址",
                                        "在那个浏览器登录完后，把地址栏整串地址复制到这里\n"
                                        "（以 http://localhost:1455/auth/callback?code= 开头）：")
        if not ok or not text.strip():
            return
        code, msg = flow.handle_pasted(text)
        if code != 200:
            tell(self, APP_NAME, msg.replace("<br>", "\n").replace("<small>", "").replace("</small>", ""))

    def cancel_login(self):
        flow = self.login_flow
        self.login_flow = None
        if flow:
            flow.stop()
        self.hint.hide()
        self.login_bar.hide()

    def on_login_done(self, tokens, err: str):
        self.login_flow = None
        self.hint.hide()
        self.login_bar.hide()
        if err or not tokens:
            tell(self, APP_NAME, f"登录没完成：{err or '未知错误'}")
            return
        self._add(tokens, "login")

    def _add(self, tokens: dict, source: str):
        try:
            acc, created = self.store.add_or_update(tokens, source)
        except Exception as e:
            tell(self, APP_NAME, str(e))
            return
        self.rebuild()
        self.refresh([acc.id])
        if not created:
            self.tray.showMessage(APP_NAME, f"{dn(acc)} 已存在，登录信息已更新", make_icon(), 4000)

    def import_codex(self):
        t = qc.read_codex_tokens()
        if not t:
            tell(self, APP_NAME, f"没读到 Codex 的登录信息：\n{qc.codex_auth_file()}\n\n"
                                                "请先在 Codex 里用 ChatGPT 账号登录。")
            return
        self._add(t, "codex")

    def import_file(self):
        p, _ = QFileDialog.getOpenFileName(self, "选择 auth.json", str(qc.codex_home()), "JSON (*.json)")
        if not p:
            return
        t = qc.read_codex_tokens(Path(p))
        if not t:
            tell(self, APP_NAME, "这个文件里没有 ChatGPT 登录令牌。")
            return
        self._add(t, "codex")

    # ------------------------------------------------ 切换 Codex 登录
    def switch_to(self, acc_id):
        if self.switching:
            return
        a = self._acc(acc_id)
        if a.last_error.startswith("登录失效"):
            tell(self, APP_NAME, f"「{dn(a)}」保存的登录已失效，先用「＋ 浏览器登录新账号」重新登录这个号再切换。")
            return
        running = bool(qc.codex_desktop_pids())
        msg = f"把 Codex 的登录切换到「{dn(a)}」{('（' + de(a) + '）') if a.email else ''}？\n\n"
        if running:
            msg += ("Codex 正在运行，会先关掉再自动重新打开。\n"
                    "正在跑的 Codex 任务会被中断，请确认没有要等的任务。\n\n")
        msg += ("切换前会自动备份原登录，可在「更多」里撤销。\n\n"
                "提示：以后换号都用这个按钮，别在 Codex 里点「退出登录」——"
                "退出登录会把这份登录作废，这里也得重新登录。")
        if not ask(self, "切换 Codex 账号", msg, "切换" + ("并重启 Codex" if running else "并打开 Codex")):
            return
        self.switching = True
        self.hint.setText(f"正在把 Codex 切换到「{dn(a)}」…")
        self.hint.show()
        self.redraw()

        def work():
            try:
                r = qc.switch_codex_to(self.store, a)
                self.bus.switch_done.emit(acc_id, r, "")
            except Exception as e:
                traceback.print_exc()
                self.bus.switch_done.emit(acc_id, "", str(e))

        threading.Thread(target=work, daemon=True).start()

    def on_switch_done(self, acc_id, result, err):
        self.switching = False
        self.hint.hide()
        self._live = self.live_id()
        self.redraw()
        a = next((x for x in self.store.accounts if x.id == acc_id), None)
        name = dn(a) if a else ""
        if err:
            tell(self, "切换失败", f"切换到「{name}」失败：\n{err}\n\nCodex 原来的登录没有被改动（或已备份，可在「更多」里撤销）。")
            return
        if result == "nostart":
            tell(self, APP_NAME, f"Codex 的登录已经切换到「{name}」，但没能自动打开 Codex。\n请手动点一下 Codex 图标打开，打开后就是这个号。")
            self.refresh([acc_id], quiet=True)
            return
        if result == "already":
            tell(self, APP_NAME, f"Codex 现在就是「{name}」，不用切换。")
            return
        self.notify_force(f"Codex 已切换到 {name}", "Codex 正在启动，稍等几秒。")
        self.refresh([acc_id], quiet=True)

    def notify_force(self, title, msg):
        self.tray.showMessage(title, msg, make_icon(), 5000)

    def undo_switch(self):
        baks = sorted(qc.BACKUP_DIR.glob("auth-*.dat"))
        if not baks:
            tell(self, APP_NAME, "还没有切换过，没有可撤销的备份。")
            return
        b = baks[-1]
        t = b.stem.replace("auth-", "")
        if not ask(self, "撤销切换", f"把 Codex 登录恢复成 {t[:4]}-{t[4:6]}-{t[6:8]} {t[9:11]}:{t[11:13]} 切换前的状态？\n"
                                     "Codex 会被关掉再重新打开。", "恢复"):
            return
        try:
            qc.stop_codex_desktop()
            qc.sync_live_into_store(self.store)
            qc.restore_codex_auth(b)
            b.rename(b.with_suffix(".restored"))
            try:
                qc.start_codex_desktop()
            except Exception:
                tell(self, APP_NAME, "已恢复 Codex 原登录，但没能自动打开 Codex，请手动点 Codex 图标打开。")
        except Exception as e:
            tell(self, "撤销失败", str(e))
            return
        self._live = self.live_id()
        self.redraw()
        self.notify_force("已恢复 Codex 原登录", "Codex 正在启动。")

    # ------------------------------------------------ 账号操作
    def _acc(self, acc_id):
        return next(a for a in self.store.accounts if a.id == acc_id)

    def rename(self, acc_id):
        a = self._acc(acc_id)
        name, ok = QInputDialog.getText(self, "改名", "显示名称：", text=a.name)
        if ok and name.strip():
            a.name = name.strip()
            self.store.save()
            self.redraw()

    def move(self, acc_id, d):
        self.store.move(acc_id, d)
        self.rebuild()

    def remove(self, acc_id):
        a = self._acc(acc_id)
        if ask(self, APP_NAME, f"从查看器里删除「{dn(a)}」？\n（只删本工具保存的登录，不影响 Codex）", "删除"):
            self.store.remove(acc_id)
            self.rebuild()

    # ------------------------------------------------ 设置 / 窗口
    def apply_settings(self):
        self.auto.start(int(self.settings["refresh_minutes"]) * 60 * 1000)

    def open_settings(self):
        d = SettingsDlg(self, self.settings)
        if d.exec():
            self.settings.update(d.values())
            qc.save_settings(self.settings)
            self.apply_settings()

    def show_normal(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e):
        if not self.quitting and self.settings.get("minimize_to_tray", True):
            e.ignore()
            self.hide()
            if not getattr(self, "_told", False):
                self._told = True
                self.tray.showMessage(APP_NAME, "已缩到右下角托盘，继续帮你盯着额度。右键托盘图标可退出。",
                                      make_icon(), 4000)
            return
        self.quit_app()

    def quit_app(self):
        self.quitting = True
        if self.login_flow:
            self.login_flow.stop()
        self.tray.hide()
        QApplication.quit()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(QSS)
    w = MainWin()
    if "--tray" not in sys.argv:
        w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
