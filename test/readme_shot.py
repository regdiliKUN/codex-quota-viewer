# SPDX-License-Identifier: AGPL-3.0-or-later
"""生成 README 用的截图：只用假账号数据，不读取本机任何真实登录。
用法：python test/readme_shot.py 输出.png
"""
import os
import sys
import tempfile
import time
from dataclasses import asdict

os.environ["CODEX_QUOTA_DATA"] = tempfile.mkdtemp()
os.environ["CODEX_HOME"] = tempfile.mkdtemp()  # 空的 Codex 目录：不读真实登录
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import quota_core as qc  # noqa: E402

now = time.time()
s = qc.Store()
demo = [
    ("work-main", "work-main@example.com", "team", 23, 41, False),
    ("backup-plus", "backup-plus@example.com", "plus", 100, 58, False),
    ("pro-100", "pro-100@example.com", "prolite", None, 12, False),
    ("side-project", "side-project@example.com", "plus", 0, 100, True),
]
for i, (name, email, plan, u5, uw, hidden) in enumerate(demo):
    a = qc.Account(id=f"demo{i}", name=name, email=email, account_id=f"demo{i}", plan=plan,
                   tokens={"access_token": "x", "account_id": f"demo{i}"}, hidden=hidden)
    wins = []
    if u5 is not None:
        wins.append(qc.Window(u5, 18000, now + 2 * 3600 + 900 * i))
    wins.append(qc.Window(uw, 604800, now + (i + 1) * 86400 + 3000))
    a.last_usage = asdict(qc.Usage(fetched_at=now, plan=plan, windows=wins))
    s.accounts.append(a)
s.save()

import app  # noqa: E402
from PySide6.QtCore import QTimer, Qt  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

qa = QApplication(sys.argv)
qa.setFont(QFont("Microsoft YaHei UI", 10))
qa.setStyleSheet(app.QSS)
w = app.MainWin()
w.refresh = lambda ids=None, quiet=False: None  # 不联网
w.setAttribute(Qt.WA_ShowWithoutActivating)
w.resize(900, 560)
w.show()


def shot():
    w.grab().save(sys.argv[1])
    w.quit_app()


QTimer.singleShot(1500, shot)
qa.exec()
