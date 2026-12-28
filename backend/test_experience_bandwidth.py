#!/usr/bin/env python3
"""审查第5轮回归：体验与可维护性 + 整段播放 + 带宽优化。

运行：python3 backend/test_experience_bandwidth.py（需 fastapi/httpx/Pillow/ffmpeg）
覆盖：导出 64kbps 单声道与大小估算、整段播放 Range 流式且不绕鉴权、
inline 播放 vs attachment 下载、照片落盘压缩到 1600/缩略图鉴权、
识别图压缩口径、gzip 只压文本不碰 Range/音频、静态资源缓存头、
轻量估算接口、历史列表字段瘦身、分段导出元数据。
"""
import io, json, os, pathlib, random, subprocess, sys, tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-test5-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.6",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
A.synthesize = lambda uid, text, py, voice, speed, model=A.TTS_MODEL: (MP3, len(text) * 2)
A.recognize_image = lambda uid, data, mime="image/jpeg": ["苹果", "香蕉"]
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
for u in ("owner", "other"):
    c.post("/api/admin/users", json={"username": u, "password": "teacherpass",
                                     "display_name": u}, headers=admin)
H = {}
for u in ("owner", "other"):
    H[u] = {"Authorization": "Bearer " + c.post(
        "/api/login", json={"username": u, "password": "teacherpass"}).json()["token"]}
owner_token = H["owner"]["Authorization"].split()[1]

tid = c.post("/api/tasks", json={"title": "带宽测试"}, headers=H["owner"]).json()["id"]
for w in ("苹果", "香蕉", "橙子", "葡萄", "西瓜", "桃子"):
    c.post(f"/api/tasks/{tid}/words", json={"text": w}, headers=H["owner"])

# ---- 照片压缩口径 ----
# 模拟手机原图：3200x2400、带纹理，JPEG q92
random.seed(7)
img = Image.new("RGB", (3200, 2400), (245, 243, 238))
dr = ImageDraw.Draw(img)
for y in range(120, 2300, 90):
    for x in range(100, 3000, 130):
        dr.rectangle([x, y, x + 90, y + 55], outline=(40, 40, 40), width=4)
for _ in range(40000):
    x, y = random.randrange(3200), random.randrange(2400)
    img.putpixel((x, y), (random.randrange(256),) * 3)
buf = io.BytesIO(); img.save(buf, "JPEG", quality=92)
big_jpg = buf.getvalue()
print(f"模拟原图 {len(big_jpg)//1024}KB 3200x2400")
cleaned = A.clean_upload_image(big_jpg, ".jpg")
cimg = Image.open(io.BytesIO(cleaned))
check("落盘照片长边压到1600", max(cimg.size) == 1600, cimg.size)
check("落盘照片体积明显变小", len(cleaned) < len(big_jpg) * 0.6,
      (len(big_jpg), len(cleaned)))

# 识别图：已压好的 JPEG 原样发（不二次编码），大 PNG 压到 1600 q80
data, mime = A.compress_image(cleaned)
check("识别图JPEG直通不重压", data == cleaned and mime == "image/jpeg")
pbuf = io.BytesIO(); Image.new("RGB", (3000, 2000), "white").save(pbuf, "PNG")
data2, _ = A.compress_image(pbuf.getvalue())
check("识别图大图压到1600", max(Image.open(io.BytesIO(data2)).size) == 1600)

pid = c.post(f"/api/tasks/{tid}/photos",
             files=[("files", ("a.jpg", big_jpg, "image/jpeg"))],
             headers=H["owner"]).json()["photo_ids"][0]
r = c.get(f"/api/photos/{pid}/file?thumb=1", headers=H["owner"])
timg = Image.open(io.BytesIO(r.content))
check("缩略图480px且为JPEG", r.status_code == 200
      and max(timg.size) <= 480 and r.headers["content-type"].startswith("image/jpeg"),
      (r.status_code, timg.size))
check("缩略图比原图小得多", len(r.content) < len(cleaned) // 3,
      (len(r.content), len(cleaned)))
check("缩略图未登录401", c.get(f"/api/photos/{pid}/file?thumb=1").status_code == 401)
check("缩略图他人私密404",
      c.get(f"/api/photos/{pid}/file?thumb=1", headers=H["other"]).status_code == 404)
check("原图仍可取且已压缩",
      max(Image.open(io.BytesIO(
          c.get(f"/api/photos/{pid}/file", headers=H["owner"]).content)).size) == 1600)

# ---- 生成 + 分段导出（每段一个播放器/段选择的数据基础）----
c.patch(f"/api/tasks/{tid}", json={"settings": {"segment_on": True, "segment_size": 5}},
        headers=H["owner"])
c.post(f"/api/tasks/{tid}/generate", json={}, headers=H["owner"])
exp = c.post(f"/api/tasks/{tid}/export", headers=H["owner"]).json()["exports"]
check("分段导出2段且带大小", len(exp) == 2
      and all(e["size_bytes"] > 0 and not e["missing"] for e in exp), exp)
detail = c.get(f"/api/tasks/{tid}", headers=H["owner"]).json()
check("详情导出带size_bytes",
      all(e["size_bytes"] > 0 for e in detail["exports"]), detail["exports"])
est = detail["estimate"]
check("估算含64kbps与大小", est["bitrate_kbps"] == 64
      and abs(est["est_bytes"] - est["seconds"] * 8000) <= 8000, est)

# 导出文件真实码率/声道
with A.db() as conn:
    fname = conn.execute("SELECT filename FROM exports WHERE id=?",
                         (exp[0]["id"],)).fetchone()["filename"]
probe = subprocess.run(
    ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,channels,bit_rate",
     "-of", "json", str(A.EXPORT_DIR / fname)],
    capture_output=True, text=True, check=True).stdout
stream = json.loads(probe)["streams"][0]
check("导出MP3为64kbps单声道", stream["codec_name"] == "mp3"
      and stream["channels"] == 1
      and 56000 <= int(stream["bit_rate"]) <= 72000, stream)

# ---- 整段播放 Range：流式、不绕鉴权、inline/attachment 分开 ----
eid = exp[0]["id"]
full = c.get(f"/api/exports/{eid}/file?inline=1&token={owner_token}")
check("inline播放200且类型正确", full.status_code == 200
      and full.headers["content-type"].startswith("audio/mpeg")
      and full.headers.get("content-disposition", "").startswith("inline")
      and full.headers.get("accept-ranges") == "bytes", full.headers)
part = c.get(f"/api/exports/{eid}/file?inline=1&token={owner_token}",
             headers={"Range": "bytes=100-199"})
check("Range回206分段字节", part.status_code == 206
      and part.content == full.content[100:200]
      and part.headers.get("content-range", "").startswith("bytes 100-199/")
      and part.headers["content-type"].startswith("audio/mpeg"),
      (part.status_code, part.headers.get("content-range")))
suffix = c.get(f"/api/exports/{eid}/file?inline=1&token={owner_token}",
               headers={"Range": "bytes=-50"})
check("Range后缀段", suffix.status_code == 206
      and suffix.content == full.content[-50:], suffix.status_code)
check("Range越界416", c.get(f"/api/exports/{eid}/file?token={owner_token}",
      headers={"Range": "bytes=99999999-"}).status_code == 416)
check("Range未登录401不绕鉴权",
      c.get(f"/api/exports/{eid}/file?inline=1",
            headers={"Range": "bytes=0-99"}).status_code == 401)
check("Range他人私密404不绕鉴权",
      c.get(f"/api/exports/{eid}/file?inline=1", headers={
          **H["other"], "Range": "bytes=0-99"}).status_code == 404)
dl = c.get(f"/api/exports/{eid}/file?name=x.mp3&token={owner_token}")
check("下载仍为attachment",
      dl.headers.get("content-disposition", "").startswith("attachment"),
      dl.headers.get("content-disposition"))
clip_key = detail["words"][0]["clip_key"]
check("片段Range同样206",
      c.get(f"/api/clips/{clip_key}?token={owner_token}",
            headers={"Range": "bytes=0-9"}).status_code == 206)

# ---- 轻量估算接口 ----
r = c.get(f"/api/tasks/{tid}/estimate", headers=H["owner"])
body = r.json()
check("轻量估算形状", r.status_code == 200
      and set(body) == {"duplicates", "estimate", "status", "exports", "word_order"}
      and len(body["word_order"]) == 6 and len(body["exports"]) == 2, body.keys())
check("轻量估算他人404",
      c.get(f"/api/tasks/{tid}/estimate", headers=H["other"]).status_code == 404)
check("轻量估算未登录401", c.get(f"/api/tasks/{tid}/estimate").status_code == 401)

# ---- 135 词：gzip 压 JSON、列表瘦身 ----
with A.db() as conn:
    for i in range(129):
        conn.execute(
            "INSERT INTO words(task_id,text,pinyin,polyphone,selected,status,"
            "sort_orig,sort_dict) VALUES(?,?,?,?,1,'pending',?,?)",
            (tid, f"词语{i}", '["cí","yǔ"]', "{}", 100 + i, 100 + i))
r = c.get(f"/api/tasks/{tid}", headers={**H["owner"], "Accept-Encoding": "gzip"})
check("大JSON响应gzip", r.headers.get("content-encoding") == "gzip"
      and len(r.json()["words"]) == 135, r.headers.get("content-encoding"))
r = c.get(f"/api/exports/{eid}/file?inline=1&token={owner_token}",
          headers={"Range": "bytes=0-99", "Accept-Encoding": "gzip"})
check("Range音频不gzip", r.status_code == 206
      and "content-encoding" not in r.headers, r.headers.get("content-encoding"))
r = c.get("/api/tasks", headers=H["owner"])
check("历史列表字段瘦身", r.status_code == 200 and r.json()
      and "settings" not in r.json()[0] and "shared_with" not in r.json()[0]
      and r.json()[0]["word_count"] >= 2, r.json()[:1])

# ---- 静态资源缓存头（前端已构建时）----
dist = pathlib.Path(__file__).resolve().parent.parent / "frontend" / "dist"
if dist.exists():
    asset = next((dist / "assets").glob("*.js")).name
    r = c.get(f"/assets/{asset}", headers={"Accept-Encoding": "gzip"})
    check("JS长期缓存immutable", "immutable" in r.headers.get("cache-control", ""),
          r.headers.get("cache-control"))
    check("JS gzip传输", r.headers.get("content-encoding") == "gzip",
          r.headers.get("content-encoding"))
    r = c.get("/")
    check("index.html no-cache", "no-cache" in r.headers.get("cache-control", ""),
          r.headers.get("cache-control"))
else:
    print("SKIP 静态资源检查（frontend/dist 未构建）")

print("\n" + ("全部通过" if not fails else f"{len(fails)} 项失败: {fails}"))
sys.exit(1 if fails else 0)
