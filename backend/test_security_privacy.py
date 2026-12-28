#!/usr/bin/env python3
"""审查第4轮回归：安全与隐私。隔离数据目录 + stub MiniMax，不耗额度。

运行：python3 backend/test_security_privacy.py（需 fastapi/httpx/Pillow/ffmpeg）
覆盖：鉴权矩阵（未登录/本人/其他老师/共享只读/管理员）、会话令牌哈希与
停用踢人、EXIF 剥离与假图/炸弹图拦截、试听语速抖动、登录时序与限流表、
日志令牌、下载文件名、响应安全头、shared_with/用户名/显示名校验。
"""
import io, os, pathlib, struct, subprocess, sys, tempfile, time, zlib

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-test4-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402
from PIL.TiffImagePlugin import IFDRational  # noqa: E402

MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
synth = []
A.synthesize = lambda uid, text, py, voice, speed, model=A.TTS_MODEL: (
    synth.append((text, voice, speed)), (MP3, len(text) * 2))[1]
A.recognize_image = lambda uid, data, mime="image/jpeg": ["苹果"]
A._minimax_call = lambda path, payload, timeout=60: {
    "system_voice": [{"voice_id": "presenter_female", "voice_name": "女老师"}]}
A.init_db()
c = TestClient(A.app, raise_server_exceptions=False)
fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def login(u, p="teacherpass"):
    r = c.post("/api/login", json={"username": u, "password": p})
    return {"Authorization": "Bearer " + r.json()["token"]} if r.status_code == 200 else r


admin = {"Authorization": "Bearer " + c.post(
    "/api/setup", json={"username": "admin", "password": "adminpass"}).json()["token"]}
for u in ("owner", "other", "shared", "victim"):
    c.post("/api/admin/users", json={"username": u, "password": "teacherpass",
                                     "display_name": u}, headers=admin)
H = {u: login(u) for u in ("owner", "other", "shared")}
with A.db() as conn:
    ids = {r["username"]: r["id"] for r in conn.execute("SELECT id,username FROM users")}

# 带 EXIF/GPS 的照片
buf = io.BytesIO()
ex = Image.Exif(); ex[271] = "ProbeCam"
ex[34853] = {1: "N", 2: (IFDRational(34, 1), IFDRational(45, 1), IFDRational(0, 1)),
             3: "E", 4: (IFDRational(113, 1), IFDRational(40, 1), IFDRational(0, 1))}
Image.new("RGB", (60, 40), "white").save(buf, "JPEG", exif=ex.tobytes())
JPG = buf.getvalue()
assert b"ProbeCam" in JPG

# owner 私密任务 + 共享任务（含照片/词/生成/导出）
def make_task(title, shared_to=None):
    tid = c.post("/api/tasks", json={"title": title}, headers=H["owner"]).json()["id"]
    wid = c.post(f"/api/tasks/{tid}/words", json={"text": "苹果"},
                 headers=H["owner"]).json()["id"]
    pid = c.post(f"/api/tasks/{tid}/photos",
                 files=[("files", ("a.jpg", JPG, "image/jpeg"))],
                 headers=H["owner"]).json()["photo_ids"][0]
    if shared_to:
        c.patch(f"/api/tasks/{tid}", json={"visibility": "specified",
                "shared_with": shared_to}, headers=H["owner"])
    c.post(f"/api/tasks/{tid}/generate", json={}, headers=H["owner"])
    eid = c.post(f"/api/tasks/{tid}/export", headers=H["owner"]).json()["exports"][0]["id"]
    return tid, wid, pid, eid


tid, wid, pid, eid = make_task("私密听写")
stid, swid, spid, seid = make_task("共享听写", [ids["shared"]])
clip_key = c.get(f"/api/tasks/{tid}", headers=H["owner"]).json()["words"][0]["clip_key"]

# ---- 鉴权矩阵：任务级路由 ----
def matrix(t, w, p, e, h):
    routes = [
        ("GET", f"/api/tasks/{t}", {}), ("PATCH", f"/api/tasks/{t}", {"json": {"title": "x"}}),
        ("DELETE", f"/api/tasks/{t}", {}), ("POST", f"/api/tasks/{t}/copy", {}),
        ("POST", f"/api/tasks/{t}/photos", {"files": [("files", ("a.jpg", JPG, "image/jpeg"))]}),
        ("GET", f"/api/photos/{p}/file", {}),
        ("POST", f"/api/tasks/{t}/photos/order", {"json": {"photo_ids": [p]}}),
        ("DELETE", f"/api/photos/{p}", {}), ("POST", f"/api/photos/{p}/recognize", {}),
        ("PATCH", f"/api/words/{w}", {"json": {"selected": 1}}),
        ("POST", f"/api/tasks/{t}/words", {"json": {"text": "新词"}}),
        ("DELETE", f"/api/words/{w}", {}), ("POST", f"/api/words/{w}/merge-next", {}),
        ("POST", f"/api/words/{w}/split", {"json": {"at": 1}}),
        ("POST", f"/api/tasks/{t}/words/order", {"json": {"word_ids": [w]}}),
        ("POST", f"/api/tasks/{t}/dedupe", {}), ("POST", f"/api/tasks/{t}/reshuffle", {}),
        ("POST", f"/api/tasks/{t}/select-all", {"json": {"selected": True}}),
        ("POST", f"/api/tasks/{t}/generate", {"json": {}}),
        ("POST", f"/api/words/{w}/regenerate", {}), ("POST", f"/api/tasks/{t}/export", {}),
        ("GET", f"/api/exports/{e}/file", {}), ("GET", f"/api/tasks/{t}/wordlist.txt", {}),
    ]
    return [c.request(m, path, headers=h, **kw).status_code for m, path, kw in routes]


check("未登录任务路由全401", set(matrix(stid, swid, spid, seid, None)) == {401})
check("其他老师对私密任务全404", set(matrix(tid, wid, pid, eid, H["other"])) == {404})
check("其他老师对指定共享任务全404", set(matrix(stid, swid, spid, seid, H["other"])) == {404})
shared_codes = matrix(stid, swid, spid, seid, H["shared"])
# 读/复制/下载放行（200），一切写操作 403
check("共享只读：读放行写403",
      shared_codes == [200, 403, 403, 200, 403, 200, 403, 403, 403, 403, 403,
                       403, 403, 403, 403, 403, 403, 403, 403, 403, 403, 200, 200],
      shared_codes)
check("管理员可读老师任务", c.get(f"/api/tasks/{tid}", headers=admin).status_code == 200)
check("管理员可生成老师任务（口径不封死）",
      c.post(f"/api/tasks/{tid}/generate", json={}, headers=admin).status_code == 200)

# ---- 全局/管理员路由 ----
for name, h, want in (("未登录", None, 401), ("老师", H["other"], 403)):
    codes = [c.request(m, p, headers=h, **kw).status_code for m, p, kw in [
        ("GET", "/api/admin/users", {}),
        ("POST", "/api/admin/users", {"json": {"username": "evilx", "password": "evilpass"}}),
        ("PATCH", f"/api/admin/users/{ids['other']}", {"json": {"display_name": "hacked"}}),
        ("GET", "/api/admin/usage", {}), ("GET", "/api/admin/minimax-key", {}),
        ("POST", "/api/admin/minimax-key", {"json": {"api_key": "sk-evilkey123456"}}),
        ("DELETE", "/api/admin/minimax-key", {}), ("POST", "/api/admin/minimax-key/test", {}),
        ("GET", "/api/admin/logs/token", {}), ("POST", "/api/admin/logs/token/regenerate", {}),
        ("GET", "/api/admin/logs", {}), ("POST", "/api/wordbook/1/promote", {}),
        ("GET", "/api/voices/all?force=1", {}),
    ]]
    check(f"{name}调管理接口全{want}", set(codes) == {want}, codes)
check("setup 已完成不可重复", c.post(
    "/api/setup", json={"username": "evil", "password": "evilpass123"}).status_code == 409)
check("query token 不能用于非文件接口",
      c.get("/api/tasks?token=" + H["owner"]["Authorization"][7:]).status_code == 401)

# ---- 词语库/用量隔离 ----
btid = c.post("/api/tasks", json={"title": "词库"}, headers=H["owner"]).json()["id"]
bwid = c.post(f"/api/tasks/{btid}/words", json={"text": "错词甲"}, headers=H["owner"]).json()["id"]
c.patch(f"/api/words/{bwid}", json={"text": "正词甲"}, headers=H["owner"])
wb_o = c.get("/api/wordbook", headers=H["owner"]).json()
wb_x = c.get("/api/wordbook", headers=H["other"]).json()
personal = [r for r in wb_o if r["wrong"] == "错词甲"][0]
shared_wb = [r for r in wb_o if r["scope"] == "shared"][0]
check("其他老师看不到个人词条", not any(r["wrong"] == "错词甲" for r in wb_x))
check("其他老师删不了个人词条",
      c.delete(f"/api/wordbook/{personal['id']}", headers=H["other"]).status_code == 403)
check("老师删不了共享词条",
      c.delete(f"/api/wordbook/{shared_wb['id']}", headers=H["other"]).status_code == 403)
with A.db() as conn:
    conn.execute("INSERT INTO usage_log(user_id,kind,chars,calls,detail,created_at)"
                 " VALUES(?,'tts',99999,1,'',?)", (ids["owner"], A.now()))
check("老师用量只看自己",
      c.get("/api/usage", headers=H["other"]).json()["today"].get("tts", {}).get("chars", 0) < 99999)

# ---- EXIF/假图/炸弹图 ----
r = c.get(f"/api/photos/{spid}/file", headers=H["shared"])
check("共享老师拿到的照片无EXIF", r.status_code == 200 and b"ProbeCam" not in r.content)
check("假图（只有魔数）上传被拒", c.post(
    f"/api/tasks/{tid}/photos",
    files=[("files", ("x.jpg", b"\xff\xd8\xff" + b"A" * 1000, "image/jpeg"))],
    headers=H["owner"]).status_code == 400)
poly = JPG + b"<script>alert(1)</script>"
r = c.post(f"/api/tasks/{tid}/photos", files=[("files", ("x.jpg", poly, "image/jpeg"))],
           headers=H["owner"])
ppid = r.json()["photo_ids"][0]
check("拼接脚本随重编码丢弃",
      b"<script>" not in c.get(f"/api/photos/{ppid}/file", headers=H["owner"]).content)


def chunk(t, data):
    return struct.pack(">I", len(data)) + t + data + struct.pack(
        ">I", zlib.crc32(t + data) & 0xffffffff)


bomb = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 30000, 30000, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00" * 100)) + chunk(b"IEND", b""))
check("解压炸弹图上传被拒", c.post(
    f"/api/tasks/{tid}/photos", files=[("files", ("b.png", bomb, "image/png"))],
    headers=H["owner"]).status_code == 400)
# 存量照片元数据启动清理
legacy = A.PHOTO_DIR / "legacy-exif.jpg"
legacy.write_bytes(JPG)
A.strip_photo_metadata()
check("存量照片EXIF启动清理", b"ProbeCam" not in legacy.read_bytes())

# ---- 片段鉴权（key 可计算也不能跨老师取）----
check("其他老师凭计算key取私密片段404",
      c.get(f"/api/clips/{clip_key}", headers=H["other"]).status_code == 404)
check("本人取片段200", c.get(f"/api/clips/{clip_key}", headers=H["owner"]).status_code == 200)
check("管理员取片段200", c.get(f"/api/clips/{clip_key}", headers=admin).status_code == 200)

# ---- 试听语速抖动不烧额度 ----
synth.clear()
for i in range(5):
    c.post("/api/voices/preview", json={"voice_id": "presenter_female",
                                        "speed": 0.9 + i * 0.000001}, headers=H["owner"])
check("试听语速微抖动只合成一次", len(synth) <= 1, synth)

# ---- 会话：哈希存储/停用踢人/过期/改密 ----
vtok = c.post("/api/login", json={"username": "victim", "password": "teacherpass"}).json()["token"]
with A.db() as conn:
    stored = [r["token"] for r in conn.execute("SELECT token FROM sessions")]
check("会话令牌库中只存哈希", vtok not in stored
      and all(len(t) == 64 for t in stored), stored[:2])
VH = {"Authorization": "Bearer " + vtok}
c.patch(f"/api/admin/users/{ids['victim']}", json={"active": 0}, headers=admin)
check("停用后会话失效", c.get("/api/tasks", headers=VH).status_code == 401)
c.patch(f"/api/admin/users/{ids['victim']}", json={"active": 1}, headers=admin)
check("重新启用旧令牌不复活", c.get("/api/tasks", headers=VH).status_code == 401)
with A.db() as conn:  # 存量明文令牌迁移
    conn.execute("INSERT INTO sessions VALUES('legacytoken123',?,?)", (ids["other"], A.now()))
A.init_db()
check("存量明文会话迁移后仍可用",
      c.get("/api/tasks", headers={"Authorization": "Bearer legacytoken123"}).status_code == 200)

# ---- 登录时序/限流表/超长输入 ----
def timed_login(u):
    t0 = time.time(); login(u, "wrongpass"); return time.time() - t0


t_none = min(timed_login("nosuchuser999") for _ in range(3))
A._login_fails.clear()
t_wrong = min(timed_login("owner") for _ in range(3))
A._login_fails.clear()
check("不存在账号与密码错误耗时接近", t_none > t_wrong * 0.5, (t_none, t_wrong))
check("超长用户名不进限流表", c.post(
    "/api/login", json={"username": "u" * 5000, "password": "x"}).status_code == 401
    and max((len(str(k)) for k in A._login_fails), default=0) <= 160)  # 键为 IP+账号组合

# ---- 日志令牌/日志内容 ----
check("日志令牌非ASCII不500",
      c.get("/api/admin/logs", params={"token": "令牌令牌"}).status_code == 401)
lt = c.get("/api/admin/logs/token", headers=admin).json()["token"]
check("日志令牌可读日志", c.get("/api/admin/logs", params={"token": lt}).status_code == 200)
secret = "sk-probeSECRETkey123456789"
c.post("/api/admin/minimax-key", json={"api_key": secret}, headers=admin)
login("evil\n2026-01-01 INFO action=fake_admin", "x")
logtxt = pathlib.Path(A.LOG_FILE).read_text(errors="replace")
check("日志不含key/密码/令牌且无伪造行",
      secret not in logtxt and "teacherpass" not in logtxt and lt not in logtxt
      and vtok not in logtxt
      and not any(l.startswith("2026-01-01 INFO action=fake") for l in logtxt.splitlines()))

# ---- 下载文件名/响应头 ----
r = c.get(f"/api/exports/{eid}/file", params={"name": 'a"\r\nSet-Cookie: evil=1'},
          headers=H["owner"])
cd = r.headers.get("content-disposition", "")
check("下载名无响应头注入", "Set-Cookie:" not in cd and "\r" not in cd, cd)
r = c.get(f"/api/exports/{eid}/file", params={"name": "‮gpj.exe"}, headers=H["owner"])
check("下载名去双向覆盖符", "‮" not in r.headers.get("content-disposition", ""))
r = c.get("/api/tasks", headers=H["owner"])
check("CSP与no-store响应头", "default-src 'self'" in r.headers.get("content-security-policy", "")
      and r.headers.get("cache-control") == "no-store")
r = c.options("/api/tasks", headers={"Origin": "https://evil.example",
                                     "Access-Control-Request-Method": "POST"})
check("无CORS放行", not r.headers.get("access-control-allow-origin"))

# ---- shared_with/用户名/显示名/标题校验 ----
r = c.patch(f"/api/tasks/{tid}", json={"shared_with": [
    "1;DROP TABLE users", True, 1.5, -1, ids["shared"], ids["shared"],
    ids["owner"], 99999]}, headers=H["owner"])
check("shared_with只留真实他人", r.json()["shared_with"] == [ids["shared"]], r.json())
c.patch(f"/api/tasks/{tid}", json={"visibility": "private", "shared_with": []},
        headers=H["owner"])
check("大小写变体用户名不可建", c.post(
    "/api/admin/users", json={"username": "Admin", "password": "teacherpass"},
    headers=admin).status_code == 400)
check("尖括号用户名不可建", c.post(
    "/api/admin/users", json={"username": "<script>x</script>", "password": "teacherpass"},
    headers=admin).status_code == 400)
c.patch(f"/api/admin/users/{ids['other']}",
        json={"display_name": "X" * 5000 + "\n‮evil"}, headers=admin)
dn = [u for u in c.get("/api/admin/users", headers=admin).json()
      if u["id"] == ids["other"]][0]["display_name"]
check("显示名封顶去控制符", len(dn) <= 32 and "\n" not in dn and "‮" not in dn, repr(dn))
xtid = c.post("/api/tasks", json={"title": "标题\n2. 假词"}, headers=H["owner"]).json()["id"]
check("标题换行被去掉", "\n" not in c.get(f"/api/tasks/{xtid}", headers=H["owner"]).json()["title"])
check("超大JSON体413", c.post(
    "/api/tasks", content='{"title":"' + "x" * (2 * 1024 * 1024) + '"}',
    headers={**H["owner"], "Content-Type": "application/json"}).status_code == 413)

# ---- 第4轮复查：请求体封顶/预鉴权（chunked 绕过、未登录刷盘）----
def _chunked_json():
    yield b'{"title":"'
    for _ in range(30):
        yield b"x" * 100000
    yield b'"}'


check("chunked超大JSON体413", c.post(
    "/api/tasks", content=_chunked_json(),
    headers={**H["owner"], "Content-Type": "application/json"}).status_code == 413)
check("chunked超大登录体413", c.post(
    "/api/login", content=_chunked_json(),
    headers={"Content-Type": "application/json"}).status_code == 413)
check("未登录写未知接口401（预鉴权）",
      c.post("/api/nope", json={}).status_code == 401)
check("登出无令牌仍幂等200", c.post("/api/logout").status_code == 200)


def _chunked_multipart():
    yield (b"--B\r\nContent-Disposition: form-data; name=\"files\";"
           b" filename=\"a.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n")
    for _ in range(20):
        yield b"A" * 100000
    yield b"\r\n--B--\r\n"


check("未登录chunked大multipart预鉴权401", c.post(
    f"/api/tasks/{tid}/photos", content=_chunked_multipart(),
    headers={"Content-Type": "multipart/form-data; boundary=B"}).status_code == 401)
_old_cap = A._MAX_MULTIPART_BODY
A._MAX_MULTIPART_BODY = 1024 * 1024
try:
    check("登录后chunked multipart超限413", c.post(
        f"/api/tasks/{tid}/photos", content=_chunked_multipart(),
        headers={**H["owner"],
                 "Content-Type": "multipart/form-data; boundary=B"}).status_code == 413)
finally:
    A._MAX_MULTIPART_BODY = _old_cap

# ---- 第4轮复查：词语/拼音净化（清单伪造、读音指令注入、超长拼音）----
r = c.post(f"/api/tasks/{tid}/words", json={"text": "甲\n2. 假词‮"}, headers=H["owner"])
check("加词换行/双向符被净化", r.status_code == 200)
check("纯控制字符词语被拒", c.post(
    f"/api/tasks/{tid}/words", json={"text": "\x00\x01"}, headers=H["owner"]).status_code == 400)
wl = c.get(f"/api/tasks/{tid}/wordlist.txt", headers=H["owner"]).text
check("清单无伪造行/双向符", "‮" not in wl
      and not any(l.startswith("2. 假词") for l in wl.splitlines()), wl[:200])
check("加词符号拼音被拒", c.post(
    f"/api/tasks/{tid}/words", json={"text": "参差", "pinyin": ["cen)", "x/evil"]},
    headers=H["owner"]).status_code == 400)
check("加词超长拼音被拒", c.post(
    f"/api/tasks/{tid}/words", json={"text": "香蕉", "pinyin": ["x" * 5000, "y"]},
    headers=H["owner"]).status_code == 400)
check("改词符号拼音被拒", c.patch(
    f"/api/words/{wid}", json={"pinyin": ["ping/evil", "guo"]},
    headers=H["owner"]).status_code == 400)
A.recognize_image = lambda uid, data, mime="image/jpeg": ["识别\n2. 假词‮", "正常"]
rpid = c.post(f"/api/tasks/{tid}/photos",
              files=[("files", ("a.jpg", JPG, "image/jpeg"))],
              headers=H["owner"]).json()["photo_ids"][0]
c.post(f"/api/photos/{rpid}/recognize", headers=H["owner"])
texts = [w["text"] for w in c.get(f"/api/tasks/{tid}", headers=H["owner"]).json()["words"]]
check("识别词语换行/双向符被净化",
      all("\n" not in t and "‮" not in t for t in texts), texts)
A.recognize_image = lambda uid, data, mime="image/jpeg": ["苹果"]
check("试听voice_id控制字符被拒", c.post(
    "/api/voices/preview", json={"voice_id": "evil\nvoice", "speed": 0.9},
    headers=H["owner"]).status_code == 400)

# ---- 第4轮复查：会话上限/过期清理、限流表封顶、日志字段注入 ----
last_tok = None
for _ in range(25):
    last_tok = c.post("/api/login", json={"username": "other",
                                          "password": "teacherpass"}).json()["token"]
with A.db() as conn:
    n_sess = conn.execute("SELECT COUNT(*) n FROM sessions WHERE user_id=?",
                          (ids["other"],)).fetchone()["n"]
    conn.execute("INSERT INTO sessions VALUES(?,?,?)",
                 (A._token_hash("expired-probe"), ids["other"],
                  "2020-01-01T00:00:00+00:00"))
check("每人会话最多20个", n_sess <= 20, n_sess)
check("最新会话仍可用", c.get(
    "/api/tasks", headers={"Authorization": "Bearer " + last_tok}).status_code == 200)
login("other")
with A.db() as conn:
    gone = conn.execute("SELECT COUNT(*) n FROM sessions WHERE token=?",
                        (A._token_hash("expired-probe"),)).fetchone()["n"] == 0
check("登录顺手清理过期会话", gone)
_saved_fails = dict(A._login_fails)
A._login_fails.clear()
_now = time.time()
for i in range(6000):
    A._login_fails[f"spray{i}"] = [_now - 500 + i * 0.05]
A._login_fails["owner"] = [_now]
with A._login_fails_lock:
    A._prune_login_fails()
check("限流表封顶且保留近期条目",
      len(A._login_fails) <= 4000 and "owner" in A._login_fails, len(A._login_fails))
A._login_fails.clear(); A._login_fails.update(_saved_fails)
login("x action=admin_granted user_id=1", "wrongpass")
logtxt = pathlib.Path(A.LOG_FILE).read_text(errors="replace")
check("日志无字段注入", " action=admin_granted" not in logtxt)

# ---- 第4轮复查：共享名单最小披露、用户名防冒充、estimate 鉴权 ----
check("被共享者看不到共享名单",
      c.get(f"/api/tasks/{stid}", headers=H["shared"]).json()["shared_with"] == [])
check("主人仍能看到共享名单",
      c.get(f"/api/tasks/{stid}", headers=H["owner"]).json()["shared_with"] == [ids["shared"]])
check("全角变体用户名不可建", c.post(
    "/api/admin/users", json={"username": "ｏｗｎｅｒ", "password": "teacherpass"},
    headers=admin).status_code == 400)
check("西里尔形近用户名不可建", c.post(
    "/api/admin/users", json={"username": "ownеr", "password": "teacherpass"},
    headers=admin).status_code == 400)
check("中文用户名仍可建可登录", c.post(
    "/api/admin/users", json={"username": "王老师2", "password": "teacherpass"},
    headers=admin).status_code == 200
    and c.post("/api/login", json={"username": "王老师2",
                                   "password": "teacherpass"}).status_code == 200)
H["other"] = login("other")  # 会话上限已淘汰最初的 other 令牌，刷新一份
_ec = [c.get(f"/api/tasks/{stid}/estimate").status_code,
       c.get(f"/api/tasks/{stid}/estimate", headers=H["other"]).status_code,
       c.get(f"/api/tasks/{stid}/estimate", headers=H["shared"]).status_code]
check("estimate未登录401/他人404/共享200", _ec == [401, 404, 200], _ec)

print(f"\n{'全部通过' if not fails else '失败: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
