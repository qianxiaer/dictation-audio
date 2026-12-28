#!/usr/bin/env python3
"""审查修复第2轮回归：数据一致性与状态同步。

后端：改词（勾选/读音）与单字重新生成响应带任务有效状态
（task_status/has_stale_export），与详情对账一致，无变化/未勾选
不过度失效。前端：静态断言状态同步接线（本地先置 stale、响应
同步、步进/生成/拼接/完成前等编辑落库、估算失败重试、设置失败
带最新值重试或回退、patchTask 以服务器为准、待重新拼接落点与
第 5 步缺口引导）。隔离数据目录 + stub MiniMax，不耗额度。
运行：python3 backend/test_state_sync_r2.py
"""
import os, pathlib, subprocess, sys, tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-sync2-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
A.synthesize = lambda uid, text, py, v, s, model=A.TTS_MODEL: (MP3, len(text) * 2)
A.init_db()
c = TestClient(A.app, raise_server_exceptions=False)
admin = {"Authorization": "Bearer " + c.post(
    "/api/setup", json={"username": "admin", "password": "adminpass"}).json()["token"]}
c.post("/api/admin/users", json={"username": "teacher", "password": "teacherpass"},
       headers=admin)
H = {"Authorization": "Bearer " + c.post(
    "/api/login", json={"username": "teacher", "password": "teacherpass"}).json()["token"]}
fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def nt(title="t"):
    return c.post("/api/tasks", json={"title": title}, headers=H).json()["id"]


def add(t, x, **kw):
    return c.post(f"/api/tasks/{t}/words", json={"text": x, **kw}, headers=H).json()["id"]


def get(t):
    return c.get(f"/api/tasks/{t}", headers=H).json()


def exported(t):
    assert c.post(f"/api/tasks/{t}/generate", json={}, headers=H).status_code == 200
    assert c.post(f"/api/tasks/{t}/export", headers=H).status_code == 200
    assert get(t)["status"] == "exported"


def state_of(resp):
    return resp.get("task_status"), resp.get("has_stale_export")


# --- 3. 单字重新生成响应带任务状态 ---
t = nt("单字重生成"); a = add(t, "苹果"); exported(t)
r = c.post(f"/api/words/{a}/regenerate", headers=H).json()
check("单字重生成响应回草稿+待重新拼接",
      state_of(r) == ("draft", True), r)
check("单字重生成后详情一致",
      get(t)["status"] == "draft" and get(t)["has_stale_export"] is True)
exported(t)
b = add(t, "香蕉", selected=0); exported(t)
r = c.post(f"/api/words/{b}/regenerate", headers=H).json()
check("重生成未勾选词不失效",
      state_of(r) == ("exported", False) and get(t)["status"] == "exported", r)

# --- 5. 短编辑（勾选/读音）响应带任务状态，不靠估算回填 ---
t = nt("勾选同步"); a = add(t, "苹果"); add(t, "香蕉"); exported(t)
r = c.patch(f"/api/words/{a}", json={"selected": 0}, headers=H).json()
check("取消勾选响应回草稿+待重新拼接", state_of(r) == ("draft", True), r)
c.patch(f"/api/words/{a}", json={"selected": 1}, headers=H)
exported(t)
w = [x for x in get(t)["words"] if x["id"] == a][0]
r = c.patch(f"/api/words/{a}", json={"pinyin": w["pinyin"]}, headers=H).json()
check("无变化读音响应仍已生成", state_of(r) == ("exported", False), r)
py = list(w["pinyin"]); py[0] = "píng" if py[0] != "píng" else "pìng"
r = c.patch(f"/api/words/{a}", json={"pinyin": py}, headers=H).json()
check("改读音响应回草稿+待重新拼接", state_of(r) == ("draft", True), r)
check("改读音后详情一致",
      get(t)["status"] == "draft" and get(t)["has_stale_export"] is True)

t = nt("未勾选编辑"); add(t, "苹果"); b = add(t, "香蕉", selected=0); exported(t)
r = c.patch(f"/api/words/{b}", json={"text": "橘子"}, headers=H).json()
check("改未勾选词响应仍已生成", state_of(r) == ("exported", False), r)

# --- 前端静态断言：状态同步接线 ---
vue = (pathlib.Path(__file__).resolve().parent.parent
       / "frontend" / "src" / "App.vue").read_text(encoding="utf-8")


def seg(start, end):
    i = vue.index(start)
    return vue[i:vue.index(end, i)]


check("前端单字重生成/试听同步任务状态",
      seg("regenWord(w) {", "snapshot()").count("applyWordResponse") == 1
      and "applyWordResponse(w, nw, tid)" in seg("async previewWord(w)", "generate()"))
check("前端短编辑先置stale且响应同步",
      "this.markLocalStale(tid)" in seg("patchWord(w, patch) {", "refreshEstimate() {")
      and "applyWordResponse(w, nw, tid)" in seg("patchWord(w, patch) {", "refreshEstimate() {"))
check("前端估算失败重试不静默",
      "_refreshEstimate(retry + 1)" in vue and "估算刷新失败不打扰" not in vue)
check("前端步进/完成/生成/拼接前等编辑落库",
      all("await this.settleEdits()" in seg(a, b) for a, b in [
          ("async prevStep()", "async nextStep()"),
          ("async nextStep()", "finishTask()"),
          ("async finishFromStep5()", "confirmStaleReexport()"),
          ("generate() {", "exportAudio() {"),
          ("exportAudio() {", "exportUrl(e)")]))
check("前端设置失败带最新值重试或回退提示",
      "failures < 3" in seg("saveSettings() {", "copyTask()")
      and "界面已退回服务器上的设置" in vue
      and "_settingsSavePromise" in vue)
check("前端patchTask以服务器为准不盖本地旧值",
      "fresh.visibility = local.visibility" not in vue
      and "fresh.shared_with = local.shared_with" not in vue
      and "fresh.settings = local.settings" not in vue)
check("前端待重新拼接只差拼接落第5步",
      "has_stale_export && allDone ? 5" in vue)
check("前端第5步按缺口引导回第4/3步",
      "notDoneWords" in vue and "回第 4 步生成" in vue
      and "回第 3 步勾选" in vue
      and "先回第 4 步生成还差的" in vue)

print("\n" + ("全部通过" if not fails else f"失败 {len(fails)} 项: {fails}"))
sys.exit(1 if fails else 0)
