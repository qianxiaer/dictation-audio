#!/usr/bin/env python3
"""审查第3轮回归：并发与竞态。隔离数据目录 + stub MiniMax，不耗额度。

运行：python3 backend/test_concurrency.py（需 fastapi/httpx/Pillow/ffmpeg）
"""
import io, json, os, pathlib, sqlite3, subprocess, sys, tempfile, threading, time
from collections import Counter

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-test3-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

A.RETRY_DELAY = 0
MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
calls, hook = [], [None]


def fake_synth(uid, text, py, voice, speed, model=A.TTS_MODEL):
    calls.append(text)
    if hook[0]:
        hook[0](text)
    if text == "额度词":
        raise A.QuotaError("quota")
    return MP3, len(text) * 2


A.synthesize = fake_synth
recog_hook = [None]


def fake_recog(uid, data, mime="image/jpeg"):
    if recog_hook[0]:
        recog_hook[0]()
    return ["苹果", "香蕉"]


A.recognize_image = fake_recog
A.init_db()
c = TestClient(A.app, raise_server_exceptions=False)
admin = {"Authorization": "Bearer " + c.post(
    "/api/setup", json={"username": "admin", "password": "adminpass"}).json()["token"]}
c.post("/api/admin/users", json={"username": "admin2", "password": "adminpass",
                                 "role": "admin"}, headers=admin)
for u in ("teacher", "teacher2"):
    c.post("/api/admin/users", json={"username": u, "password": "teacherpass"}, headers=admin)


def login(u, p="teacherpass"):
    return {"Authorization": "Bearer " + c.post(
        "/api/login", json={"username": u, "password": p}).json()["token"]}


H, H2, HA2 = login("teacher"), login("teacher2"), login("admin2", "adminpass")
buf = io.BytesIO()
Image.new("RGB", (10, 10), "white").save(buf, "JPEG")
JPG = buf.getvalue()
fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def nt(h=H, title="t"):
    return c.post("/api/tasks", json={"title": title}, headers=h).json()["id"]


def add(t, x, h=H):
    return c.post(f"/api/tasks/{t}/words", json={"text": x}, headers=h).json().get("id")


def get(t, h=H):
    return c.get(f"/api/tasks/{t}", headers=h).json()


def parallel(fns):
    ths = [threading.Thread(target=f) for f in fns]
    [t.start() for t in ths]
    [t.join(30) for t in ths]


# --- id 永不复用：迟到请求不能打到新任务/新词 ---
t1 = nt(); w1 = add(t1, "苹果")
c.delete(f"/api/tasks/{t1}", headers=H)
t2 = nt(title="new"); w2 = add(t2, "香蕉")
check("任务/词语id删除后不复用", t2 > t1 and w2 > w1, (t1, t2, w1, w2))

# --- 等待互斥锁期间任务/词被删：404 不是 500 ---
t = nt(); add(t, "苹果")
lock = A._acquire_keyed(f"task-heavy:{t}")
res = {}
th = threading.Thread(target=lambda: res.__setitem__(
    "r", c.patch(f"/api/tasks/{t}", json={"title": "x"}, headers=H).status_code))
th.start(); time.sleep(0.3)
with A.db() as conn:
    conn.execute("DELETE FROM words WHERE task_id=?", (t,))
    conn.execute("DELETE FROM tasks WHERE id=?", (t,))
A._release_keyed(f"task-heavy:{t}", lock); th.join(10)
check("等待锁期间任务被删改设置404", res.get("r") == 404, res)

t = nt(); a = add(t, "苹"); add(t, "果")
lock = A._acquire_keyed(f"task-heavy:{t}")
res.clear()
th = threading.Thread(target=lambda: res.__setitem__(
    "r", c.post(f"/api/words/{a}/merge-next", headers=H).status_code))
th.start(); time.sleep(0.3)
with A.db() as conn:
    conn.execute("DELETE FROM words WHERE id=?", (a,))
A._release_keyed(f"task-heavy:{t}", lock); th.join(10)
check("等待锁期间词被删合并404", res.get("r") == 404, res)

# 上传途中任务被删：不插无主照片行、不留孤儿文件、不报成功
t = nt()
lock = A._acquire_keyed(f"task-heavy:{t}")
res.clear(); before_files = {p.name for p in A.PHOTO_DIR.iterdir()}
th = threading.Thread(target=lambda: res.__setitem__(
    "r", c.post(f"/api/tasks/{t}/photos",
                files=[("files", ("p.jpg", JPG, "image/jpeg"))], headers=H).status_code))
th.start(); time.sleep(0.5)
with A.db() as conn:
    conn.execute("DELETE FROM tasks WHERE id=?", (t,))
A._release_keyed(f"task-heavy:{t}", lock); th.join(10)
with A.db() as conn:
    orphan = conn.execute("SELECT COUNT(*) n FROM photos WHERE task_id=?", (t,)).fetchone()["n"]
check("上传途中任务被删404无孤儿", res.get("r") == 404 and orphan == 0
      and {p.name for p in A.PHOTO_DIR.iterdir()} == before_files, (res, orphan))

# --- 过期清理 vs 导出/编辑 ---
t = nt(); add(t, "苹果")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
c.post(f"/api/tasks/{t}/export", headers=H)
with A.db() as conn:
    conn.execute("UPDATE tasks SET files_expire_at='2000-01-01' WHERE id=?", (t,))
orig_splice, started, release = A.splice, threading.Event(), threading.Event()


def slow_splice(*a, **k):
    started.set(); release.wait(5)
    return orig_splice(*a, **k)


A.splice = slow_splice
res.clear()
th = threading.Thread(target=lambda: res.__setitem__(
    "exp", c.post(f"/api/tasks/{t}/export", headers=H).status_code))
th.start(); started.wait(5)
A.cleanup_expired()  # 导出拼接途中清理必须跳过
mid = get(t)
release.set(); th.join(10); A.splice = orig_splice
d = get(t)
check("清理不撞导出拼接", res.get("exp") == 200 and len(mid["exports"]) == 1
      and d["status"] == "exported" and d["words"][0]["status"] == "done"
      and d["words"][0]["clip_key"], (res, mid["exports"], d["words"][0]))
# 编辑顺延过期：刚编辑的旧任务不被清理删照片/导出
with A.db() as conn:
    conn.execute("UPDATE tasks SET files_expire_at='2000-01-01' WHERE id=?", (t,))
c.patch(f"/api/tasks/{t}", json={"title": "刚编辑"}, headers=H)
A.cleanup_expired()
check("编辑顺延过期不被清理", len(get(t)["exports"]) == 1)
# 并发清理只跑一份、不报错
with A.db() as conn:
    conn.execute("UPDATE tasks SET files_expire_at='2000-01-01' WHERE id=?", (t,))
parallel([A.cleanup_expired, A.cleanup_expired, A.cleanup_expired])
check("并发清理结果一致", get(t)["status"] == "draft" and not get(t)["exports"])

# --- 并行登录不能绕过限流 ---
c.post("/api/admin/users", json={"username": "victim", "password": "victimpass"}, headers=admin)
codes = []
parallel([lambda: codes.append(c.post(
    "/api/login", json={"username": "victim", "password": "wrongpass"}).status_code)
    for _ in range(30)])
cnt = Counter(codes)
check("并行爆破限流不绕过", cnt.get(401, 0) <= 10 and cnt.get(429, 0) >= 20, cnt)

# --- 重置密码后迟到登录不能建会话 ---
c.post("/api/admin/users", json={"username": "victim2", "password": "oldpass123"}, headers=admin)
with A.db() as conn:
    vid = conn.execute("SELECT id FROM users WHERE username='victim2'").fetchone()["id"]
orig_check, entered, rel = A.check_pw, threading.Event(), threading.Event()


def slow_check(pw, stored):
    r = orig_check(pw, stored)
    if pw == "oldpass123":
        entered.set(); rel.wait(5)
    return r


A.check_pw = slow_check
res.clear()
th = threading.Thread(target=lambda: res.__setitem__(
    "login", c.post("/api/login",
                    json={"username": "victim2", "password": "oldpass123"}).status_code))
th.start(); entered.wait(5)
c.patch(f"/api/admin/users/{vid}", json={"password": "newpass123"}, headers=admin)
rel.set(); th.join(10); A.check_pw = orig_check
with A.db() as conn:
    nsess = conn.execute("SELECT COUNT(*) n FROM sessions WHERE user_id=?", (vid,)).fetchone()["n"]
check("重置密码后迟到旧密码登录被拒", res.get("login") == 401 and nsess == 0, (res, nsess))

# --- 两位管理员同时停用对方，启用管理员不清零 ---
with A.db() as conn:
    ids = {r["username"]: r["id"] for r in
           conn.execute("SELECT id,username FROM users WHERE role='admin'")}
res.clear()
parallel([lambda: res.__setitem__("a1", c.patch(
    f"/api/admin/users/{ids['admin2']}", json={"active": 0}, headers=admin).status_code),
    lambda: res.__setitem__("a2", c.patch(
    f"/api/admin/users/{ids['admin']}", json={"active": 0}, headers=HA2).status_code)])
with A.db() as conn:
    n_admin = conn.execute(
        "SELECT COUNT(*) n FROM users WHERE role='admin' AND active=1").fetchone()["n"]
    conn.execute("UPDATE users SET active=1 WHERE role='admin'")
# 停用即注销会话（审查第4轮）：重新启用后旧令牌不复活，管理员重新登录
admin = login("admin", "adminpass")
# 输家可能报 400（最后一个管理员）或 401（自己已被停用、会话失效），都不能成功
check("并发停用管理员不清零", n_admin == 1
      and sorted(res.values())[0] == 200 and sorted(res.values())[1] in (400, 401),
      (res, n_admin))

# --- 并发升共享只有一条共享词条 ---
t = nt(); w = add(t, "错词x")
c.patch(f"/api/words/{w}", json={"text": "正词x"}, headers=H)
with A.db() as conn:
    bid = conn.execute(
        "SELECT id FROM wordbook WHERE kind='word' AND wrong='错词x'").fetchone()["id"]
codes.clear()
parallel([lambda: codes.append(
    c.post(f"/api/wordbook/{bid}/promote", headers=admin).status_code) for _ in range(10)])
with A.db() as conn:
    n_shared = conn.execute(
        "SELECT COUNT(*) n FROM wordbook WHERE scope='shared' AND kind='word'"
        " AND wrong='错词x'").fetchone()["n"]
check("并发升共享只有一条", n_shared == 1 and set(codes) == {200}, (n_shared, codes))

# --- 重复词额度熔断只打一次接口（等 clip 锁的等待者不再逐个重试） ---
t = nt()
for _ in range(4):
    add(t, "额度词")
calls.clear()
hook[0] = lambda text: time.sleep(0.5) if text == "额度词" else None
r = c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
hook[0] = None
check("重复词熔断只合成一次", calls.count("额度词") == 1 and r.json()["quota"] == 4,
      (calls, r.json()))

# --- 两位老师同时生成同词只合成一次 ---
t1, t2 = nt(), nt(h=H2)
add(t1, "同词合成"); add(t2, "同词合成", h=H2)
calls.clear()
hook[0] = lambda text: time.sleep(0.5) if text == "同词合成" else None
parallel([lambda: c.post(f"/api/tasks/{t1}/generate", json={}, headers=H),
          lambda: c.post(f"/api/tasks/{t2}/generate", json={}, headers=H2)])
hook[0] = None
check("跨任务同词并发只合成一次", calls.count("同词合成") == 1
      and get(t1)["words"][0]["status"] == "done"
      and get(t2, H2)["words"][0]["status"] == "done", calls)

# --- 拼接途中片段被重新合成：旧 trim 不被删、拼接不失败 ---
t = nt(); add(t, "桃子")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
w = get(t)["words"][0]
clip = A.CLIP_DIR / f"{w['clip_key']}.mp3"
old_trim = A.trim_clip(clip)
orig_silence = A.silence_mp3


def replace_clip_mid_splice(s):
    # 模拟另一任务 force 重新合成同一片段（原子替换文件）
    tmp = clip.with_suffix(".regen.tmp")
    tmp.write_bytes(MP3)
    tmp.replace(clip)
    return orig_silence(s)


A.silence_mp3 = replace_clip_mid_splice
try:
    A.splice([w], A.DEFAULT_SETTINGS, "", "", 1, A.EXPORT_DIR / "mid-splice.mp3")
    splice_ok = True
except Exception as e:
    splice_ok = False
    print("splice fail", e)
A.silence_mp3 = orig_silence
check("拼接途中片段被替换不失败", splice_ok and old_trim.exists())

# --- 音色列表过期多端同时打开只刷新一次 ---
A._save_voices_cache([{"voice_id": "old", "voice_name": "旧"}])
with A.db() as conn:
    cache = json.loads(conn.execute(
        "SELECT value FROM settings WHERE key='voices_cache'").fetchone()["value"])
    cache["updated_at"] = "2000-01-01T00:00:00+00:00"
    conn.execute("UPDATE settings SET value=? WHERE key='voices_cache'", (json.dumps(cache),))
vcalls, orig_call = [], A._minimax_call


def slow_voices(p, pl, timeout=180):
    vcalls.append(1); time.sleep(0.4)
    return {"system_voice": [{"voice_id": "v1", "voice_name": "x"}]}


A._minimax_call = slow_voices
codes.clear()
parallel([lambda: codes.append(c.get("/api/voices/all", headers=admin).status_code)
          for _ in range(6)])
A._minimax_call = orig_call
check("音色缓存过期惊群只刷一次", len(vcalls) == 1 and set(codes) == {200}, (vcalls, codes))

# --- 分段导出拼接期间只见旧导出，不见新旧混合 ---
t = nt()
for x in ("词语一", "词语二", "词语三", "词语四", "词语五", "词语六"):
    add(t, x)
c.patch(f"/api/tasks/{t}", json={"settings": {"segment_on": True, "segment_size": 5}},
        headers=H)
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
c.post(f"/api/tasks/{t}/export", headers=H)
seen = []
orig_splice = A.splice


def spy_splice(seg, settings, intro, outro, uid, out):
    seen.append(len(get(t)["exports"]))
    return orig_splice(seg, settings, intro, outro, uid, out)


A.splice = spy_splice
c.post(f"/api/tasks/{t}/export", headers=H)
A.splice = orig_splice
check("分段导出原子可见", seen == [2, 2] and len(get(t)["exports"]) == 2, seen)

# --- 识别中状态对外可见 ---
t = nt()
pid = c.post(f"/api/tasks/{t}/photos",
             files=[("files", ("p.jpg", JPG, "image/jpeg"))], headers=H).json()["photo_ids"][0]
entered, rel = threading.Event(), threading.Event()
recog_hook[0] = lambda: (entered.set(), rel.wait(5))
th = threading.Thread(target=lambda: c.post(f"/api/photos/{pid}/recognize", headers=H))
th.start(); entered.wait(5)
mid_status = get(t)["photos"][0]["status"]
rel.set(); th.join(10); recog_hook[0] = None
check("识别中状态可见且完成回done", mid_status == "recognizing"
      and get(t)["photos"][0]["status"] == "done", mid_status)

# --- 双端重复删照片：第二次 404 ---
r1 = c.delete(f"/api/photos/{pid}", headers=H)
r2 = c.delete(f"/api/photos/{pid}", headers=H)
check("重复删照片第二次404", r1.status_code == 200 and r2.status_code == 404,
      (r1.status_code, r2.status_code))

# --- 锁注册表不泄漏 ---
check("锁注册表用完回收", len(A._op_locks) == 0, list(A._op_locks)[:10])

# --- 存量库迁移：旧 schema 无 AUTOINCREMENT + 共享词条重复 + recognizing 卡住 ---
old_db = pathlib.Path(tempfile.mkdtemp(prefix="dict-old-")) / "app.db"
conn = sqlite3.connect(old_db)
conn.executescript("""
CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, pass_hash TEXT,
 role TEXT DEFAULT 'teacher', display_name TEXT, active INTEGER DEFAULT 1, created_at TEXT);
CREATE TABLE tasks(id INTEGER PRIMARY KEY, owner_id INTEGER, title TEXT, settings TEXT,
 visibility TEXT DEFAULT 'private', shared_with TEXT DEFAULT '[]',
 status TEXT DEFAULT 'draft', created_at TEXT, updated_at TEXT, files_expire_at TEXT);
CREATE TABLE photos(id INTEGER PRIMARY KEY, task_id INTEGER, filename TEXT, sort INTEGER,
 status TEXT DEFAULT 'pending', error TEXT, word_count INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE words(id INTEGER PRIMARY KEY, task_id INTEGER, photo_id INTEGER, text TEXT,
 pinyin TEXT, polyphone TEXT, selected INTEGER DEFAULT 1, repeat_override INTEGER,
 pause_override REAL, status TEXT DEFAULT 'pending', clip_key TEXT,
 modified INTEGER DEFAULT 0, suspect INTEGER DEFAULT 0, auto_corrected INTEGER DEFAULT 0,
 original_text TEXT, sort_orig INTEGER, sort_dict INTEGER, segment_no INTEGER DEFAULT 1);
CREATE TABLE wordbook(id INTEGER PRIMARY KEY, scope TEXT, owner_id INTEGER, kind TEXT,
 wrong TEXT, correct TEXT, reading TEXT, hits INTEGER DEFAULT 0, created_by INTEGER,
 created_at TEXT, updated_at TEXT, UNIQUE(scope, owner_id, kind, wrong));
CREATE TABLE exports(id INTEGER PRIMARY KEY, task_id INTEGER, filename TEXT,
 segment_no INTEGER, created_at TEXT);
INSERT INTO users VALUES(1,'admin','x','admin','管理员',1,'2026-01-01');
INSERT INTO tasks VALUES(5,1,'旧任务','{}','private','[]','draft','2026-01-01','2026-01-01',NULL);
INSERT INTO photos VALUES(7,5,'p.jpg',0,'recognizing',NULL,0,'2026-01-01');
INSERT INTO words VALUES(9,5,7,'苹果','[]','{}',1,NULL,NULL,'pending',NULL,0,0,0,NULL,0,0,1);
INSERT INTO wordbook VALUES(1,'shared',NULL,'word','错','旧正',NULL,0,NULL,'2026-01-01','2026-01-01');
INSERT INTO wordbook VALUES(2,'shared',NULL,'word','错','新正',NULL,0,NULL,'2026-01-02','2026-01-02');
""")
conn.commit(); conn.close()
main_db = A.DB_PATH
A.DB_PATH = old_db
try:
    A.init_db()
    A.init_db()  # 幂等
    with A.db() as cc:
        title = cc.execute("SELECT title FROM tasks WHERE id=5").fetchone()["title"]
        photo_status = cc.execute("SELECT status FROM photos WHERE id=7").fetchone()["status"]
        shared = [r["correct"] for r in cc.execute(
            "SELECT correct FROM wordbook WHERE scope='shared' AND wrong='错'")]
        cc.execute("DELETE FROM tasks WHERE id=5")
        cur = cc.execute("INSERT INTO tasks(owner_id,title) VALUES(1,'新任务')")
        new_id = cur.lastrowid
    check("存量库迁移保数据+id不复用+共享去重+识别状态复位",
          title == "旧任务" and new_id > 5 and shared == ["新正"]
          and photo_status == "done", (title, new_id, shared, photo_status))
finally:
    A.DB_PATH = main_db
    A.init_db()

print("\n" + ("全部通过" if not fails else f"失败 {len(fails)} 项: {fails}"))
sys.exit(1 if fails else 0)
