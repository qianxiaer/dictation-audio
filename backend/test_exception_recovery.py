#!/usr/bin/env python3
"""审查第2轮回归：异常与恢复。隔离数据目录 + stub MiniMax/ffmpeg 故障注入，不耗额度。

运行：python3 backend/test_exception_recovery.py（需 fastapi/httpx/Pillow/ffmpeg）
"""
import io, json, os, pathlib, subprocess, sys, tempfile, time, urllib.error

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-test2-")
os.environ["MINIMAX_API_KEY"] = "testkey1234"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

A.RETRY_DELAY = 0
MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
A.init_db()
c = TestClient(A.app, raise_server_exceptions=False)
admin = {"Authorization": "Bearer " + c.post(
    "/api/setup", json={"username": "admin", "password": "adminpass"}).json()["token"]}
c.post("/api/admin/users", json={"username": "teacher", "password": "teacherpass"}, headers=admin)
H = {"Authorization": "Bearer " + c.post(
    "/api/login", json={"username": "teacher", "password": "teacherpass"}).json()["token"]}
buf = io.BytesIO()
Image.new("RGB", (10, 10), "white").save(buf, "JPEG")
JPG = buf.getvalue()
fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def nt():
    return c.post("/api/tasks", json={"title": "t"}, headers=H).json()["id"]


def add(t, x):
    return c.post(f"/api/tasks/{t}/words", json={"text": x}, headers=H).json()["id"]


def words(t):
    return c.get(f"/api/tasks/{t}", headers=H).json()["words"]


# ---------- MiniMax 错误分类 ----------
class FakeOpener:
    body = b""

    def __init__(self, exc=None):
        self.exc = exc

    def open(self, req, timeout=None):
        if self.exc:
            raise self.exc
        body = FakeOpener.body

        class R:
            def __enter__(s):
                return s

            def __exit__(s, *a):
                pass

            def read(s):
                return body
        return R()


orig_opener = A.urllib.request.build_opener


def call_with(exc=None, body=None):
    FakeOpener.body = body or b""
    A.urllib.request.build_opener = lambda *a: FakeOpener(exc)
    try:
        return None, A._minimax_call("/v1/t2a_v2", {})
    except Exception as e:
        return e, None
    finally:
        A.urllib.request.build_opener = orig_opener


def http_err(code, body):
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(body))


e, _ = call_with(http_err(429, b"Too Many Requests"))
check("HTTP429非JSON=额度/限流熔断", isinstance(e, A.QuotaError), e)
e, _ = call_with(http_err(401, json.dumps(
    {"base_resp": {"status_code": 1004, "status_msg": "invalid api key"}}).encode()))
check("HTTP401鉴权不重试+熔断", isinstance(e, A.MiniMaxError) and not e.retryable and e.fatal, e)
e, _ = call_with(http_err(500, b"oops"))
check("HTTP500可重试", isinstance(e, A.MiniMaxError) and e.retryable, e)
e, _ = call_with(http_err(400, b"bad"))
check("HTTP400参数不重试", isinstance(e, A.MiniMaxError) and not e.retryable, e)
e, _ = call_with(urllib.error.URLError("conn refused"))
check("断网包装中文+可重试+熔断", isinstance(e, A.MiniMaxError) and e.retryable and e.fatal
      and "网络" in str(e), e)
e, _ = call_with(TimeoutError("timed out"))
check("超时包装", isinstance(e, A.MiniMaxError) and e.kind == "network", e)
e, r = call_with(body=b"not json at all")
check("成功响应非JSON=可重试格式异常", isinstance(e, A.MiniMaxError) and e.retryable, e)
e, r = call_with(body=json.dumps({"base_resp": {"status_code": "0"}, "data": {}}).encode())
check("status_code字符串0按成功", e is None and r["data"] == {}, (e, r))
e, _ = call_with(body=json.dumps(
    {"base_resp": {"status_code": 1002, "status_msg": "rate limit"}}).encode())
check("业务码1002限流=Quota", isinstance(e, A.QuotaError), e)
e, _ = call_with(body=json.dumps(
    {"base_resp": {"status_code": 2013, "status_msg": "invalid params"}}).encode())
check("业务码2013参数不重试", isinstance(e, A.MiniMaxError) and not e.retryable, e)

# ---------- 半成品响应校验 ----------
orig_call = A._minimax_call
for name, resp in [("audio微型hex", {"data": {"audio": "00"}}),
                   ("audio垃圾hex", {"data": {"audio": "deadbeef" * 100}}),
                   ("audio非字符串", {"data": {"audio": 123}}),
                   ("data字符串", {"data": "x"})]:
    A._minimax_call = lambda p, pl, timeout=180, r=resp: r
    try:
        A.synthesize(1, "苹果", None, "v", 0.9)
        check(f"合成半成品拒绝:{name}", False)
    except A.MiniMaxError:
        check(f"合成半成品拒绝:{name}", True)
A._minimax_call = lambda p, pl, timeout=180: {
    "data": {"audio": MP3.hex()}, "extra_info": {"usage_characters": "abc"}}
check("usage_characters脏值不拖垮合成", A.synthesize(1, "苹果", None, "v", 0.9)[1] == 4)
for name, resp in [
        ("content非字符串", {"choices": [{"message": {"content": [{"text": "x"}]}}]}),
        ("词语对象数组", {"choices": [{"message": {"content": '[{"word":"苹果"}]'}}]}),
        ("词语数字数组", {"choices": [{"message": {"content": "[123]"}}]})]:
    A._minimax_call = lambda p, pl, timeout=180, r=resp: r
    try:
        A.recognize_image(1, b"x")
        check(f"识别半成品拒绝:{name}", False)
    except A.MiniMaxError:
        check(f"识别半成品拒绝:{name}", True)
A._minimax_call = lambda p, pl, timeout=180: {
    "choices": [{"message": {"content": '["苹果"]'}}], "usage": {"total_tokens": "abc"}}
check("识别usage脏值不拖垮结果", A.recognize_image(1, b"x") == ["苹果"])
# log_usage 失败不拖垮主流程
orig_log = A.log_usage
A.log_usage = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
# 直接测真 log_usage 的容错（恢复后注入 DB 失败太绕，测函数本身）
A.log_usage = orig_log
orig_db = A.db
A.db = lambda: (_ for _ in ()).throw(OSError("disk full"))
try:
    A.log_usage(1, "tts", chars=4)
    check("log_usage失败只记日志", True)
except Exception as ex:
    check("log_usage失败只记日志", False, ex)
finally:
    A.db = orig_db
A._minimax_call = orig_call

# ---------- 音色列表半成品不覆盖缓存 ----------
A._save_voices_cache([{"voice_id": "v1", "voice_name": "好音色"}])
A._minimax_call = lambda p, pl, timeout=180: {"system_voice": []}
r = c.get("/api/voices/all?force=1", headers=admin)
check("空音色列表不覆盖好缓存", r.json()["voices"][0]["voice_id"] == "v1"
      and r.json()["stale"] is True, r.json())
A._minimax_call = lambda p, pl, timeout=180: {"system_voice": ["junk", {"voice_name": "无id"}]}
r = c.get("/api/voices/all?force=1", headers=admin)
check("垃圾音色条目过滤+保缓存", r.status_code == 200
      and r.json()["voices"][0]["voice_id"] == "v1", r.json())
A._minimax_call = orig_call

# ---------- 生成：鉴权/断网熔断、不乱重试、落状态失败不拖垮整批 ----------
calls = []


def synth_auth(uid, text, py, voice, speed, model=A.TTS_MODEL):
    calls.append(text)
    raise A.MiniMaxError("key无效", retryable=False, fatal=True, kind="auth")


A.synthesize = synth_auth
t = nt()
for x in ("词语一", "词语二", "词语三", "词语四", "词语五", "词语六"):
    add(t, x)
r = c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
check("鉴权失败整批熔断不逐词重试", r.status_code == 200 and len(calls) <= 4
      and r.json()["done"] == 0 and "key" in (r.json()["message"] or ""), (calls, r.json()))


def synth_flaky(uid, text, py, voice, speed, model=A.TTS_MODEL):
    calls.append(text)
    if calls.count(text) == 1:
        raise A.MiniMaxError("接口500", retryable=True)
    return MP3, len(text) * 2


A.synthesize = synth_flaky
calls.clear()
t = nt(); add(t, "苹果")
r = c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
check("可重试错误重试一次成功", r.json()["done"] == 1 and len(calls) == 2, (calls, r.json()))


def synth_ok(uid, text, py, voice, speed, model=A.TTS_MODEL):
    calls.append(text)
    return MP3, len(text) * 2


A.synthesize = synth_ok
# 落状态失败：整批仍汇报，不 500
t = nt(); add(t, "香蕉"); add(t, "桃子")
orig_mark = A._mark_word
A._mark_word = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
r = c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
A._mark_word = orig_mark
check("落状态失败整批仍汇报", r.status_code == 200 and "done" in r.json(), (r.status_code, r.json()))
calls.clear()
r = c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
check("状态恢复后继续生成零额度(缓存)", r.json()["done"] == 2 and not calls, (calls, r.json()))

# ---------- 强制重新生成失败保留旧音频 ----------
t = nt(); wid = add(t, "李子")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
c.post(f"/api/tasks/{t}/export", headers=H)
A.synthesize = lambda *a, **k: (_ for _ in ()).throw(A.QuotaError("quota"))
r = c.post(f"/api/words/{wid}/regenerate", headers=H)
d = c.get(f"/api/tasks/{t}", headers=H).json()
check("重生成额度失败保留done+旧导出", r.status_code == 200 and r.json().get("warn")
      and words(t)[0]["status"] == "done" and d["status"] == "exported", (r.json(), d["status"]))
check("保留旧音频仍可导出", c.post(f"/api/tasks/{t}/export", headers=H).status_code == 200)
A.synthesize = synth_ok

# ---------- 毒化片段自愈 / 静音 / 旧 trim ----------
t = nt(); add(t, "葡萄")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
w = words(t)[0]
(A.CLIP_DIR / f"{w['clip_key']}.mp3").write_bytes(b"\x00")
check("损坏片段判无效+词回待生成", not A.clip_cache_valid(w["clip_key"])
      and words(t)[0]["status"] == "pending")
calls.clear()
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
check("损坏片段继续生成自动重合成", calls == ["葡萄"] and words(t)[0]["status"] == "done", calls)
sp = A.silence_mp3(1.23)
sp.write_bytes(b"")
check("零字节静音自动重生成", A.silence_mp3(1.23).stat().st_size > 256)
t = nt(); add(t, "西瓜")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
c.post(f"/api/tasks/{t}/export", headers=H)
w = words(t)[0]
clip = A.CLIP_DIR / f"{w['clip_key']}.mp3"
trim = A._trim_path(clip)
# 片段被重新合成替换（mtime 变化）后 trim 换新版本名重裁，旧 trim 不删
# （另一任务拼接可能正引用），由启动清扫回收
st = clip.stat()
os.utime(clip, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
new_trim = A.trim_clip(clip)
check("片段重合成后trim换版本重裁+旧trim保留",
      new_trim != trim and new_trim.exists() and trim.exists(), (trim, new_trim))
A.sweep_orphans()
check("启动清扫回收旧trim保留当前trim", not trim.exists() and new_trim.exists())
# ffmpeg 失败不留 tmp
bad = A.CLIP_DIR / ("f" * 32 + ".mp3")
bad.write_bytes(b"ID3" + b"\x00" * 500)
try:
    A.trim_clip(bad)
except Exception:
    pass
check("ffmpeg失败不留tmp", not list(A.CLIP_DIR.glob("*.tmp*")),
      [p.name for p in A.CLIP_DIR.glob("*.tmp*")])

# ---------- 导出/上传失败回滚无孤儿 ----------
t = nt(); add(t, "冬瓜")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
c.post(f"/api/tasks/{t}/export", headers=H)
orig_splice = A.splice


def bad_splice(seg, settings, intro, outro, uid, out_path):
    out_path.write_bytes(b"partial")
    raise subprocess.CalledProcessError(1, "ffmpeg", stderr=b"boom")


A.splice = bad_splice
before = {p.name for p in A.EXPORT_DIR.iterdir()}
r = c.post(f"/api/tasks/{t}/export", headers=H)
after = {p.name for p in A.EXPORT_DIR.iterdir()}
A.splice = orig_splice
d = c.get(f"/api/tasks/{t}", headers=H).json()
check("拼接失败无孤儿+旧导出保留", r.status_code == 500 and after == before
      and d["status"] == "exported" and len(d["exports"]) == 1, (after - before, d["status"]))
# 拼接超时也走中文提示+回滚
A.splice = lambda *a: (_ for _ in ()).throw(subprocess.TimeoutExpired("ffmpeg", 120))
r = c.post(f"/api/tasks/{t}/export", headers=H)
A.splice = orig_splice
check("拼接超时中文提示", r.status_code == 500 and "拼接失败" in r.json()["detail"], r.json())
# 上传第二张写失败回滚第一张
t = nt()
orig_wb = pathlib.Path.write_bytes
n = [0]


def flaky_wb(self, data):
    if self.parent == A.PHOTO_DIR:
        n[0] += 1
        if n[0] == 2:
            raise OSError("No space left on device")
    return orig_wb(self, data)


pathlib.Path.write_bytes = flaky_wb
before = {p.name for p in A.PHOTO_DIR.iterdir()}
r = c.post(f"/api/tasks/{t}/photos",
           files=[("files", ("a.jpg", JPG, "image/jpeg")),
                  ("files", ("b.jpg", JPG, "image/jpeg"))], headers=H)
pathlib.Path.write_bytes = orig_wb
after = {p.name for p in A.PHOTO_DIR.iterdir()}
check("上传中途磁盘满无孤儿照片", r.status_code == 500 and after == before, after - before)

# ---------- 清理容错 + 启动孤儿清扫（重启恢复） ----------
t = nt(); add(t, "南瓜")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
c.post(f"/api/tasks/{t}/export", headers=H)
with A.db() as conn:
    conn.execute("UPDATE tasks SET files_expire_at='2000-01-01' WHERE id=?", (t,))
orig_unlink = pathlib.Path.unlink


def bad_unlink(self, missing_ok=False):
    if self.parent == A.EXPORT_DIR and self.suffix == ".mp3":
        raise PermissionError("denied")
    return orig_unlink(self, missing_ok=missing_ok)


pathlib.Path.unlink = bad_unlink
try:
    A.cleanup_expired()
    ok = c.get(f"/api/tasks/{t}", headers=H).json()["status"] == "draft"
except Exception as ex:
    ok = False
    print("cleanup raised", ex)
pathlib.Path.unlink = orig_unlink
check("清理删文件失败不阻断状态回草稿", ok)
# 模拟进程被杀残留：tmp + 无主照片/导出，启动清扫
(A.CLIP_DIR / "deadbeef.123.tmp").write_bytes(b"x")
(A.PHOTO_DIR / "orphan.jpg").write_bytes(b"x")
(A.EXPORT_DIR / "orphan.mp3").write_bytes(b"x")
keep_photo = next(iter(A.PHOTO_DIR.iterdir()), None)
A.sweep_orphans()
check("启动清扫半成品孤儿", not (A.CLIP_DIR / "deadbeef.123.tmp").exists()
      and not (A.PHOTO_DIR / "orphan.jpg").exists()
      and not (A.EXPORT_DIR / "orphan.mp3").exists())

# ---------- 识别额度/鉴权不重试、草稿保留 ----------
t = nt()
pid = c.post(f"/api/tasks/{t}/photos",
             files=[("files", ("p.jpg", JPG, "image/jpeg"))], headers=H).json()["photo_ids"][0]
recog_calls = []


def recog_auth(uid, data, mime="image/jpeg"):
    recog_calls.append(1)
    raise A.MiniMaxError("key无效", retryable=False, fatal=True, kind="auth")


orig_recog = A.recognize_image
A.recognize_image = recog_auth
r = c.post(f"/api/photos/{pid}/recognize", headers=H)
check("识别鉴权失败不重试+中文提示", r.status_code == 502 and len(recog_calls) == 1
      and "key" in r.json()["detail"], (len(recog_calls), r.json()))


def recog_quota(uid, data, mime="image/jpeg"):
    raise A.QuotaError("quota")


A.recognize_image = recog_quota
r = c.post(f"/api/photos/{pid}/recognize", headers=H)
d = c.get(f"/api/tasks/{t}", headers=H).json()
check("识别额度失败照片保留待重试", r.status_code == 429
      and d["photos"][0]["status"] == "quota" and not d["photos"][0]["missing"], r.json())
A.recognize_image = orig_recog

# ---------- 主密钥损坏可恢复 ----------
A._fernet = None
A.MASTER_KEY_PATH.write_bytes(b"corrupt!!")
r = c.post("/api/admin/minimax-key", json={"api_key": "sk-1234567890"}, headers=admin)
check("主密钥损坏后可重新保存key", r.status_code == 200
      and list(A.DATA.glob(".master_key.corrupt-*")), (r.status_code, r.json()))

print("\n" + ("全部通过" if not fails else f"失败 {len(fails)} 项: {fails}"))
sys.exit(1 if fails else 0)
