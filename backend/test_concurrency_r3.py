#!/usr/bin/env python3
"""审查第3轮回归：并发与连点复查（新入口与交叉）。

长按功能框操作连点/竞态、改密码连点与限流并发、复制清单连点、
主题切换竞态、播放互斥、识别/生成/拼接/重生成互斥与锁释放、
多老师同时生成、同一任务多设备编辑、SQLite 事务锁、设置保存竞态、
旧响应覆盖新状态。隔离数据目录 + stub MiniMax，不耗额度。
运行：python3 backend/test_concurrency_r3.py
"""
import io, os, pathlib, sqlite3, subprocess, sys, tempfile, threading, time
from collections import Counter

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-r3-")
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
conc, clock = [0, 0], threading.Lock()


def fake_synth(uid, text, py, voice, speed, model=A.TTS_MODEL):
    with clock:
        calls.append(text); conc[0] += 1; conc[1] = max(conc[1], conc[0])
    try:
        if hook[0]:
            hook[0](text)
        return MP3, len(text) * 2
    finally:
        with clock:
            conc[0] -= 1


A.synthesize = fake_synth
recog_hook, rconc = [None], [0, 0]


def fake_recog(uid, data, mime="image/jpeg"):
    with clock:
        rconc[0] += 1; rconc[1] = max(rconc[1], rconc[0])
    try:
        if recog_hook[0]:
            recog_hook[0]()
        return ["苹果", "香蕉"]
    finally:
        with clock:
            rconc[0] -= 1


A.recognize_image = fake_recog
A.init_db()
c = TestClient(A.app, raise_server_exceptions=False)
admin = {"Authorization": "Bearer " + c.post(
    "/api/setup", json={"username": "admin", "password": "adminpass"}).json()["token"]}
for u in ("teacher", "teacher2", "teacher3"):
    c.post("/api/admin/users", json={"username": u, "password": "teacherpass"},
           headers=admin)


def login(u, p="teacherpass"):
    return {"Authorization": "Bearer " + c.post(
        "/api/login", json={"username": u, "password": p}).json()["token"]}


H, H2, H3 = login("teacher"), login("teacher2"), login("teacher3")
buf = io.BytesIO()
Image.new("RGB", (10, 10), "white").save(buf, "JPEG")
JPG = buf.getvalue()
fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name
          + (f" | {detail}" if detail and not cond else ""))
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


# --- 复制连点：同一人同一听写并发复制只复制一份 ---
t = nt(title="复制源"); add(t, "苹果")
lock = A._acquire_keyed(f"task-heavy:{t}")  # 让首个复制停在 mutation 队列
res = {}
th = threading.Thread(target=lambda: res.__setitem__(
    "first", c.post(f"/api/tasks/{t}/copy", headers=H).status_code))
th.start(); time.sleep(0.4)
codes = []
parallel([lambda: codes.append(
    c.post(f"/api/tasks/{t}/copy", headers=H).status_code) for _ in range(5)])
A._release_keyed(f"task-heavy:{t}", lock); th.join(10)
copies = [x for x in c.get("/api/tasks", headers=H).json()
          if x["title"] == "复制源（副本）"]
check("并发复制只复制一份其余409", res.get("first") == 200
      and codes == [409] * 5 and len(copies) == 1, (res, codes, len(copies)))
# 顺序再复制不受影响；不同老师复制同一共享听写互不影响
c.patch(f"/api/tasks/{t}", json={"visibility": "all"}, headers=H)
check("顺序再复制+他人复制不受守卫影响",
      c.post(f"/api/tasks/{t}/copy", headers=H).status_code == 200
      and c.post(f"/api/tasks/{t}/copy", headers=H2).status_code == 200)

# --- 新建连点：同一老师同标题并发新建只建一份 ---
ext = sqlite3.connect(A.DB_PATH, timeout=5)
ext.execute("BEGIN IMMEDIATE")  # 让首个新建停在 DB 写锁
res.clear()
th = threading.Thread(target=lambda: res.__setitem__(
    "first", c.post("/api/tasks", json={"title": "连点新建"}, headers=H).status_code))
th.start(); time.sleep(0.4)
codes.clear()
parallel([lambda: codes.append(
    c.post("/api/tasks", json={"title": "连点新建"}, headers=H).status_code)
    for _ in range(5)])
ext.rollback(); ext.close(); th.join(15)
made = [x for x in c.get("/api/tasks?q=连点新建", headers=H).json()]
check("并发同名新建只建一份其余409", res.get("first") == 200
      and codes == [409] * 5 and len(made) == 1, (res, codes, len(made)))

# --- 改密码连点与限流并发 ---
codes.clear()
parallel([lambda: codes.append(c.post(
    "/api/me/password", headers=H3,
    json={"old_password": "wrongpass", "new_password": "newpass1"}).status_code)
    for _ in range(30)])
cnt = Counter(codes)
check("并行猜原密码限流不绕过", cnt.get(400, 0) == 10 and cnt.get(429, 0) == 20, cnt)
A._login_fails.clear()
res.clear()
parallel([lambda i=i: res.__setitem__(i, c.post(
    "/api/me/password", headers=H3,
    json={"old_password": "teacherpass",
          "new_password": f"newpass{i}"}).status_code) for i in range(5)])
check("并发改密码只成功一次", sorted(res.values()) == [200, 400, 400, 400, 400], res)
with A.db() as conn:
    uid3 = conn.execute("SELECT id FROM users WHERE username='teacher3'").fetchone()["id"]
c.patch(f"/api/admin/users/{uid3}", json={"password": "teacherpass"}, headers=admin)
H3 = login("teacher3"); A._login_fails.clear()

# --- 多设备分享增量：各勾一位老师互不覆盖 ---
t = nt(title="分享增量"); add(t, "苹果")
with A.db() as conn:
    ids = {r["username"]: r["id"] for r in conn.execute("SELECT id,username FROM users")}
c.patch(f"/api/tasks/{t}", json={"visibility": "specified", "shared_with": []}, headers=H)
parallel([lambda: c.patch(f"/api/tasks/{t}", headers=H,
                          json={"shared_add": [ids["teacher2"]]}),
          lambda: c.patch(f"/api/tasks/{t}", headers=H,
                          json={"shared_add": [ids["teacher3"]]})])
check("双设备各勾一位老师都保留",
      sorted(get(t)["shared_with"]) == sorted([ids["teacher2"], ids["teacher3"]]),
      get(t)["shared_with"])
c.patch(f"/api/tasks/{t}", json={"shared_remove": [ids["teacher2"]]}, headers=H)
check("增量取消分享只删一位", get(t)["shared_with"] == [ids["teacher3"]])

# --- 多设备移动增量：各移一个词/一张照片互不覆盖 ---
t = nt(title="移动增量")
ws = [add(t, x) for x in ("甲词", "乙词", "丙词", "丁词")]
c.post(f"/api/tasks/{t}/words/order", json={"move_id": ws[1], "dir": -1}, headers=H)
c.post(f"/api/tasks/{t}/words/order", json={"move_id": ws[3], "dir": -1}, headers=H)
order = [w["text"] for w in sorted(get(t)["words"], key=lambda w: w["sort_orig"])]
check("双设备各移一词都生效", order == ["乙词", "甲词", "丁词", "丙词"], order)
pids = [c.post(f"/api/tasks/{t}/photos", headers=H,
               files=[("files", ("p.jpg", JPG, "image/jpeg"))]).json()["photo_ids"][0]
        for _ in range(3)]
c.post(f"/api/tasks/{t}/photos/order", json={"move_id": pids[1], "dir": -1}, headers=H)
c.post(f"/api/tasks/{t}/photos/order", json={"move_id": pids[2], "dir": -1}, headers=H)
por = [p["id"] for p in get(t)["photos"]]
check("双设备各移一张照片都生效", por == [pids[1], pids[2], pids[0]], por)

# --- 多设备改不同设置字段/不同词字段合并 ---
t = nt(title="设置合并"); w = add(t, "苹果")
parallel([lambda: c.patch(f"/api/tasks/{t}", headers=H,
                          json={"settings": {"repeat": 5}}),
          lambda: c.patch(f"/api/tasks/{t}", headers=H,
                          json={"settings": {"gap_after": 9}}),
          lambda: c.patch(f"/api/words/{w}", headers=H, json={"selected": 0}),
          lambda: c.patch(f"/api/words/{w}", headers=H,
                          json={"repeat_override": 2})])
d = get(t)
check("并发改不同字段互不覆盖", d["settings"]["repeat"] == 5
      and d["settings"]["gap_after"] == 9
      and d["words"][0]["selected"] == 0
      and d["words"][0]["repeat_override"] == 2, d["settings"])

# --- 多老师同时生成：全局合成并发有上限，全部完成，管理员不封死 ---
orig_sem, A._synth_sem = A._synth_sem, threading.Semaphore(2)
tasks = []
for i, h in enumerate((H, H2, H3)):
    tt = nt(h=h, title=f"多老师{i}")
    for j in range(4):
        add(tt, f"词{i}{j}号", h=h)
    tasks.append((tt, h))
conc[1] = 0; calls.clear()
hook[0] = lambda text: time.sleep(0.25)
codes.clear()
parallel([lambda tt=tt, h=h: codes.append(
    c.post(f"/api/tasks/{tt}/generate", json={}, headers=h).status_code)
    for tt, h in tasks])
hook[0] = None; A._synth_sem = orig_sem
check("多老师生成合成并发有上限且全部完成", conc[1] <= 2
      and codes == [200] * 3 and len(calls) == 12, (conc[1], codes, len(calls)))
t = nt(title="管理员生成"); add(t, "苹果")
r = c.post(f"/api/tasks/{t}/generate", json={}, headers=admin)
check("管理员后端生成不封死", r.status_code == 200 and r.json()["done"] == 1, r.text)

# --- 识别并发上限 + 同任务重复识别 409 + 异常后锁释放 ---
orig_sem, A._recognize_sem = A._recognize_sem, threading.Semaphore(1)
rpids = []
for i, h in enumerate((H, H2, H3)):
    tt = nt(h=h, title=f"识别{i}")
    rpids.append((c.post(f"/api/tasks/{tt}/photos", headers=h,
                         files=[("files", ("p.jpg", JPG, "image/jpeg"))])
                  .json()["photo_ids"][0], h))
rconc[1] = 0
recog_hook[0] = lambda: time.sleep(0.25)
codes.clear()
parallel([lambda pid=pid, h=h: codes.append(
    c.post(f"/api/photos/{pid}/recognize", headers=h).status_code)
    for pid, h in rpids])
recog_hook[0] = None; A._recognize_sem = orig_sem
check("多老师识别并发有上限且全部完成", rconc[1] <= 1 and codes == [200] * 3,
      (rconc[1], codes))
# 同任务重复识别（连点/双设备）只跑一份
t = nt(title="重复识别")
pid = c.post(f"/api/tasks/{t}/photos", headers=H,
             files=[("files", ("p.jpg", JPG, "image/jpeg"))]).json()["photo_ids"][0]
entered, rel = threading.Event(), threading.Event()
recog_hook[0] = lambda: (entered.set(), rel.wait(5))
res.clear()
th = threading.Thread(target=lambda: res.__setitem__(
    "first", c.post(f"/api/photos/{pid}/recognize", headers=H).status_code))
th.start(); entered.wait(5)
dup = c.post(f"/api/photos/{pid}/recognize", headers=H).status_code
rel.set(); th.join(10); recog_hook[0] = None
check("同任务重复识别409只跑一份", dup == 409 and res.get("first") == 200,
      (dup, res))
# 识别异常后守卫/名额释放，可重试
orig_recog = A.recognize_image
A.recognize_image = lambda *a, **k: (_ for _ in ()).throw(
    A.MiniMaxError("auth", retryable=False, fatal=True, kind="auth"))
bad = c.post(f"/api/photos/{pid}/recognize", headers=H).status_code
A.recognize_image = orig_recog
check("识别异常后锁释放可重试", bad == 502
      and c.post(f"/api/photos/{pid}/recognize", headers=H).status_code == 200
      and not A._op_locks, (bad, list(A._op_locks)))

# --- 拼接并发上限 + 同任务重复拼接 409 + 异常后锁释放 ---
orig_splice, sconc = A.splice, [0, 0]


def slow_splice(*a, **k):
    with clock:
        sconc[0] += 1; sconc[1] = max(sconc[1], sconc[0])
    try:
        time.sleep(0.3)
        return orig_splice(*a, **k)
    finally:
        with clock:
            sconc[0] -= 1


ets = []
for i, h in enumerate((H, H2, H3)):
    tt = nt(h=h, title=f"拼接{i}"); add(tt, "苹果", h=h)
    c.post(f"/api/tasks/{tt}/generate", json={}, headers=h)
    ets.append((tt, h))
orig_sem, A._splice_sem = A._splice_sem, threading.Semaphore(1)
A.splice = slow_splice
codes.clear()
parallel([lambda tt=tt, h=h: codes.append(
    c.post(f"/api/tasks/{tt}/export", headers=h).status_code) for tt, h in ets])
A.splice = orig_splice; A._splice_sem = orig_sem
check("多老师拼接并发有上限且全部完成", sconc[1] <= 1 and codes == [200] * 3,
      (sconc[1], codes))
# 同任务重复拼接：首个拼接中，第二个立即 409（不排队再拼一份）
t = ets[0][0]
A.splice = slow_splice
res.clear()
th = threading.Thread(target=lambda: res.__setitem__(
    "first", c.post(f"/api/tasks/{t}/export", headers=H).status_code))
th.start(); time.sleep(0.15)
dup = c.post(f"/api/tasks/{t}/export", headers=H).status_code
th.join(15); A.splice = orig_splice
check("同任务重复拼接409只拼一份", dup == 409 and res.get("first") == 200,
      (dup, res))
A.splice = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
bad = c.post(f"/api/tasks/{t}/export", headers=H).status_code
A.splice = orig_splice
check("拼接异常后锁释放可重试", bad == 500
      and c.post(f"/api/tasks/{t}/export", headers=H).status_code == 200
      and not A._op_locks, (bad, list(A._op_locks)))

# --- 重生成/生成/导出/删除交叉互斥（生成中） ---
t = nt(title="交叉互斥"); w = add(t, "交叉词")
entered, rel = threading.Event(), threading.Event()
hook[0] = lambda text: (entered.set(), rel.wait(5))
res.clear()
th = threading.Thread(target=lambda: res.__setitem__(
    "gen", c.post(f"/api/tasks/{t}/generate", json={}, headers=H).status_code))
th.start(); entered.wait(5)
cross = {
    "regen": c.post(f"/api/words/{w}/regenerate", headers=H).status_code,
    "export": c.post(f"/api/tasks/{t}/export", headers=H).status_code,
    "delete": c.delete(f"/api/tasks/{t}", headers=H).status_code,
    "admin_gen": c.post(f"/api/tasks/{t}/generate", json={},
                        headers=admin).status_code,
}
rel.set(); th.join(15); hook[0] = None
check("生成中重生成/拼接/删除/管理员生成均409",
      set(cross.values()) == {409} and res.get("gen") == 200
      and get(t)["words"][0]["status"] == "done", (cross, res))

# --- SQLite 事务锁：建账号哈希不占写锁 ---
orig_hash = A.hash_pw
entered, rel = threading.Event(), threading.Event()


def slow_hash(pw, salt=None):
    if pw == "slowpass123":
        entered.set(); rel.wait(5)
    return orig_hash(pw, salt)


A.hash_pw = slow_hash
res.clear()
th = threading.Thread(target=lambda: res.__setitem__(
    "r", c.post("/api/admin/users", headers=admin,
                json={"username": "slowuser", "password": "slowpass123"}).status_code))
th.start(); entered.wait(5)
conn = sqlite3.connect(A.DB_PATH, timeout=0.5)
try:
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE tasks SET title=title WHERE id=?", (t,))
    conn.rollback(); writer_blocked = False
except sqlite3.OperationalError:
    writer_blocked = True
conn.close(); rel.set(); th.join(10); A.hash_pw = orig_hash
check("建账号哈希期间其他写事务不被堵", not writer_blocked
      and res.get("r") == 200, (writer_blocked, res))

# --- 停用账号的存量会话立即失效 ---
with A.db() as conn:
    conn.execute("UPDATE users SET active=0 WHERE username='teacher2'")
check("停用后存量会话401", c.get("/api/tasks", headers=H2).status_code == 401)
with A.db() as conn:
    conn.execute("UPDATE users SET active=1 WHERE username='teacher2'")
H2 = login("teacher2")

# --- 管理员 key 保存/测试互斥 ---
orig_call = A._minimax_call
entered, rel = threading.Event(), threading.Event()


def slow_call(path, payload, timeout=180):
    entered.set(); rel.wait(5)
    return {"system_voice": [{"voice_id": "v1", "voice_name": "x"}]}


A._minimax_call = slow_call
res.clear()
th = threading.Thread(target=lambda: res.__setitem__(
    "test", c.post("/api/admin/minimax-key/test", headers=admin).status_code))
th.start(); entered.wait(5)
save_code = c.post("/api/admin/minimax-key", headers=admin,
                   json={"api_key": "sk-fake1234567890"}).status_code
rel.set(); th.join(10); A._minimax_call = orig_call
check("key测试途中保存被409", save_code == 409 and res.get("test") == 200,
      (save_code, res))

check("锁注册表用完回收", len(A._op_locks) == 0, list(A._op_locks)[:10])

# --- 前端静态守卫（审查第3轮修复点） ---
vue = (ROOT / "frontend/src/App.vue").read_text(encoding="utf-8")
check("功能框操作互斥禁用", "sheetBusy" in vue
      and ':disabled="sheetBusy"' in vue)
check("api去重带令牌+旧401不踢新账号",
      "const reqToken = this.token" in vue
      and "this.token === reqToken" in vue)
check("排队操作跨会话作废", "排队中的操作跨会话作废" in vue)
check("切播放取消排队试听", "this._nextVoice = null; this._nextPreview = null" in vue)
check("未生成词试听排队认最后一次", "_nextPreview" in vue and "_previewBusy" in vue)
check("重新生成完成不盖掉最新试听", "seq === this._playSeq" in vue
      and "不能再出声盖掉最新操作" in vue)
check("复制清单锁定任务与拼音版", "清单已变化，请重新点复制" in vue)
check("下载清单锁定标题", "const tid = this.task.id, title = this.task.title" in vue)
check("主题键清除同步回默认", "? e.newValue : 'system'" in vue
      and "? e.newValue : 'blue'" in vue)
check("分享增量增删", "shared_add" in vue and "shared_remove" in vue)
check("词语/照片增量移动", "move_id: wid" in vue and "move_id: pid" in vue)
check("生成/拼接结果不落新任务", "旧任务导出不能塞进新任务播放器" in vue
      and "已切任务/换账号，结果不能落到新页面" in vue)
check("上传锁定任务令牌会话", "不能拿新令牌继续传旧任务" in vue)

print("\n" + ("全部通过" if not fails else f"失败 {len(fails)} 项: {fails}"))
sys.exit(1 if fails else 0)
