#!/usr/bin/env python3
"""最终全面审查全量回归：五步端到端 + 并发连点 + 安全矩阵 +
旧 schema 迁移 + 真 uvicorn 启动 + 前端/部署文件静态检查。

隔离数据目录 + stub MiniMax，不耗额度。
运行：python3 backend/test_final_regression.py（需 fastapi/httpx/Pillow/ffmpeg，
前端需先 npm run build；ffprobe 缺失时跳过码率断言）
"""
import hashlib, io, json, os, pathlib, re, socket, sqlite3, subprocess, sys
import tempfile, threading, time, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-final-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
synth_calls, synth_delay = [], [0.0]


def fake_synth(user_id, text, py_list, voice_id, speed, model=A.TTS_MODEL):
    synth_calls.append(text)
    if synth_delay[0]:
        time.sleep(synth_delay[0])
    return MP3, len(text) * 2


A.synthesize = fake_synth
recog_queue, recog_delay = [], [0.0]


def fake_recog(uid, data, mime="image/jpeg"):
    if recog_delay[0]:
        time.sleep(recog_delay[0])
    return recog_queue.pop(0)


A.recognize_image = fake_recog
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


def login(u, p="teacherpass"):
    return H(c.post("/api/login", json={"username": u, "password": p}).json()["token"])


def parallel(fn, n=4):
    codes = []
    ts = [threading.Thread(target=lambda: codes.append(fn())) for _ in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return sorted(codes)


# ---------- 首次设置 → 管理员建老师 + 填假 key ----------
check("首次设置状态", c.get("/api/setup/status").json()["need_setup"] is True)
r = c.post("/api/setup", json={"username": "admin", "password": "adminpass"})
admin = H(r.json()["token"])
check("首次设置建管理员", r.status_code == 200 and r.json()["user"]["role"] == "admin")
check("重复首次设置被拒",
      c.post("/api/setup", json={"username": "admin2", "password": "adminpass"}).status_code == 409)
check("设置完成后 need_setup 关闭",
      c.get("/api/setup/status").json()["need_setup"] is False)
for u in ("teacher", "teacher2"):
    c.post("/api/admin/users", json={"username": u, "password": "teacherpass",
                                     "display_name": u}, headers=admin)
h1, h2 = login("teacher"), login("teacher2")
r = c.post("/api/admin/minimax-key", json={"api_key": "sk-fake-final-1234567890"},
           headers=admin)
check("假 key 保存且脱敏", r.status_code == 200 and r.json()["masked"] == "****7890"
      and "sk-fake" not in r.text)
with A.db() as conn:
    stored = conn.execute("SELECT value FROM settings WHERE key=?",
                          (A.SETTING_MINIMAX_KEY,)).fetchone()["value"]
check("key 加密落库无明文", "sk-fake" not in stored)
orig_call = A._minimax_call
A._minimax_call = lambda *a, **k: (_ for _ in ()).throw(A.MiniMaxError(
    "MiniMax 密钥无效或无权限，请管理员在管理页检查密钥",
    retryable=False, fatal=True, kind="auth"))
r = c.post("/api/admin/minimax-key/test", headers=admin)
check("假 key 测试连接给出中文失败原因",
      r.json()["ok"] is False and "密钥无效" in r.json()["message"])
A._minimax_call = orig_call

# ---------- 第1步设置沿用 ----------
tid = c.post("/api/tasks", json={"title": "最终回归"}, headers=h1).json()["id"]
c.patch(f"/api/tasks/{tid}", json={"settings": {"repeat": 2, "gap_after": 4,
                                                "shuffle": False}}, headers=h1)
tid2 = c.post("/api/tasks", json={"title": "沿用检查"}, headers=h1).json()["id"]
s2 = c.get(f"/api/tasks/{tid2}", headers=h1).json()["settings"]
check("新建听写沿用上次设置", s2["repeat"] == 2 and s2["gap_after"] == 4)
c.patch(f"/api/tasks/{tid}", json={"settings": {"gap_between": 1.0}}, headers=h1)
tid3 = c.post("/api/tasks", json={"title": "diff沿用"}, headers=h1).json()["id"]
s3 = c.get(f"/api/tasks/{tid3}", headers=h1).json()["settings"]
check("改旧任务单字段不顶掉沿用设置",
      s3["repeat"] == 2 and s3["gap_between"] == 1.0)
for t in (tid2, tid3):
    c.delete(f"/api/tasks/{t}", headers=h1)
c.patch(f"/api/tasks/{tid}", json={"settings": {
    "repeat": 1, "gap_between": 0, "gap_after": 0,
    "intro_gap": 0, "outro_gap": 0}}, headers=h1)

# ---------- 第2步上传照片（EXIF/压缩口径/假图） ----------
img = Image.new("RGB", (3200, 2400), "white")
exif = Image.Exif()
exif[274] = 6          # Orientation: 需旋转 90°
exif[271] = "TestPhone"  # Make，落盘必须剥掉
buf = io.BytesIO()
img.save(buf, "JPEG", exif=exif)
r = c.post(f"/api/tasks/{tid}/photos",
           files=[("files", ("a.jpg", buf.getvalue(), "image/jpeg"))], headers=h1)
pid = r.json()["photo_ids"][0]
check("大图上传成功", r.status_code == 200)
with A.db() as conn:
    fname = conn.execute("SELECT filename FROM photos WHERE id=?", (pid,)).fetchone()[0]
with Image.open(A.PHOTO_DIR / fname) as saved:
    check("落盘照片长边≤1600且EXIF摆正", max(saved.size) <= 1600
          and saved.size[1] > saved.size[0], str(saved.size))
    check("落盘照片无EXIF", not dict(saved.getexif()))
thumb = c.get(f"/api/photos/{pid}/file?thumb=1", headers=h1)
with Image.open(io.BytesIO(thumb.content)) as timg:
    check("缩略图≤480px", max(timg.size) <= 480)
check("假图上传被拒", c.post(
    f"/api/tasks/{tid}/photos",
    files=[("files", ("x.jpg", b"\xff\xd8\xff" + b"garbage" * 100, "image/jpeg"))],
    headers=h1).status_code == 400)
check("非图片上传被拒", c.post(
    f"/api/tasks/{tid}/photos",
    files=[("files", ("x.txt", b"hello", "text/plain"))],
    headers=h1).status_code == 400)

# ---------- 第2→3步识别 → 核对改词改读音 → 词语库纠正 ----------
recog_queue.append(["银行", "行走", "单薄", "平果", "苹果", "苹果", "香蕉", "西瓜"])
r = c.post(f"/api/photos/{pid}/recognize", headers=h1)
task = c.get(f"/api/tasks/{tid}", headers=h1).json()
words = {w["text"]: w for w in task["words"]}
check("识别落词", r.status_code == 200 and len(task["words"]) == 8)
check("内置共享读音生效（单薄）", words["单薄"]["pinyin"] == ["dān", "báo"])
check("重复词提示", task["duplicates"]["items"]
      and task["duplicates"]["items"][0]["text"] == "苹果")
# 改词：平果→苹果（记词语库），再去重留一个苹果
c.patch(f"/api/words/{words['平果']['id']}", json={"text": "苹果"}, headers=h1)
r = c.post(f"/api/tasks/{tid}/dedupe", headers=h1)
task = c.get(f"/api/tasks/{tid}", headers=h1).json()
selected = [w for w in task["words"] if w["selected"]]
check("改词+去重后选中6词", len(selected) == 6, str([w["text"] for w in selected]))
# 改读音：银行 háng→hàng 记个人读音库
bank = next(w for w in task["words"] if w["text"] == "银行")
c.patch(f"/api/words/{bank['id']}", json={"pinyin": ["yín", "hàng"]}, headers=h1)
# 新任务识别「平果」应自动纠正为苹果；手动加「银行」应带改过的读音
tid_b = c.post("/api/tasks", json={"title": "纠正检查"}, headers=h1).json()["id"]
buf2 = io.BytesIO()
Image.new("RGB", (100, 100), "white").save(buf2, "JPEG")
pid_b = c.post(f"/api/tasks/{tid_b}/photos",
               files=[("files", ("b.jpg", buf2.getvalue(), "image/jpeg"))],
               headers=h1).json()["photo_ids"][0]
recog_queue.append(["平果"])
c.post(f"/api/photos/{pid_b}/recognize", headers=h1)
c.post(f"/api/tasks/{tid_b}/words", json={"text": "银行"}, headers=h1)
wb = c.get(f"/api/tasks/{tid_b}", headers=h1).json()["words"]
check("词语库自动纠正改词", wb[0]["text"] == "苹果" and wb[0]["auto_corrected"] == 1)
check("词语库读音纠正生效", wb[1]["pinyin"] == ["yín", "hàng"])
c.delete(f"/api/tasks/{tid_b}", headers=h1)

# ---------- 第4步批量生成 + 逐词试听 ----------
synth_calls.clear()
r = c.post(f"/api/tasks/{tid}/generate", json={}, headers=h1)
task = c.get(f"/api/tasks/{tid}", headers=h1).json()
done = [w for w in task["words"] if w["selected"] and w["status"] == "done"]
check("批量生成全部完成", r.json()["done"] == 6 and len(done) == 6, r.text)
check("重复词只合成一份", synth_calls.count("苹果") == 1, str(synth_calls))
key = done[0]["clip_key"]
check("逐词试听片段可取", c.get(f"/api/clips/{key}", headers=h1).status_code == 200)
check("估算口径64kbps", task["estimate"]["bitrate_kbps"] == 64)

# ---------- 第5步打乱同序 + 分段 + 拼接 + 整段播放 Range + 导出清单 ----------
c.patch(f"/api/tasks/{tid}", json={"settings": {"shuffle": True, "segment_on": True,
                                                "segment_size": 5}}, headers=h1)
task = c.get(f"/api/tasks/{tid}", headers=h1).json()
dict_order = [w["text"] for w in sorted(
    (w for w in task["words"] if w["selected"]), key=lambda w: w["sort_dict"])]
r = c.post(f"/api/tasks/{tid}/export", headers=h1)
exports = r.json()["exports"]
check("分段拼接两段", r.status_code == 200 and len(exports) == 2
      and [e["word_count"] for e in exports] == [5, 1], r.text)
wl = c.get(f"/api/tasks/{tid}/wordlist.txt", headers=h1).text
wl_words = [re.sub(r"^\d+\.\s*|（.*）$", "", ln) for ln in wl.splitlines()
            if re.match(r"^\d+\.", ln)]
check("打乱后清单与音频同序", wl_words == dict_order, f"{wl_words} vs {dict_order}")
check("清单含分段标题", "第1段" in wl and "第2段" in wl)
wl_resp = c.get(f"/api/tasks/{tid}/wordlist.txt", headers=h1)
check("清单txt带UTF-8 BOM防手机乱码",
      wl_resp.content.startswith(b"\xef\xbb\xbf"), repr(wl_resp.content[:8]))
check("清单txt响应charset=utf-8",
      "charset=utf-8" in wl_resp.headers.get("content-type", ""),
      wl_resp.headers.get("content-type", ""))
wl_nopy = c.get(f"/api/tasks/{tid}/wordlist.txt?with_pinyin=0", headers=h1).text
check("清单学生版不带拼音",
      all("（" not in ln for ln in wl_nopy.splitlines() if re.match(r"^\d+\.", ln))
      and wl_words[0] in wl_nopy, wl_nopy[:80])
eid = exports[0]["id"]
full = c.get(f"/api/exports/{eid}/file?inline=1", headers=h1)
check("整段播放inline", full.status_code == 200
      and full.headers.get("content-disposition", "").startswith("inline"))
for rng, want in (("bytes=0-99", 206), ("bytes=-100", 206), ("bytes=100-", 206),
                  ("bytes=99999999-", 416)):
    rr = c.get(f"/api/exports/{eid}/file?inline=1",
               headers={**h1, "Range": rng})
    check(f"Range {rng}→{want}", rr.status_code == want
          and (want != 206 or len(rr.content) <= 100 or rng == "bytes=100-"))
rr = c.get(f"/api/exports/{eid}/file?inline=1", headers={**h1, "Range": "bytes=0-99"})
check("Range Content-Range正确",
      rr.headers.get("content-range", "").startswith("bytes 0-99/"))
dl = c.get(f"/api/exports/{eid}/file", headers=h1)
check("下载为attachment", "attachment" in dl.headers.get("content-disposition", ""))
if subprocess.run(["which", "ffprobe"], capture_output=True).returncode == 0:
    with A.db() as conn:
        ef = conn.execute("SELECT filename FROM exports WHERE id=?", (eid,)).fetchone()[0]
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_name,sample_rate,channels,bit_rate",
         "-of", "default=noprint_wrappers=1", str(A.EXPORT_DIR / ef)],
        capture_output=True, text=True).stdout
    check("导出MP3为64kbps单声道32kHz",
          "bit_rate=64000" in probe and "channels=1" in probe
          and "sample_rate=32000" in probe, probe)

# ---------- 历史复制 + 共享只读 ----------
check("历史搜索", any(t["id"] == tid for t in
                      c.get("/api/tasks?q=最终", headers=h1).json()))
with A.db() as conn:
    t2id = conn.execute("SELECT id FROM users WHERE username='teacher2'").fetchone()[0]
c.patch(f"/api/tasks/{tid}", json={"visibility": "specified",
                                   "shared_with": [t2id]}, headers=h1)
wid = done[0]["id"]
check("共享可读任务/清单/播放",
      c.get(f"/api/tasks/{tid}", headers=h2).status_code == 200
      and c.get(f"/api/tasks/{tid}/wordlist.txt", headers=h2).status_code == 200
      and c.get(f"/api/exports/{eid}/file",
                headers={**h2, "Range": "bytes=0-9"}).status_code == 206)
for name, resp in (
        ("共享改词403", c.patch(f"/api/words/{wid}", json={"text": "改"}, headers=h2)),
        ("共享生成403", c.post(f"/api/tasks/{tid}/generate", json={}, headers=h2)),
        ("共享拼接403", c.post(f"/api/tasks/{tid}/export", headers=h2)),
        ("共享重新生成403", c.post(f"/api/words/{wid}/regenerate", headers=h2)),
        ("共享改设置403", c.patch(f"/api/tasks/{tid}",
                                  json={"settings": {"repeat": 3}}, headers=h2)),
        ("共享删任务403", c.delete(f"/api/tasks/{tid}", headers=h2))):
    check(name, resp.status_code == 403, str(resp.status_code))
copy_id = c.post(f"/api/tasks/{tid}/copy", headers=h2).json()["id"]
c.patch(f"/api/tasks/{copy_id}", json={"title": "副本改名"}, headers=h2)
check("共享复制后可改且不影响原件",
      c.get(f"/api/tasks/{copy_id}", headers=h2).json()["title"] == "副本改名"
      and c.get(f"/api/tasks/{tid}", headers=h1).json()["title"] == "最终回归")
c.delete(f"/api/tasks/{copy_id}", headers=h2)
c.patch(f"/api/tasks/{tid}", json={"visibility": "private", "shared_with": []},
        headers=h1)

# ---------- 安全矩阵抽查 ----------
for name, resp, want in (
        ("未登录读任务401", c.get(f"/api/tasks/{tid}"), 401),
        ("未登录Range401", c.get(f"/api/exports/{eid}/file",
                                 headers={"Range": "bytes=0-9"}), 401),
        ("未登录片段401", c.get(f"/api/clips/{key}"), 401),
        ("未登录照片401", c.get(f"/api/photos/{pid}/file"), 401),
        ("未登录清单401", c.get(f"/api/tasks/{tid}/wordlist.txt"), 401),
        ("其他老师读私密任务404", c.get(f"/api/tasks/{tid}", headers=h2), 404),
        ("其他老师Range404", c.get(f"/api/exports/{eid}/file",
                                   headers={**h2, "Range": "bytes=0-9"}), 404),
        ("其他老师猜片段404", c.get(f"/api/clips/{key}", headers=h2), 404),
        ("其他老师看照片404", c.get(f"/api/photos/{pid}/file", headers=h2), 404),
        ("老师调管理账号403", c.get("/api/admin/users", headers=h1), 403),
        ("老师调管理key403", c.get("/api/admin/minimax-key", headers=h1), 403),
        ("老师调管理用量403", c.get("/api/admin/usage", headers=h1), 403),
        ("老师强刷音色403", c.get("/api/voices/all?force=1", headers=h1), 403),
        ("老师读日志403", c.get("/api/admin/logs", headers=h1), 403)):
    check(name, resp.status_code == want, str(resp.status_code))

# 管理员后端生成不封死（前端纯管理界面是另一回事）
atid = c.post("/api/tasks", json={"title": "管理员后端"}, headers=admin).json()["id"]
c.post(f"/api/tasks/{atid}/words", json={"text": "苹果"}, headers=admin)
check("管理员后端可生成", c.post(f"/api/tasks/{atid}/generate", json={},
                                 headers=admin).status_code == 200)
check("管理员后端可拼接", c.post(f"/api/tasks/{atid}/export",
                                 headers=admin).status_code == 200)
c.delete(f"/api/tasks/{atid}", headers=admin)

# ---------- 并发连点：只处理一份 ----------
tid_c = c.post("/api/tasks", json={"title": "并发"}, headers=h1).json()["id"]
for w in ("甲词", "乙词", "丙词"):
    c.post(f"/api/tasks/{tid_c}/words", json={"text": w}, headers=h1)
synth_calls.clear(); synth_delay[0] = 0.15
codes = parallel(lambda: c.post(f"/api/tasks/{tid_c}/generate", json={},
                                headers=h1).status_code)
synth_delay[0] = 0.0
check("并发批量生成只跑一份", codes == [200, 409, 409, 409]
      and sorted(synth_calls) == ["丙词", "乙词", "甲词"], f"{codes} {synth_calls}")
pid_c = c.post(f"/api/tasks/{tid_c}/photos",
               files=[("files", ("c.jpg", buf2.getvalue(), "image/jpeg"))],
               headers=h1).json()["photo_ids"][0]
recog_queue.append(["丁词"]); recog_delay[0] = 0.3
codes = parallel(lambda: c.post(f"/api/photos/{pid_c}/recognize",
                                headers=h1).status_code, n=3)
recog_delay[0] = 0.0
check("并发识别只跑一份", codes == [200, 409, 409], str(codes))
c.post(f"/api/tasks/{tid_c}/generate", json={}, headers=h1)  # 识别新增词先生成
orig_splice, splice_calls = A.splice, []
def slow_splice(*a, **k):
    splice_calls.append(1); time.sleep(0.3); return orig_splice(*a, **k)
A.splice = slow_splice
codes = parallel(lambda: c.post(f"/api/tasks/{tid_c}/export", headers=h1).status_code, n=3)
A.splice = orig_splice
check("并发拼接只跑一份", codes == [200, 409, 409] and len(splice_calls) == 1,
      f"{codes} splice={len(splice_calls)}")
synth_calls.clear(); synth_delay[0] = 0.3
codes = parallel(lambda: c.post(
    "/api/voices/preview",
    json={"voice_id": "presenter_male", "speed": 1.11},  # 白名单内精选音色
    headers=h1).status_code, n=3)
synth_delay[0] = 0.0
check("并发试听只合成一份", codes.count(200) == 1 and len(synth_calls) == 1,
      f"{codes} {synth_calls}")
# 锁释放：并发后正常操作仍可用
check("并发后锁已释放", c.post(f"/api/tasks/{tid_c}/generate", json={},
                               headers=h1).status_code == 200)
c.delete(f"/api/tasks/{tid_c}", headers=h1)

# ---------- 旧 schema 迁移（子进程，隔离目录） ----------
old_dir = tempfile.mkdtemp(prefix="dict-old-")
old_code = r'''
import hashlib, io, json, os, pathlib, sqlite3, sys
from PIL import Image
data = pathlib.Path(os.environ["DATA_DIR"])
for d in ("photos", "clips", "exports"):
    (data / d).mkdir(parents=True, exist_ok=True)
salt = "00" * 16
pw = salt + "$" + hashlib.pbkdf2_hmac(
    "sha256", b"teacherpass", bytes.fromhex(salt), 120000).hex()
conn = sqlite3.connect(data / "app.db")
conn.executescript("""
CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, pass_hash TEXT,
 role TEXT DEFAULT 'teacher', display_name TEXT, active INTEGER DEFAULT 1, created_at TEXT);
CREATE TABLE sessions(token TEXT PRIMARY KEY, user_id INTEGER, created_at TEXT);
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
CREATE TABLE usage_log(id INTEGER PRIMARY KEY, user_id INTEGER, kind TEXT,
 chars INTEGER DEFAULT 0, calls INTEGER DEFAULT 1, detail TEXT, created_at TEXT);
CREATE TABLE clip_cache(cache_key TEXT PRIMARY KEY, filename TEXT, chars INTEGER, created_at TEXT);
CREATE TABLE exports(id INTEGER PRIMARY KEY, task_id INTEGER, filename TEXT,
 segment_no INTEGER, created_at TEXT);
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT, updated_by INTEGER);
CREATE TABLE user_settings(user_id INTEGER PRIMARY KEY, settings TEXT, updated_at TEXT);
""")
from datetime import datetime, timezone
now = datetime.now(timezone.utc).isoformat()
conn.execute("INSERT INTO users VALUES(1,'teacher',?,'teacher','王老师',1,?)", (pw, now))
conn.execute("INSERT INTO sessions VALUES('old-plain-token',1,?)", (now,))
conn.execute("INSERT INTO tasks VALUES(5,1,'旧听写','{}','private','[]','exported',?,?,NULL)",
             (now, now))
img = Image.new("RGB", (200, 100), "white")
exif = Image.Exif(); exif[274] = 1; exif[271] = "OldPhone"
img.save(data / "photos" / "old.jpg", "JPEG", exif=exif)
conn.execute("INSERT INTO photos VALUES(3,5,'old.jpg',0,'recognizing',NULL,1,?)", (now,))
conn.execute("INSERT INTO words(id,task_id,photo_id,text,pinyin,polyphone,sort_orig,sort_dict)"
             " VALUES(9,5,3,'苹果','[\"píng\",\"guǒ\"]','{}',0,0)")
conn.execute("INSERT INTO clip_cache VALUES('abc','abc.mp3',4,?)", (now,))
(data / "exports" / "old.mp3").write_bytes(b"ID3" + b"\x00" * 300)
conn.execute("INSERT INTO exports VALUES(2,5,'old.mp3',1,?)", (now,))
conn.execute("INSERT INTO wordbook(scope,owner_id,kind,wrong,correct,created_at,updated_at)"
             " VALUES('shared',NULL,'word','平果','旧值',?,?)", (now, "2026-01-01"))
conn.execute("INSERT INTO wordbook(scope,owner_id,kind,wrong,correct,created_at,updated_at)"
             " VALUES('shared',NULL,'word','平果','苹果',?,?)", (now, "2026-06-01"))
conn.commit(); conn.close()

sys.path.insert(0, os.environ["BACKEND_DIR"])
import app as A
A.init_db(); A.strip_photo_metadata()
from fastapi.testclient import TestClient
c = TestClient(A.app, raise_server_exceptions=False)
out = {}
out["old_token_login"] = c.get(
    "/api/tasks", headers={"Authorization": "Bearer old-plain-token"}).status_code
with A.db() as conn:
    out["session_hashed"] = conn.execute(
        "SELECT token FROM sessions").fetchone()[0]
    out["autoincrement"] = {
        t: "AUTOINCREMENT" in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (t,)).fetchone()[0].upper()
        for t in ("users", "tasks", "photos", "words", "exports")}
    out["clip_model"] = conn.execute(
        "SELECT model FROM clip_cache WHERE cache_key='abc'").fetchone()[0]
    out["export_cols"] = [r[1] for r in conn.execute("PRAGMA table_info(exports)")]
    out["shared_rows"] = [tuple(r) for r in conn.execute(
        "SELECT correct FROM wordbook WHERE scope='shared' AND wrong='平果'")]
    out["photo_status"] = conn.execute(
        "SELECT status FROM photos WHERE id=3").fetchone()[0]
    out["task_title"] = conn.execute(
        "SELECT title FROM tasks WHERE id=5").fetchone()[0]
with Image.open(data / "photos" / "old.jpg") as saved:
    out["exif_stripped"] = not dict(saved.getexif())
h = {"Authorization": "Bearer old-plain-token"}
c.delete("/api/tasks/5", headers=h)
out["new_task_id"] = c.post("/api/tasks", json={"title": "新"},
                            headers=h).json()["id"]
print("RESULT " + json.dumps(out, ensure_ascii=False))
'''
env = {**os.environ, "DATA_DIR": old_dir,
       "BACKEND_DIR": str(ROOT / "backend")}
proc = subprocess.run([sys.executable, "-c", old_code], env=env,
                      capture_output=True, text=True, timeout=120)
line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), "")
check("旧库迁移子进程跑通", bool(line), proc.stderr[-500:])
if line:
    mig = json.loads(line[7:])
    check("迁移后旧令牌仍可登录", mig["old_token_login"] == 200)
    check("存量明文令牌已哈希",
          mig["session_hashed"] == hashlib.sha256(b"old-plain-token").hexdigest())
    check("各表迁移为AUTOINCREMENT", all(mig["autoincrement"].values()),
          str(mig["autoincrement"]))
    check("clip_cache补model列并回填", mig["clip_model"] == A.TTS_MODEL)
    check("exports补word_count列", "word_count" in mig["export_cols"])
    check("共享词条去重留最新", mig["shared_rows"] == [["苹果"]],
          str(mig["shared_rows"]))
    check("recognizing状态复位", mig["photo_status"] == "done")
    check("存量照片EXIF清理", mig["exif_stripped"] is True)
    check("迁移保数据", mig["task_title"] == "旧听写")
    check("id永不复用", mig["new_task_id"] > 5, str(mig["new_task_id"]))

# ---------- 真 uvicorn 启动 + health + 静态托管 ----------
sock = socket.socket(); sock.bind(("127.0.0.1", 0))
port = sock.getsockname()[1]; sock.close()
srv_dir = tempfile.mkdtemp(prefix="dict-srv-")
srv = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "backend.app:app",
     "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
    cwd=ROOT, env={**os.environ, "DATA_DIR": srv_dir},
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
try:
    health = None
    for _ in range(60):
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/health", timeout=2) as resp:
                health = json.loads(resp.read())
            break
        except Exception:
            time.sleep(0.5)
    check("uvicorn启动health", health == {"ok": True})
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
        index = resp.read().decode()
        check("首页托管前端", 'id="app"' in index
              and resp.headers.get("Cache-Control") == "no-cache")
    m = re.search(r'/assets/[^"]+\.js', index)
    if m:
        req = urllib.request.Request(f"http://127.0.0.1:{port}{m.group(0)}",
                                     headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            check("JS长期缓存+gzip",
                  "immutable" in (resp.headers.get("Cache-Control") or "")
                  and resp.headers.get("Content-Encoding") == "gzip")
finally:
    srv.terminate()
    try:
        srv.wait(timeout=10)
    except subprocess.TimeoutExpired:
        srv.kill()

# ---------- 前端/部署文件静态复查（口径不变） ----------
vue = (ROOT / "frontend/src/App.vue").read_text(encoding="utf-8")
check("五步顺序不变", "['听写设置', '选照片', '核对词语', '批量生成', '拼接完成']" in vue)
steps_block = re.search(r'<ol class="steps">.*?</ol>', vue, re.S).group(0)
check("步骤条不可点", "@click" not in steps_block)
check("管理员纯管理界面", "view==='task' && task && user.role!=='admin'" in vue
      and "view==='admin' && user.role==='admin'" in vue)
check("播放器倍速0.75/1/1.25", "[0.75, 1, 1.25]" in vue)
check("整段播放底部播放条可暂停停止拖进度",
      'class="playbar"' in vue and "toggleBarPlay" in vue and "stopBar" in vue
      and "onBarSeekChange" in vue and "nowPlaying" in vue)
# 口径已由 alex 定版（审查修复第5轮复查）：第5步只留播放卡，
# 底部播放条只在第5步外；进第5步停残留整段播放，控件不脱节。
check("第5步只留播放卡不叠底部播放条（审查修复第5轮）",
      "if (this.view === 'task' && this.step === 5) return null" in vue
      and "if (n === 5 && this.nowPlaying) this.stopNowPlaying()" in vue
      and "mode: 'detail'" not in vue and "mode === 'detail'" not in vue)
check("吸顶头部不透明实色+深色适配（下滑不透字）",
      "--sticky-bg: #f6f7f9" in vue and "rgba(246,247,249" not in vue
      and ':root[data-theme="dark"]' in vue
      and "--sticky-bg: #15181d" in vue)
check("主题：外观三档+四主题色+localStorage+首屏同步应用",
      "跟随系统" in vue and "dictation-theme-mode" in vue
      and "dictation-accent" in vue and "applyThemeAttrs(_initTheme" in vue
      and all(f'data-accent="{a}"' in vue for a in ("teal", "orange", "violet"))
      and "setThemeMode" in vue and "setAccent" in vue
      and "localStorage.clear()" not in vue)
check("第5步查看清单弹窗+拼音切换+复制",
      "查看清单（答案）" in vue and "showWordlist" in vue
      and "带拼音（家长检查）" in vue and "不带拼音（学生）" in vue
      and "copyWordlist" in vue and "wordlistText" in vue)
check("导出清单Blob带BOM与charset",
      "text/plain;charset=utf-8" in vue and "\\ufeff" in vue
      and "with_pinyin=${withPinyin ? 1 : 0}" in vue)  # 第3轮：点击时锁定拼音版
check("长按功能框正在播显示停止播放",
      "nowPlaying.exportId===e.id" in vue and "■ 停止播放" in vue
      and "stopNowPlaying" in vue)
check("整段播完自动收起播放条", "if (this.nowPlaying) this.stopNowPlaying()" in vue)
check("照片前端压缩1600/JPEG0.8", "MAX_EDGE = 1600" in vue
      and "toBlob(r, 'image/jpeg', 0.8)" in vue)
check("共享试听未生成不触发重新生成", "共享听写只读，这个词还没生成" in vue)
check("会话过期回登录页", "_clearSession" in vue and "登录已失效，请重新登录" in vue)
check("触控区≥44px", "min-height: 44px" in vue and ".check-hit" in vue
      and "width: 44px; height: 44px" in vue)
check("375px窄屏适配", "@media (max-width: 480px)" in vue
      and "overflow-x: hidden" in vue)
readme = (ROOT / "README.md").read_text(encoding="utf-8")
dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
service = (ROOT / "deploy/dictation-audio.service").read_text(encoding="utf-8")
caddy = (ROOT / "deploy/Caddyfile.example").read_text(encoding="utf-8")
check("启动命令带--no-access-log（三处）",
      all("--no-access-log" in s for s in (readme, dockerfile, service)))
check("README写明64kbps与备份主密钥",
      "64kbps" in readme and ".master_key" in readme and "一起备份" in readme)
check("Caddy不开encode警告", "不要加 encode" in caddy
      and not re.search(r"^\s*encode\b", caddy, re.M))
dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
check("Docker构建不带data/node_modules",
      "data/" in dockerignore and "frontend/node_modules/" in dockerignore)
check("Dockerfile用npm ci", "npm ci" in dockerfile)

print("\n" + ("全部通过" if not fails else f"失败 {len(fails)} 项: {fails}"))
sys.exit(1 if fails else 0)
