# SPDX-License-Identifier: AGPL-3.0-or-later
"""测试：临时数据目录，种入当前 Codex 号 + 两个假号（只有缓存结果），截图后退出。"""
import os, sys, time, tempfile
os.environ["CODEX_QUOTA_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import quota_core as qc
from dataclasses import asdict
s = qc.Store()
s.add_or_update(qc.read_codex_tokens(), "codex")
now = time.time()
for name, used5, usedw, plan in (("备用号A", 100, 40, "plus"), ("备用号B", 30, 100, "pro")):
    a = qc.Account(id=name, name=name, email=f"{name}@example.com", account_id=name, plan=plan,
                   tokens={"access_token": "x", "account_id": name})
    a.last_usage = asdict(qc.Usage(fetched_at=now, plan=plan, windows=[
        qc.Window(used5, 18000, now + 3 * 3600 + 120), qc.Window(usedw, 604800, now + 2 * 86400 + 5000)]))
    s.accounts.append(a)
s.save()
import app
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
qa = QApplication(sys.argv); qa.setFont(QFont("Microsoft YaHei UI", 10)); qa.setStyleSheet(app.QSS)
from PySide6.QtCore import Qt
w = app.MainWin(); w.setAttribute(Qt.WA_ShowWithoutActivating); w.show()
# 假号不要真去查
orig = w.refresh
w.refresh = lambda ids=None, quiet=False: orig([i for i in (ids or [x.id for x in w.store.accounts]) if not i.startswith("备用")], quiet)
def shot():
    if os.environ.get("HIDE"): w.store.accounts[1].hidden=True; w.store.accounts[0].last_error="登录失效："+qc.friendly_auth_error("refresh_token_invalidated"); w.redraw()
    w.grab().save(sys.argv[1]); print("saved", [ (a.name, a.last_error) for a in w.store.accounts]); w.quit_app()
QTimer.singleShot(6000, shot)
qa.exec()
