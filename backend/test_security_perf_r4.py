#!/usr/bin/env python3
"""审查修复第4轮回归：安全隐私与性能。

覆盖：登录 IP+账号组合限流/IP 总量/验密并发上限与伪造 XFF、
改密码同口径、音色试听白名单+限速、任务列表 SQL 过滤分页与索引、
用量归档、存量照片 XMP 剥离、越界输入矩阵、create_admin 密码
不进命令行、首次设置令牌。隔离数据目录 + stub MiniMax，不耗额度。
运行：python3 backend/test_security_perf_r4.py
"""
import io, os, pathlib, subprocess, sys, tempfile, threading, time
from datetime import datetime, timedelta, timezone

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-test-r4-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
synth = []
A.synthesize = lambda uid, text, py, voice, speed, model=A.TTS_MODEL: (
    synth.append((text, voice, speed)), (MP3, len(text) * 2))[1]
A.recognize_image = lambda uid, data, mime="image/jpeg": ["苹果"]
A._minimax_call = lambda path, payload, timeout=60: {
    "system_voice": [{"voice_id": "cached_voice", "voice_name": "缓存音色"}]}
A.init_db()
c = TestClient(A.app, raise_server_exceptions=False)
# peer 为回环 = 同机 Caddy 反代，XFF 最后一项才是真实客户端 IP
proxy = TestClient(A.app, raise_server_exceptions=False,
                   client=("127.0.0.1", 50000))
fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name
          + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def login(client, u, p="teacherpass", ip=None):
    h = {"X-Forwarded-For": ip} if ip else {}
    return client.post("/api/login", json={"username": u, "password": p},
                       headers=h)


# ---- 首次设置令牌（可选启用）----
A.SETUP_TOKEN = "setup-secret-token"
st = c.get("/api/setup/status").json()
check("setup 状态报告需令牌", st["need_setup"] and st["setup_token_required"], st)
check("无令牌建管理员被拒", c.post("/api/setup", json={
    "username": "admin", "password": "adminpass"}).status_code == 403)
check("错令牌建管理员被拒", c.post("/api/setup", json={
    "username": "admin", "password": "adminpass",
    "setup_token": "wrong"}).status_code == 403)
r = c.post("/api/setup", json={"username": "admin", "password": "adminpass",
                               "setup_token": "setup-secret-token"})
check("对令牌建管理员成功", r.status_code == 200, r.text)
admin = {"Authorization": "Bearer " + r.json()["token"]}
# 已建号后反复打 setup 不再做耗时哈希（不白占 PBKDF2）
hash_calls = []
_orig_hash = A.hash_pw
A.hash_pw = lambda pw, salt=None: (hash_calls.append(1), _orig_hash(pw, salt))[1]
codes = [c.post("/api/setup", json={"username": "evil1",
                                    "password": "evilpass1"}).status_code
         for _ in range(3)]
A.hash_pw = _orig_hash
check("已建号 setup 409 且不哈希", codes == [409] * 3 and not hash_calls,
      (codes, hash_calls))
A.SETUP_TOKEN = ""
for u in ("owner", "other", "shared"):
    c.post("/api/admin/users", json={"username": u, "password": "teacherpass",
                                     "display_name": u}, headers=admin)
with A.db() as conn:
    ids = {r["username"]: r["id"]
           for r in conn.execute("SELECT id,username FROM users")}

# ---- 登录限流：直连伪造 XFF 轮换绕不过 ----
A._login_fails.clear()
for i in range(10):
    login(c, "owner", "wrongpass", ip=f"10.0.0.{i}")
check("直连伪造XFF轮换仍被限流",
      login(c, "owner", ip="10.0.9.9").status_code == 429)
A._login_fails.clear()
check("清限流后正常登录", login(c, "owner").status_code == 200)

# ---- 可信反代：攻击者 IP 猜错不锁老师本人 IP ----
A._login_fails.clear()
for i in range(10):  # 伪造前缀轮换，最后一项（Caddy 追加）不变
    login(proxy, "owner", "wrongpass", ip=f"9.9.9.{i}, 1.2.3.4")
check("攻击者IP被组合限流",
      login(proxy, "owner", ip="1.2.3.4").status_code == 429)
check("老师本人IP不受影响可登录",
      login(proxy, "owner", ip="5.6.7.8").status_code == 200)
# 正常输错几次不受影响，成功后组合桶清零
for _ in range(3):
    login(proxy, "other", "wrongpass", ip="5.6.7.8")
check("输错3次后仍可登录",
      login(proxy, "other", ip="5.6.7.8").status_code == 200)
# 轮换用户名刷 dummy 验密：单 IP 总量封顶 60
A._login_fails.clear()
codes = [login(proxy, f"ghost{i}", "wrongpass", ip="1.2.3.4").status_code
         for i in range(65)]
check("轮换用户名被IP总量限流",
      codes[:60] == [401] * 60 and codes[60:] == [429] * 5, codes)
check("IP总量限流不波及他人IP",
      login(proxy, "owner", ip="5.6.7.8").status_code == 200)

# ---- 全局验密并发上限 ----
A._login_fails.clear()
saved_sem = A._verify_sem
A._verify_sem = threading.BoundedSemaphore(1)
A._verify_sem.acquire()
t0 = time.time()
r = login(c, "owner")
check("验密并发满时429不排队占CPU", r.status_code == 429, r.status_code)
A._verify_sem.release()
A._verify_sem = saved_sem
check("并发限流不计失败、恢复后可登录",
      login(c, "owner").status_code == 200)

# ---- 改密码与登录同口径 ----
A._login_fails.clear()
tok = login(proxy, "owner", ip="5.6.7.8").json()["token"]
H_owner = {"Authorization": "Bearer " + tok}
codes = [proxy.post("/api/me/password", headers={**H_owner,
                    "X-Forwarded-For": "1.2.3.4"},
                    json={"old_password": "guesspass",
                          "new_password": "another1"}).status_code
         for _ in range(11)]
check("改密码猜原密码限流", codes[-1] == 429 and 400 in codes, codes)
check("改密码限流只挡攻击者IP登录",
      login(proxy, "owner", ip="1.2.3.4").status_code == 429
      and login(proxy, "owner", ip="5.6.7.8").status_code == 200)
A._login_fails.clear()
H = {u: {"Authorization": "Bearer " + login(c, u).json()["token"]}
     for u in ("owner", "other", "shared")}

# ---- 音色试听白名单 + 限速 ----
synth.clear()
r = c.post("/api/voices/preview", json={"voice_id": "evil_voice_x"},
           headers=H["owner"])
check("编造音色试听400且不合成", r.status_code == 400 and not synth,
      (r.status_code, synth))
r = c.post("/api/voices/preview", json={"voice_id": "presenter_female"},
           headers=H["owner"])
check("精选音色试听可用", r.status_code == 200, r.text)
A._save_voices_cache([{"voice_id": "cached_voice", "voice_name": "缓存音色"}])
r = c.post("/api/voices/preview", json={"voice_id": "cached_voice"},
           headers=H["owner"])
check("缓存系统音色试听可用", r.status_code == 200, r.text)
tid_voice = c.post("/api/tasks", json={"title": "音色白名单"},
                   headers=H["owner"]).json()["id"]
r = c.patch(f"/api/tasks/{tid_voice}",
            json={"settings": {"voice_id": "evil_voice_x"}},
            headers=H["owner"])
check("设置改编造音色400", r.status_code == 400, r.status_code)
r = c.patch(f"/api/tasks/{tid_voice}",
            json={"settings": {"voice_id": "cached_voice"}},
            headers=H["owner"])
check("设置改缓存系统音色可用", r.status_code == 200, r.text[:200])
A._preview_hits[ids["owner"]] = [time.time()] * A._PREVIEW_LIMIT
r = c.post("/api/voices/preview", json={"voice_id": "presenter_female"},
           headers=H["owner"])
check("试听超限速429", r.status_code == 429, r.status_code)
A._preview_hits.clear()
r = c.post("/api/voices/preview",
           content=b'{"voice_id":"presenter_female","speed":NaN}',
           headers={**H["owner"], "Content-Type": "application/json"})
check("试听语速NaN不500", r.status_code in (400, 422), r.status_code)
r = c.post("/api/voices/preview",
           content=b'{"voice_id":"presenter_female","speed":1e400}',
           headers={**H["owner"], "Content-Type": "application/json"})
check("试听语速无穷大不500", r.status_code in (400, 422), r.status_code)

# ---- 任务列表 SQL 过滤 + 分页 ----
tid = c.post("/api/tasks", json={"title": "私密100%听写"},
             headers=H["owner"]).json()["id"]
wid = c.post(f"/api/tasks/{tid}/words", json={"text": "苹果"},
             headers=H["owner"]).json()["id"]
stid = c.post("/api/tasks", json={"title": "共享听写"},
              headers=H["owner"]).json()["id"]
c.patch(f"/api/tasks/{stid}", json={"visibility": "specified",
        "shared_with": [ids["shared"]]}, headers=H["owner"])
atid = c.post("/api/tasks", json={"title": "全员听写"},
              headers=H["owner"]).json()["id"]
c.patch(f"/api/tasks/{atid}", json={"visibility": "all"}, headers=H["owner"])
other_titles = [t["title"] for t in c.get("/api/tasks", headers=H["other"]).json()]
shared_titles = [t["title"] for t in c.get("/api/tasks", headers=H["shared"]).json()]
check("列表SQL可见过滤", "私密100%听写" not in other_titles
      and "全员听写" in other_titles and "共享听写" not in other_titles
      and "共享听写" in shared_titles, (other_titles, shared_titles))
r = c.get("/api/tasks", params={"q": "100%"}, headers=H["owner"]).json()
check("搜索%按字面匹配", [t["title"] for t in r] == ["私密100%听写"], r)
with A.db() as conn:  # 直插 5 条分页样本，updated_at 递减
    for i in range(5):
        conn.execute(
            "INSERT INTO tasks(owner_id,title,settings,created_at,updated_at)"
            " VALUES(?,?,?,?,?)",
            (ids["owner"], f"分页{i}", "{}", A.now(),
             f"2026-01-0{5 - i}T00:00:00+00:00"))
pages = []
for off in (0, 2, 4):
    pages += [t["title"] for t in c.get(
        "/api/tasks", params={"q": "分页", "limit": 2, "offset": off},
        headers=H["owner"]).json()]
check("分页limit/offset不重不漏",
      pages == [f"分页{i}" for i in range(5)], pages)
r = c.get("/api/tasks", params={"limit": 999999, "offset": -5},
          headers=H["owner"])
check("分页参数越界钳制不500", r.status_code == 200
      and len(r.json()) <= 200, r.status_code)
# 每用户任务上限（防刷库，不误伤：阈值调到当前量验证拦截逻辑）
with A.db() as conn:
    n_owner = conn.execute("SELECT COUNT(*) n FROM tasks WHERE owner_id=?",
                           (ids["owner"],)).fetchone()["n"]
saved_cap = A.MAX_TASKS_PER_USER
A.MAX_TASKS_PER_USER = n_owner
check("任务数达上限新建被拦",
      c.post("/api/tasks", json={"title": "超限"},
             headers=H["owner"]).status_code == 400)
A.MAX_TASKS_PER_USER = saved_cap
check("任务上限远高于真实用量", saved_cap >= 5000, saved_cap)
# 索引齐备
with A.db() as conn:
    idx = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'")}
check("关键索引已建", {"idx_tasks_owner_updated", "idx_words_clip_key",
      "idx_usage_created", "idx_words_task"} <= idx, idx)

# ---- 用量：上海日期界 + 旧数据归档 ----
today_cn = (datetime.now(timezone.utc) + timedelta(hours=8)).date()
boundary = datetime(today_cn.year, today_cn.month, today_cn.day,
                    tzinfo=timezone.utc) - timedelta(hours=8) \
    + timedelta(minutes=30)  # 上海今日 00:30
old = datetime.now(timezone.utc) - timedelta(days=500)
with A.db() as conn:
    conn.execute("INSERT INTO usage_log(user_id,kind,chars,calls,created_at)"
                 " VALUES(?,?,?,?,?)",
                 (ids["owner"], "tts", 111, 1, boundary.isoformat()))
    conn.execute("INSERT INTO usage_log(user_id,kind,chars,calls,created_at)"
                 " VALUES(?,?,?,?,?)",
                 (ids["owner"], "tts", 999, 3, old.isoformat()))
summ = A.usage_summary(ids["owner"])
check("用量今日按上海日期界", summ["today"].get("tts", {}).get("chars", 0) >= 111
      and summ["month"].get("tts", {}).get("chars", 0) < 999, summ)
n = A._archive_old_usage()
with A.db() as conn:
    arch = conn.execute("SELECT COALESCE(SUM(chars),0) s FROM usage_log_archive"
                        ).fetchone()["s"]
    left_old = conn.execute("SELECT COUNT(*) n FROM usage_log"
                            " WHERE created_at<?",
                            ((datetime.now(timezone.utc)
                              - timedelta(days=400)).isoformat(),)
                            ).fetchone()["n"]
check("旧用量归档汇总并删明细", n >= 1 and arch >= 999 and left_old == 0,
      (n, arch, left_old))
check("归档幂等", A._archive_old_usage() == 0)

# ---- 存量照片 XMP 剥离 ----
def jpeg_with_xmp():
    buf = io.BytesIO()
    Image.new("RGB", (30, 20), "white").save(buf, "JPEG")
    jpg = buf.getvalue()
    xmp = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
           b'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
           b'<rdf:Description rdf:about="" '
           b'xmlns:exif="http://ns.adobe.com/exif/1.0/" '
           b'exif:GPSLatitude="34,45.0N"/></rdf:RDF></x:xmpmeta>')
    payload = b"http://ns.adobe.com/xap/1.0/\x00" + xmp
    seg = b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    return jpg[:2] + seg + jpg[2:]


xmp_jpg = A.PHOTO_DIR / "xmp-test.jpg"
xmp_jpg.write_bytes(jpeg_with_xmp())
buf = io.BytesIO()
Image.new("RGB", (30, 20), "white").save(buf, "WEBP", xmp=b"<x:xmpmeta>gps</x:xmpmeta>")
xmp_webp = A.PHOTO_DIR / "xmp-test.webp"
xmp_webp.write_bytes(buf.getvalue())
buf = io.BytesIO()
Image.new("RGB", (30, 20), "white").save(buf, "JPEG")
clean_jpg = A.PHOTO_DIR / "clean-test.jpg"
clean_jpg.write_bytes(buf.getvalue())
clean_bytes = clean_jpg.read_bytes()
broken = A.PHOTO_DIR / "broken-test.jpg"
broken.write_bytes(b"http://ns.adobe.com/xap/1.0/ not a real jpeg")
broken_bytes = broken.read_bytes()
cleaned = A.strip_photo_metadata()
check("XMP照片被重编码剥离", cleaned >= 2
      and b"xmpmeta" not in xmp_jpg.read_bytes()
      and b"GPSLatitude" not in xmp_jpg.read_bytes()
      and b"xmpmeta" not in xmp_webp.read_bytes(), cleaned)
check("剥离后照片可打开", Image.open(xmp_jpg).size == (30, 20)
      and Image.open(xmp_webp).size == (30, 20))
check("无元数据照片不动", clean_jpg.read_bytes() == clean_bytes)
check("坏图剥离失败保留原图", broken.read_bytes() == broken_bytes)
check("二次剥离无重复降质", A.strip_photo_metadata() == 0)

# ---- 越界输入矩阵（500 -> 400/404/钳制）----
cs = A.clean_settings({"repeat": float("inf"), "speed": float("nan"),
                       "gap_after": 1e400, "segment_size": "9" * 5000,
                       "intro_gap": float("-inf")})
check("clean_settings无穷大/NaN保留原值",
      cs["repeat"] == 3 and cs["speed"] == 0.9 and cs["gap_after"] == 5.0
      and cs["segment_size"] == 40 and cs["intro_gap"] == 2.0, cs)
cs = A.clean_settings({"repeat": 99, "speed": 99})
check("clean_settings有限越界仍钳制", cs["repeat"] == 5 and cs["speed"] == 2, cs)
r = c.patch(f"/api/tasks/{tid}",
            content=b'{"settings":{"repeat":1e400,"speed":NaN}}',
            headers={**H["owner"], "Content-Type": "application/json"})
check("设置无穷大/NaN接口不500", r.status_code == 200, r.status_code)
HUGE = "9" * 25
for name, resp in (
        ("任务id超int64", c.get(f"/api/tasks/{HUGE}", headers=H["owner"])),
        ("词语id超int64", c.patch(f"/api/words/{HUGE}", json={"selected": 0},
                                   headers=H["owner"])),
        ("照片id超int64", c.delete(f"/api/photos/{HUGE}", headers=H["owner"])),
        ("导出id超int64", c.get(f"/api/exports/{HUGE}/file", headers=H["owner"])),
        ("用户id超int64", c.patch(f"/api/admin/users/{HUGE}",
                                   json={"active": 0}, headers=admin)),
        ("词条id超int64", c.delete(f"/api/wordbook/{HUGE}", headers=admin))):
    check(name + "回404不500", resp.status_code == 404, resp.status_code)
r = c.post(f"/api/tasks/{tid}/words",
           json={"text": "香蕉", "sort_dict": 10 ** 30}, headers=H["owner"])
check("超大sort_dict钳制不500", r.status_code == 200, r.text)
with A.db() as conn:
    sd = conn.execute("SELECT sort_dict FROM words WHERE id=?",
                      (r.json()["id"],)).fetchone()["sort_dict"]
check("sort_dict已钳到词数上限内", sd is not None and sd <= A.MAX_WORDS_PER_TASK, sd)
r = c.post(f"/api/tasks/{tid}/words",
           json={"text": "橘子", "after_id": 10 ** 30}, headers=H["owner"])
check("超大after_id回400", r.status_code == 400, r.status_code)
r = c.post(f"/api/tasks/{tid}/words",
           json={"text": "橘子", "photo_id": 10 ** 30}, headers=H["owner"])
check("超大photo_id回400", r.status_code == 400, r.status_code)
r = c.patch(f"/api/tasks/{tid}", json={
    "visibility": "specified",
    "shared_with": ["9" * 5000, 10 ** 30, ids["shared"], True, "abc"]},
    headers=H["owner"])
check("超长数字共享id不500且只留合法", r.status_code == 200
      and r.json()["shared_with"] == [ids["shared"]],
      (r.status_code, r.text[:200]))
r = c.patch(f"/api/words/{wid}",
            content=b'{"pause_override":NaN}',
            headers={**H["owner"], "Content-Type": "application/json"})
check("pause_override NaN不500且不设", r.status_code == 200
      and r.json()["pause_override"] is None, r.text[:200])
r = c.patch(f"/api/words/{wid}",
            content=b'{"pause_override":1e400}',
            headers={**H["owner"], "Content-Type": "application/json"})
check("pause_override无穷大不500且不设", r.status_code == 200
      and r.json()["pause_override"] is None, r.text[:200])
r = c.post(f"/api/tasks/{tid}/generate", json={"word_ids": [10 ** 30]},
           headers=H["owner"])
check("生成word_ids超大不500", r.status_code == 200, r.status_code)
r = c.post(f"/api/tasks/{tid}/words/order",
           json={"move_id": 10 ** 30, "dir": 1}, headers=H["owner"])
check("词语排序move_id超大回400", r.status_code == 400, r.status_code)
r = c.post(f"/api/tasks/{tid}/photos/order",
           json={"move_id": 10 ** 30, "dir": 1}, headers=H["owner"])
check("照片排序move_id超大回400", r.status_code == 400, r.status_code)

# ---- create_admin：密码不进命令行 ----
env = {**os.environ, "CREATE_ADMIN_PASSWORD": "envpass123"}
r = subprocess.run([sys.executable, "backend/create_admin.py",
                    "envteacher", "环境老师", "teacher"],
                   cwd=str(pathlib.Path(__file__).resolve().parent.parent),
                   env=env, capture_output=True, text=True)
check("create_admin环境变量建号", r.returncode == 0
      and login(c, "envteacher", "envpass123").status_code == 200,
      (r.returncode, r.stdout, r.stderr))
r = subprocess.run([sys.executable, "backend/create_admin.py",
                    "legacyteacher", "legacypass", "旧老师", "teacher"],
                   cwd=str(pathlib.Path(__file__).resolve().parent.parent),
                   env={k: v for k, v in os.environ.items()
                        if k != "CREATE_ADMIN_PASSWORD"},
                   capture_output=True, text=True)
check("create_admin旧四参兼容并警告", r.returncode == 0
      and "警告" in r.stderr
      and login(c, "legacyteacher", "legacypass").status_code == 200,
      (r.returncode, r.stdout, r.stderr))
r = subprocess.run([sys.executable, "backend/create_admin.py", "nopwteacher"],
                   cwd=str(pathlib.Path(__file__).resolve().parent.parent),
                   env={k: v for k, v in os.environ.items()
                        if k != "CREATE_ADMIN_PASSWORD"},
                   capture_output=True, text=True, stdin=subprocess.DEVNULL)
check("create_admin无终端无环境变量明确报错", r.returncode != 0
      and "CREATE_ADMIN_PASSWORD" in (r.stdout + r.stderr),
      (r.returncode, r.stdout, r.stderr))
# 交互 getpass 路径（monkeypatch，不真开终端）
import create_admin as CA  # noqa: E402
os.environ.pop("CREATE_ADMIN_PASSWORD", None)
answers = iter(["interactive1", "interactive1"])
CA.getpass.getpass = lambda prompt="": next(answers)
orig_isatty = sys.stdin.isatty
sys.stdin.isatty = lambda: True
try:
    CA.main(["create_admin.py", "ttyteacher", "交互老师", "teacher"])
finally:
    sys.stdin.isatty = orig_isatty
check("create_admin交互输入建号",
      login(c, "ttyteacher", "interactive1").status_code == 200)

print(f"\n{len(fails)} failures: {fails}" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
