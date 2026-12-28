#!/usr/bin/env python3
"""审查修复第1轮回归：资源生命周期。

照片解码并发封顶与 PIL/UploadFile 显式关闭、片段缓存定期淘汰
（引用保护/近期试听保护/孤儿与 trim/忙碌跳过/单轮上限）、
MiniMax 响应大小与总时长上限及 HTTPError 关闭、db() PRAGMA 失败
关连接、usage_summary rollback 失败不跳过 close、splice 列表文件
写失败不留孤儿、ffmpeg 输出封顶。隔离数据目录 + stub，不耗额度。
运行：python3 backend/test_resource_lifecycle_r1.py
"""
import asyncio, hashlib, io, json, os, pathlib, subprocess, sys, tempfile
import threading, time, urllib.error
from datetime import datetime, timedelta, timezone

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-res1-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi import HTTPException, UploadFile  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

A.RETRY_DELAY = 0
MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
A.synthesize = lambda uid, text, py, voice, speed, model=A.TTS_MODEL: (MP3, len(text) * 2)
A.init_db()
c = TestClient(A.app, raise_server_exceptions=False)
fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name
          + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


admin = {"Authorization": "Bearer " + c.post(
    "/api/setup", json={"username": "admin", "password": "adminpass"}).json()["token"]}
c.post("/api/admin/users", json={"username": "owner", "password": "teacherpass",
                                 "display_name": "owner"}, headers=admin)
token = c.post("/api/login", json={"username": "owner",
                                   "password": "teacherpass"}).json()["token"]
H = {"Authorization": "Bearer " + token}
tid = c.post("/api/tasks", json={"title": "资源测试"}, headers=H).json()["id"]

# ---- 1. 照片解码并发封顶 + PIL 显式关闭 ----
active, max_active, made_imgs, made_convs = [0], [0], [], []
clock = threading.Lock()


class FakeConv:
    def __init__(self):
        self.closed = False
        made_convs.append(self)

    def save(self, buf, fmt, **kw):
        buf.write(b"fake-image")

    def close(self):
        self.closed = True


class FakeImg:
    size, mode = (100, 100), "RGB"

    def __init__(self):
        self.closed = False
        made_imgs.append(self)

    def thumbnail(self, size):
        pass

    def convert(self, mode):
        return FakeConv()

    def close(self):
        self.closed = True


orig_open_checked, orig_sem = A._open_image_checked, A._image_decode_sem


def slow_open(data, expect_format=None):
    with clock:
        active[0] += 1
        max_active[0] = max(max_active[0], active[0])
    time.sleep(0.15)
    with clock:
        active[0] -= 1
    return FakeImg()


A._open_image_checked = slow_open
A._image_decode_sem = threading.Semaphore(1)
threads = [threading.Thread(target=A.clean_upload_image, args=(b"x", ".jpg"))
           for _ in range(4)]
[t.start() for t in threads]
[t.join(10) for t in threads]
A._open_image_checked, A._image_decode_sem = orig_open_checked, orig_sem
check("解码信号量=1 时并发解码不超1", max_active[0] == 1, max_active)
check("解码后原图与转换图都显式关闭",
      len(made_imgs) == 4 and all(i.closed for i in made_imgs)
      and len(made_convs) == 4 and all(i.closed for i in made_convs))

# 真图路径不回归：RGBA PNG 保留透明、识别压缩压到 1600
buf = io.BytesIO()
Image.new("RGBA", (2000, 100), (255, 0, 0, 128)).save(buf, "PNG")
cleaned = A.clean_upload_image(buf.getvalue(), ".png")
with Image.open(io.BytesIO(cleaned)) as im:
    check("RGBA PNG 清洗后仍带透明且长边1600",
          im.mode == "RGBA" and max(im.size) == 1600, (im.mode, im.size))
data, mime = A.compress_image(buf.getvalue())
with Image.open(io.BytesIO(data)) as im:
    check("识别图压缩长边1600", max(im.size) == 1600 and mime == "image/jpeg")

# _open_image_checked 失败路径关图
class HugeImg:
    format, size = "JPEG", (10000, 10000)
    closed = False

    def close(self):
        self.closed = True


huge = HugeImg()
orig_pil_open = Image.open
Image.open = lambda *a, **k: huge
try:
    A._open_image_checked(b"x", "JPEG")
    raised = False
except HTTPException:
    raised = True
finally:
    Image.open = orig_pil_open
check("超像素图被拒且图已关闭", raised and huge.closed)

# ---- 2. UploadFile 任一路径显式关闭 ----
jpg_buf = io.BytesIO()
Image.new("RGB", (100, 80), "white").save(jpg_buf, "JPEG")
JPG = jpg_buf.getvalue()


class TrackingUpload(UploadFile):
    closed = False

    async def close(self):
        self.closed = True
        await super().close()


f_ok = TrackingUpload(io.BytesIO(JPG), filename="a.jpg")
out = asyncio.run(A.upload_photos(tid, [f_ok], "Bearer " + token))
check("上传成功且 UploadFile 已关闭", bool(out["photo_ids"]) and f_ok.closed)

f_good = TrackingUpload(io.BytesIO(JPG), filename="a.jpg")
f_bad = TrackingUpload(io.BytesIO(b"not-an-image"), filename="b.jpg")
try:
    asyncio.run(A.upload_photos(tid, [f_good, f_bad], "Bearer " + token))
    raised = False
except HTTPException:
    raised = True
check("上传校验失败两文件都关闭", raised and f_good.closed and f_bad.closed)

f_auth = TrackingUpload(io.BytesIO(JPG), filename="a.jpg")
try:
    asyncio.run(A.upload_photos(tid, [f_auth], "Bearer bad-token"))
    raised = False
except HTTPException:
    raised = True
check("上传鉴权失败文件也关闭", raised and f_auth.closed)

# ---- 3. MiniMax 响应大小/总时长上限、HTTPError 关闭 ----
os.environ["MINIMAX_API_KEY"] = "test-key"
orig_opener = A.urllib.request.build_opener
orig_cap = A._MINIMAX_MAX_RESPONSE_BYTES


class FakeResp:
    def __init__(self, chunks, delay=0):
        self.chunks, self.delay, self.closed = list(chunks), delay, False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def read1(self, n):
        if self.delay:
            time.sleep(self.delay)
        return self.chunks.pop(0) if self.chunks else b""

    def close(self):
        self.closed = True


def fake_opener(resp=None, err=None):
    class Opener:
        def open(self, req, timeout=None):
            if err:
                raise err
            return resp
    return lambda *a, **k: Opener()


resp = FakeResp([b"x" * 600] * 3)
A.urllib.request.build_opener = fake_opener(resp=resp)
A._MINIMAX_MAX_RESPONSE_BYTES = 1024
try:
    A._minimax_call("/v1/t2a_v2", {}, timeout=10)
    err = None
except A.MiniMaxError as e:
    err = e
check("MiniMax 超大响应被拒不重试且连接关闭",
      err is not None and not err.retryable and resp.closed)

resp = FakeResp([b"{}"] * 10, delay=0.2)
A.urllib.request.build_opener = fake_opener(resp=resp)
A._MINIMAX_MAX_RESPONSE_BYTES = orig_cap
started = time.time()
try:
    A._minimax_call("/v1/t2a_v2", {}, timeout=0.35)
    err = None
except A.MiniMaxError as e:
    err = e
check("MiniMax 慢滴流总时长封顶且连接关闭",
      err is not None and err.kind == "network" and resp.closed
      and time.time() - started < 2, time.time() - started)


class TrackingBytesIO(io.BytesIO):
    closed_flag = False

    def close(self):
        self.closed_flag = True
        super().close()


fp = TrackingBytesIO(json.dumps(
    {"base_resp": {"status_code": 1004, "status_msg": "bad key"}}).encode())
http_err = urllib.error.HTTPError("https://x", 401, "unauthorized", {}, fp)
A.urllib.request.build_opener = fake_opener(err=http_err)
try:
    A._minimax_call("/v1/t2a_v2", {}, timeout=10)
    err = None
except A.MiniMaxError as e:
    err = e
check("HTTPError 正常错误体仍分类且已关闭",
      err is not None and err.kind == "auth" and fp.closed_flag)

fp = TrackingBytesIO(b"x" * 5000)
http_err = urllib.error.HTTPError("https://x", 429, "too many", {}, fp)
A.urllib.request.build_opener = fake_opener(err=http_err)
A._MINIMAX_MAX_RESPONSE_BYTES = 1024
try:
    A._minimax_call("/v1/t2a_v2", {}, timeout=10)
    err = None
except A.QuotaError as e:
    err = e
check("HTTPError 超大错误体按状态码分类且已关闭",
      err is not None and fp.closed_flag)
A.urllib.request.build_opener = orig_opener
A._MINIMAX_MAX_RESPONSE_BYTES = orig_cap
del os.environ["MINIMAX_API_KEY"]

# ---- 4. db() PRAGMA 失败关连接；usage_summary rollback 失败不跳过 close ----
orig_connect = A.sqlite3.connect


class PragmaFailConn:
    closed = False

    def execute(self, sql):
        raise RuntimeError("pragma boom")

    def close(self):
        self.closed = True


pf = PragmaFailConn()
A.sqlite3.connect = lambda *a, **k: pf
try:
    A.db()
    raised = False
except RuntimeError:
    raised = True
finally:
    A.sqlite3.connect = orig_connect
check("db() PRAGMA 抛错时连接已关闭", raised and pf.closed)

orig_db = A.db


class RollbackFailConn:
    closed = False

    def execute(self, sql, args=()):
        class Cur:
            def fetchall(self):
                return []
        return Cur()

    def rollback(self):
        raise RuntimeError("rollback boom")

    def close(self):
        self.closed = True


rf = RollbackFailConn()
A.db = lambda: rf
try:
    A.usage_summary(1)
    raised = False
except RuntimeError:
    raised = True
finally:
    A.db = orig_db
check("usage_summary rollback 抛错不跳过 close", raised and rf.closed)

# ---- 5. splice 列表文件写失败不留孤儿；ffmpeg 输出封顶 ----
settings = dict(A.DEFAULT_SETTINGS, intro_on=False, outro_on=False)
out_path = A.EXPORT_DIR / "splice-fail.mp3"
orig_write_text = pathlib.Path.write_text


def bad_write_text(self, data, *a, **k):
    if self.suffix == ".txt":
        orig_write_text(self, data, *a, **k)
        raise OSError("disk full")
    return orig_write_text(self, data, *a, **k)


pathlib.Path.write_text = bad_write_text
try:
    A.splice([], settings, "", "", 1, out_path)
    raised = False
except OSError:
    raised = True
finally:
    pathlib.Path.write_text = orig_write_text
leftovers = [p.name for p in A.EXPORT_DIR.glob("splice-fail*")]
check("splice 列表写失败不留孤儿文件", raised and not leftovers, leftovers)

orig_run = A.subprocess.run
seen_args = []


def fake_run(args, **kw):
    seen_args.extend(args)
    pathlib.Path(args[-1]).write_bytes(MP3)
    return subprocess.CompletedProcess(args, 0, b"", b"")


A.subprocess.run = fake_run
try:
    A._run_ffmpeg(["-i", "x"], A.CLIP_DIR / "ff-args.tmp.mp3", timeout=60)
finally:
    A.subprocess.run = orig_run
check("ffmpeg 带 -nostats/-loglevel error 封顶输出",
      "-nostats" in seen_args and "error" in seen_args, seen_args)

# ---- 6. 片段缓存淘汰 ----
def key_of(label):
    return hashlib.sha256(label.encode()).hexdigest()[:32]


def iso_days_ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def make_clip(label, age_days, row=True, trim_age=None, key=None):
    key = key or key_of(label)
    path = A.CLIP_DIR / f"{key}.mp3"
    path.write_bytes(MP3)
    old = time.time() - age_days * 86400
    os.utime(path, (old, old))
    if row:
        with A.db() as conn:
            conn.execute("INSERT OR REPLACE INTO clip_cache VALUES(?,?,?,?,?)",
                         (key, path.name, 4, iso_days_ago(age_days), A.TTS_MODEL))
    trim = None
    if trim_age is not None:
        trim = A.CLIP_DIR / f"{key}-trim-1-2.mp3"
        trim.write_bytes(MP3)
        t = time.time() - trim_age * 86400
        os.utime(trim, (t, t))
    return key, path, trim


def row_exists(key):
    with A.db() as conn:
        return conn.execute("SELECT 1 FROM clip_cache WHERE cache_key=?",
                            (key,)).fetchone() is not None


with A.db() as conn:
    task_settings = A.clean_settings(json.loads(conn.execute(
        "SELECT settings FROM tasks WHERE id=?", (tid,)).fetchone()["settings"]))

unref_old = make_clip("unref-old", 40, trim_age=40)
unref_recent = make_clip("unref-recent", 1)
# 近期试听：文件旧但命中刷新过 created_at（1 天前）→ 不删
preview_used = make_clip("preview-used", 40)
with A.db() as conn:
    conn.execute("UPDATE clip_cache SET created_at=? WHERE cache_key=?",
                 (iso_days_ago(1), preview_used[0]))
# 被词引用（存的 clip_key）+ 其旧 trim
ref_word = make_clip("ref-word", 40, trim_age=40)
# 被词期望 key 引用（clip_key 为空、缓存可复用）
expected_key = A.clip_key("期望词", ["qī", "wàng", "cí"],
                          task_settings["voice_id"], task_settings["speed"])
ref_expected = make_clip("ref-expected", 40, key=expected_key)
# 被片头引用
intro_key = A.clip_key(task_settings["intro_text"], None,
                       task_settings["voice_id"], task_settings["speed"])
ref_intro = make_clip("ref-intro", 40, key=intro_key)
with A.db() as conn:
    conn.execute("INSERT INTO words(task_id,text,pinyin,clip_key,selected,"
                 "sort_orig,sort_dict) VALUES(?,?,?,?,1,100,100)",
                 (tid, "引用词", json.dumps(["yǐn", "yòng", "cí"]), ref_word[0]))
    conn.execute("INSERT INTO words(task_id,text,pinyin,clip_key,selected,"
                 "sort_orig,sort_dict) VALUES(?,?,?,NULL,1,101,101)",
                 (tid, "期望词", json.dumps(["qī", "wàng", "cí"])))
# 过期任务的词片段：引用随任务文件过期解除
tid2 = c.post("/api/tasks", json={"title": "过期任务"}, headers=H).json()["id"]
expired_word = make_clip("expired-word", 40)
with A.db() as conn:
    conn.execute("INSERT INTO words(task_id,text,pinyin,clip_key,selected,"
                 "sort_orig,sort_dict) VALUES(?,?,?,?,1,0,0)",
                 (tid2, "过期词", json.dumps(["guò", "qī", "cí"]), expired_word[0]))
    conn.execute("UPDATE tasks SET files_expire_at=? WHERE id=?",
                 (iso_days_ago(1), tid2))
# 孤儿文件：旧删、新留、tmp 不动、未知文件不动
orphan_old = make_clip("orphan-old", 40, row=False)
orphan_recent = make_clip("orphan-recent", 1, row=False)
tmp_old = A.CLIP_DIR / f"{key_of('tmp-old')}.123.tmp.mp3"
tmp_old.write_bytes(MP3)
os.utime(tmp_old, (time.time() - 40 * 86400,) * 2)
unknown_old = A.CLIP_DIR / "hello.mp3"
unknown_old.write_bytes(MP3)
os.utime(unknown_old, (time.time() - 40 * 86400,) * 2)

A.cleanup_expired()  # 过期清理 + 片段淘汰同一时机

check("无引用超期片段行/文件/trim 全淘汰",
      not row_exists(unref_old[0]) and not unref_old[1].exists()
      and not unref_old[2].exists())
check("无引用近期片段保留", row_exists(unref_recent[0])
      and unref_recent[1].exists())
check("近期试听命中过的片段保留", row_exists(preview_used[0])
      and preview_used[1].exists())
check("被词引用的超期片段保留、其旧 trim 淘汰",
      row_exists(ref_word[0]) and ref_word[1].exists()
      and not ref_word[2].exists())
check("被词期望 key 引用的片段保留", ref_expected[1].exists())
check("被片头引用的片段保留", ref_intro[1].exists())
check("过期任务的词片段被淘汰", not expired_word[1].exists()
      and not row_exists(expired_word[0]))
check("孤儿旧片段淘汰、近期保留", not orphan_old[1].exists()
      and orphan_recent[1].exists())
check("tmp 与未知文件不被淘汰误删", tmp_old.exists() and unknown_old.exists())

# 正在合成的片段（clip 锁被占）跳过，释放后下轮淘汰
busy = make_clip("busy-clip", 40)
lock = A._acquire_keyed(f"clip:{busy[0]}", timeout=0)
A._evict_stale_clips()
kept_while_busy = busy[1].exists() and row_exists(busy[0])
A._release_keyed(f"clip:{busy[0]}", lock)
A._evict_stale_clips()
check("合成中的片段淘汰跳过、释放后淘汰",
      kept_while_busy and not busy[1].exists() and not row_exists(busy[0]))

# 单轮上限：积压分多轮排空
batch = [make_clip(f"batch-{i}", 40) for i in range(3)]
removed = A._evict_stale_clips(limit=2)
gone = sum(1 for _, p, _ in batch if not p.exists())
check("单轮淘汰不超过上限", removed == 2 and gone == 2, (removed, gone))
A._evict_stale_clips()
check("下一轮排空剩余积压", all(not p.exists() for _, p, _ in batch))

# 缓存命中刷新 created_at（淘汰的最近使用依据），1 天内不重复写
key, path, _ = A.get_or_make_clip(1, "触活词", ["chù", "huó", "cí"],
                                  task_settings["voice_id"],
                                  task_settings["speed"])
with A.db() as conn:
    conn.execute("UPDATE clip_cache SET created_at=? WHERE cache_key=?",
                 (iso_days_ago(40), key))
A.get_or_make_clip(1, "触活词", ["chù", "huó", "cí"],
                   task_settings["voice_id"], task_settings["speed"])
with A.db() as conn:
    refreshed = conn.execute("SELECT created_at FROM clip_cache"
                             " WHERE cache_key=?", (key,)).fetchone()["created_at"]
check("缓存命中刷新最近使用时间", refreshed >= iso_days_ago(1), refreshed)
recent_stamp = iso_days_ago(0.5)
with A.db() as conn:
    conn.execute("UPDATE clip_cache SET created_at=? WHERE cache_key=?",
                 (recent_stamp, key))
A.get_or_make_clip(1, "触活词", ["chù", "huó", "cí"],
                   task_settings["voice_id"], task_settings["speed"])
with A.db() as conn:
    stamp = conn.execute("SELECT created_at FROM clip_cache"
                         " WHERE cache_key=?", (key,)).fetchone()["created_at"]
check("1天内命中不重复写库", stamp == recent_stamp, stamp)

# 静音/trim 命中刷新 mtime，淘汰不会删正在用的
silence = A.silence_mp3(1.23)
os.utime(silence, (time.time() - 40 * 86400,) * 2)
A.silence_mp3(1.23)
check("静音文件命中刷新 mtime",
      time.time() - silence.stat().st_mtime < 3600)
trim = A.trim_clip(path)
os.utime(trim, (time.time() - 40 * 86400,) * 2)
A.trim_clip(path)
check("trim 文件命中刷新 mtime", time.time() - trim.stat().st_mtime < 3600)

print(f"\n{len(fails)} FAIL" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
