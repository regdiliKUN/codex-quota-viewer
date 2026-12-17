# SPDX-License-Identifier: AGPL-3.0-or-later
import os, sys, urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import quota_core as q
f = q.LoginFlow(); f.start()
print('paste junk  ->', f.handle_pasted('abc')[0])
print('wrong state ->', f.handle_pasted('http://localhost:1455/auth/callback?code=x&state=bad')[0])
print('no code     ->', f.handle_pasted('http://localhost:1455/auth/callback?state=' + f.state)[0])
print('user cancel ->', f.handle_pasted('http://localhost:1455/auth/callback?state=' + f.state + '&error=access_denied')[0], f.done.is_set())
g = q.LoginFlow()
try:
    g.start(); print('2nd server started?!')
except RuntimeError:
    print('port busy handled')
try:
    urllib.request.urlopen('http://127.0.0.1:1455/auth/callback?state=zz&code=1')
except urllib.error.HTTPError as e:
    print('http wrong state', e.code)
f.stop()
