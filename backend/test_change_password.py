#!/usr/bin/env python3
"""自助改密码回归：改密成功/旧密码失效/当前密码错误/新旧相同/
其他会话被踢当前会话保留/错误计入限流/管理员同样可用。

隔离数据目录，不耗额度。运行：python3 backend/test_change_password.py
"""
import os, pathlib, sys, tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-pw-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

A.init_db()
c = TestClient(A.app, raise_server_exceptions=False)
fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name
          + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def H(token):
    return {"Authorization": "Bearer " + token}


def login(u, p):
    r = c.post("/api/login", json={"username": u, "password": p})
    return r


# 建管理员 + 老师
r = c.post("/api/setup", json={"username": "admin1", "password": "adminpass1"})
check("首次设置建管理员", r.status_code == 200, r.text)
admin = r.json()["token"]
r = c.post("/api/admin/users", headers=H(admin), json={
    "username": "teacher1", "password": "teacherpass",
    "display_name": "王老师", "role": "teacher"})
check("建老师账号", r.status_code == 200, r.text)

# 老师两台设备登录
t1 = login("teacher1", "teacherpass").json()["token"]
t2 = login("teacher1", "teacherpass").json()["token"]

# 未登录改密 401
r = c.post("/api/me/password",
           json={"old_password": "teacherpass", "new_password": "newpass1"})
check("未登录改密被拒 401", r.status_code == 401, r.text)

# 当前密码错误：中文提示
r = c.post("/api/me/password", headers=H(t1),
           json={"old_password": "wrongpass", "new_password": "newpass1"})
check("当前密码错误被拒", r.status_code == 400
      and "原密码不对" in r.json().get("detail", ""), r.text)

# 新旧相同 / 太短
r = c.post("/api/me/password", headers=H(t1),
           json={"old_password": "teacherpass", "new_password": "teacherpass"})
check("新旧相同被拒", r.status_code == 400
      and "不能和原密码相同" in r.json().get("detail", ""), r.text)
r = c.post("/api/me/password", headers=H(t1),
           json={"old_password": "teacherpass", "new_password": "12345"})
check("新密码太短被拒", r.status_code == 400, r.text)

# 格式错误不计入限流：上面 1 次真错误 + 2 次格式错误后仍可正常改
r = c.post("/api/me/password", headers=H(t1),
           json={"old_password": "teacherpass", "new_password": "newpass1"})
check("改密成功", r.status_code == 200, r.text)

# 当前会话保留、其他会话失效
r = c.get("/api/tasks", headers=H(t1))
check("当前会话仍可用", r.status_code == 200, r.text)
r = c.get("/api/tasks", headers=H(t2))
check("其他设备会话失效", r.status_code == 401, r.text)

# 旧密码登录失败、新密码成功
check("旧密码登录失败", login("teacher1", "teacherpass").status_code == 401)
r = login("teacher1", "newpass1")
check("新密码登录成功", r.status_code == 200, r.text)
t1 = r.json()["token"]

# 当前密码错误计入限流：连错 10 次后 429（与登录共用表）
codes = []
for _ in range(11):
    codes.append(c.post("/api/me/password", headers=H(t1), json={
        "old_password": "guesspass", "new_password": "another1"}).status_code)
check("连错原密码触发限流 429", codes[-1] == 429 and 400 in codes, str(codes))
# 限流期间登录也被挡（共用失败表，防换接口继续猜）
check("限流期间登录同挡", login("teacher1", "newpass1").status_code == 429)
A._login_fails.clear()  # 测试内手动解限（IP+账号组合桶），继续后续用例

# 管理员同样可自助改密
r = c.post("/api/me/password", headers=H(admin),
           json={"old_password": "adminpass1", "new_password": "adminpass2"})
check("管理员改密成功", r.status_code == 200, r.text)
check("管理员旧密码失效", login("admin1", "adminpass1").status_code == 401)
check("管理员新密码可登录", login("admin1", "adminpass2").status_code == 200)

# 日志只记动作不记密码
log_text = pathlib.Path(os.environ["DATA_DIR"], "logs", "app.log") \
    .read_text(encoding="utf-8", errors="ignore")
check("日志有 password_changed", "action=password_changed" in log_text)
check("日志无密码明文", "newpass1" not in log_text
      and "teacherpass" not in log_text and "adminpass2" not in log_text)

print(f"\n{len(fails)} failures" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
