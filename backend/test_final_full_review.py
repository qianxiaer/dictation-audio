#!/usr/bin/env python3
"""最后全量审查（五轮后）交叉复查回归：修复引入的回归/不一致。

覆盖：增量分享界面名单、生成接口先鉴权、撤销恢复含数字词、
跨会话试听忙标记、功能框保存失败重载竞态。
运行：python3 backend/test_final_full_review.py（stub MiniMax，不耗额度）
"""
import os, pathlib, subprocess, sys, tempfile, threading, time

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-finalfull-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
delay = [0.0]


def fake_synth(uid, text, py, voice, speed, model=A.TTS_MODEL):
    if delay[0]:
        time.sleep(delay[0])
    return MP3, len(text) * 2


A.synthesize = fake_synth
A.init_db()
c = TestClient(A.app, raise_server_exceptions=False)
fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name
          + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def H(t):
    return {"Authorization": "Bearer " + t}


admin = H(c.post("/api/setup", json={"username": "admin",
                                      "password": "adminpass1"}).json()["token"])
ids = {}
for u in ("wang", "li"):
    ids[u] = c.post("/api/admin/users", headers=admin, json={
        "username": u, "password": "teacherpass"}).json()["id"]
wang = H(c.post("/api/login", json={"username": "wang",
                                    "password": "teacherpass"}).json()["token"])
li = H(c.post("/api/login", json={"username": "li",
                                  "password": "teacherpass"}).json()["token"])

# 增量分享：服务器名单含新勾老师（前端响应处理见静态检查）
tid = c.post("/api/tasks", json={"title": "分享检查"}, headers=wang).json()["id"]
c.patch(f"/api/tasks/{tid}", headers=wang,
        json={"visibility": "specified", "shared_add": [ids["li"]]})
check("增量分享服务器名单正确",
      c.get(f"/api/tasks/{tid}", headers=wang).json()["shared_with"] == [ids["li"]])

# 生成接口先鉴权：主人生成中，他人请求只回 404 不能 409 泄露状态
tid2 = c.post("/api/tasks", json={"title": "生成检查"}, headers=wang).json()["id"]
for t in ("一二", "三四", "五六"):
    c.post(f"/api/tasks/{tid2}/words", json={"text": t}, headers=wang)
delay[0] = 0.3
res = {}
th = threading.Thread(target=lambda: res.__setitem__(
    "gen", c.post(f"/api/tasks/{tid2}/generate", json={}, headers=wang).status_code))
th.start()
time.sleep(0.1)
check("他人生成中请求404不泄露",
      c.post(f"/api/tasks/{tid2}/generate", json={}, headers=li).status_code == 404)
check("主人生成中连点仍409",
      c.post(f"/api/tasks/{tid2}/generate", json={}, headers=wang).status_code == 409)
th.join()
delay[0] = 0.0
check("生成最终完成", res.get("gen") == 200, str(res))

# 撤销恢复含数字词：自动拼音带数字不能被拼音净化误拒，注入仍拒
c.post(f"/api/tasks/{tid2}/words", json={"text": "第3课"}, headers=wang)
task = c.get(f"/api/tasks/{tid2}", headers=wang).json()
snap = [w for w in task["words"] if w["text"] == "第3课"][0]
c.delete(f"/api/words/{snap['id']}", headers=wang)
r = c.post(f"/api/tasks/{tid2}/words", headers=wang, json={
    "text": snap["text"], "selected": snap["selected"], "pinyin": snap["pinyin"],
    "repeat_override": snap["repeat_override"],
    "pause_override": snap["pause_override"], "sort_dict": snap["sort_dict"],
    "photo_id": snap["photo_id"], "auto_corrected": bool(snap["auto_corrected"]),
    "original_text": snap["original_text"], "clip_key": snap["clip_key"]})
check("撤销恢复含数字词", r.status_code == 200,
      f"{r.status_code} {r.text} py={snap['pinyin']}")
check("拼音注入仍被拒", c.post(f"/api/tasks/{tid2}/words", headers=wang, json={
    "text": "参差", "pinyin": ["cen)", "x/evil"]}).status_code == 400)
check("拼音空白注入仍被拒", c.post(f"/api/tasks/{tid2}/words", headers=wang, json={
    "text": "参差", "pinyin": ["cen (ci1)", "ci"]}).status_code == 400)

# 前端静态：五轮交叉不一致修复点
vue = (ROOT / "frontend/src/App.vue").read_text()
check("第5步增量分享响应不被旧名单覆盖",
      # 修复第2轮起 patchTask 以服务器响应为准，不再本地盖旧名单
      "fresh.shared_with = local.shared_with" not in vue
      and "{ shared_add: [uid] }" in vue)
check("跨会话不重置试听忙标记",
      "_nextPreview = null; this._previewBusy = false" not in vue)
check("功能框保存失败排队时不重载旧快照",
      "_sheetPatchCount || 0) <= 1" in vue)

print(f"\n{'ALL PASS' if not fails else 'FAILURES: ' + str(fails)}")
sys.exit(1 if fails else 0)
