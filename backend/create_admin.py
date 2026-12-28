#!/usr/bin/env python3
"""创建管理员/老师账号（备用工具，忘记管理员密码时在服务器上重置/建号）。

推荐用法（密码不进命令行，避免 ps/历史记录泄露，审查修复第4轮）：
  python3 create_admin.py <用户名> [显示名] [admin|teacher]
      交互输入密码（getpass 不回显，需输两次确认）
  CREATE_ADMIN_PASSWORD=... python3 create_admin.py <用户名> [显示名] [role]
      无交互终端（脚本/自动化）时用环境变量传密码

旧用法 `create_admin.py <用户名> <密码> <显示名> <role>` 仍兼容
（四参且第四参是 role 时按旧口径解析），但会打印弃用警告，
请尽快改用上面两种方式。已存在同名账号时更新密码/角色/显示名
并使旧会话失效。数据目录由 DATA_DIR 决定，与服务启动时保持一致。
"""
import getpass
import os
import sys

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from app import _clean_display, _valid_username, db, hash_pw, init_db, now  # noqa: E402

USAGE = ("用法：python3 create_admin.py <用户名> [显示名] [admin|teacher]\n"
         "密码交互输入，或用环境变量 CREATE_ADMIN_PASSWORD 传入")


def _read_password():
    env = os.environ.get("CREATE_ADMIN_PASSWORD", "")
    if env:
        return env
    if not sys.stdin.isatty():
        sys.exit("无交互终端：请用环境变量 CREATE_ADMIN_PASSWORD 传密码\n" + USAGE)
    pw = getpass.getpass("请输入新密码（不回显）：")
    if pw != getpass.getpass("再输一次确认："):
        sys.exit("两次输入的密码不一致，未做任何修改")
    return pw


def main(argv):
    args = argv[1:]
    if not args or len(args) > 4:
        sys.exit(USAGE)
    username = args[0].strip()
    password = None
    if len(args) == 4 and args[3] in ("admin", "teacher"):
        # 旧四参形式兼容：密码在命令行会进 ps/历史记录，明确警告
        print("警告：密码写在命令行里会被 ps 与历史记录看到，"
              "请改用交互输入或 CREATE_ADMIN_PASSWORD 环境变量",
              file=sys.stderr)
        password, display, role = args[1], args[2], args[3]
    else:
        display = args[1] if len(args) > 1 else username
        role = args[2] if len(args) > 2 else "admin"
        if len(args) == 3 and role not in ("admin", "teacher"):
            sys.exit(USAGE)
    if not _valid_username(username):
        sys.exit("用户名需 2–32 位，只能用字母、数字、中文和 ._-")
    if role not in ("admin", "teacher"):
        sys.exit("role 只能是 admin 或 teacher")
    if password is None:
        password = _read_password()
    if len(password) < (8 if role == "admin" else 6) or len(password) > 128:
        sys.exit(f"密码至少 {8 if role == 'admin' else 6} 位、最多 128 位")
    init_db()
    with db() as c:
        c.execute("INSERT INTO users(username,pass_hash,role,display_name,created_at) VALUES(?,?,?,?,?)"
                  " ON CONFLICT(username) DO UPDATE SET pass_hash=excluded.pass_hash, role=excluded.role,"
                  " display_name=excluded.display_name, active=1",
                  (username, hash_pw(password), role, _clean_display(display, username), now()))
        # 重置密码后旧会话全部失效，与页面改密/管理员重置口径一致
        uid = c.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()["id"]
        c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    print(f"账号 {username}（{role}）已创建/更新，旧登录会话已失效")


if __name__ == "__main__":
    main(sys.argv)
