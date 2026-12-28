#!/usr/bin/env python3
"""审查修复第5轮回归：手机体验收尾。

覆盖：导出文件损坏/截断不假装已生成（列表回待重新拼接、详情标
corrupt、下载 410 说清重新拼接、重新拼接恢复）、拼接成品
ffprobe+帧扫描校验、去重可撤销/全部保留记住/重新识别确认且不
清撤销栈/toast 避让吸顶/功能框微信引导/改读音停旧声/第5步不
叠加底部播放条（前端静态断言）。隔离数据目录 + stub MiniMax。
运行：python3 backend/test_experience_r5.py
"""
import os, pathlib, subprocess, sys, tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-test-r5-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
A.synthesize = lambda uid, text, py, voice, speed, model=A.TTS_MODEL: (
    MP3, len(text) * 2)
A.recognize_image = lambda uid, data, mime="image/jpeg": ["苹果", "苹果", "香蕉"]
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


r = c.post("/api/setup", json={"username": "admin", "password": "adminpass"})
admin = H(r.json()["token"])
c.post("/api/admin/users", json={"username": "teacher",
                                 "password": "teacherpass",
                                 "display_name": "王老师"}, headers=admin)
h = H(c.post("/api/login", json={"username": "teacher",
                                "password": "teacherpass"}).json()["token"])

# ---- 帧扫描单元：完整/截断/假头 ----
check("完整MP3帧扫描通过", A._mp3_frames_ok(MP3))
check("截断MP3帧扫描拒绝", not A._mp3_frames_ok(MP3[:len(MP3) // 2]))
check("假ID3头帧扫描拒绝",
      not A._mp3_frames_ok(b"ID3" + b"\x00" * 5000))
check("空/小文件帧扫描拒绝", not A._mp3_frames_ok(b"") and
      not A._mp3_frames_ok(MP3[:100]))

# ---- 建任务→加词→生成→拼接 ----
tid = c.post("/api/tasks", json={"title": "第五轮"}, headers=h).json()["id"]
for w in ("苹果", "苹果", "香蕉"):
    c.post(f"/api/tasks/{tid}/words", json={"text": w}, headers=h)
task = c.get(f"/api/tasks/{tid}", headers=h).json()
check("重复词提示存在", task["duplicates"]["items"]
      and task["duplicates"]["items"][0]["text"] == "苹果")
r = c.post(f"/api/tasks/{tid}/dedupe", headers=h)
check("去重取消勾选1个", r.json()["removed"] == 1, r.text)
# 模拟前端撤销：把被取消勾选的词重新勾上（撤销栈快照恢复口径）
task = c.get(f"/api/tasks/{tid}", headers=h).json()
off = [w for w in task["words"] if not w["selected"]]
check("去重后1词未勾选", len(off) == 1)
c.patch(f"/api/words/{off[0]['id']}", json={"selected": 1}, headers=h)
c.post(f"/api/tasks/{tid}/dedupe", headers=h)
c.post(f"/api/tasks/{tid}/generate", json={}, headers=h)
r = c.post(f"/api/tasks/{tid}/export", headers=h)
check("拼接成功", r.status_code == 200 and len(r.json()["exports"]) == 1,
      r.text)
exp = r.json()["exports"][0]
check("导出响应corrupt=False", exp.get("corrupt") is False, exp)
lst = c.get("/api/tasks", headers=h).json()
check("列表显示已生成", lst[0]["status"] == "exported"
      and not lst[0]["has_stale_export"], lst)
with A.db() as conn:
    fname = conn.execute("SELECT filename FROM exports WHERE id=?",
                         (exp["id"],)).fetchone()[0]
epath = A.EXPORT_DIR / fname
good = epath.read_bytes()
check("成品ffprobe校验通过", A._probe_export_ok(epath))

# ---- 截断导出：列表/详情/下载都不能假装已生成 ----
epath.write_bytes(good[:len(good) // 3])
check("截断成品校验拒绝", not A._export_file_ok(epath)
      and not A._probe_export_ok(epath))
lst = c.get("/api/tasks", headers=h).json()
check("截断后列表回待重新拼接", lst[0]["status"] != "exported"
      and lst[0]["has_stale_export"], lst)
task = c.get(f"/api/tasks/{tid}", headers=h).json()
check("详情标corrupt且不可用", task["exports"][0]["corrupt"] is True
      and task["exports"][0]["missing"] is True, task["exports"])
check("详情状态待重新拼接", task["status"] != "exported"
      and task["has_stale_export"])
r = c.get(f"/api/exports/{exp['id']}/file", headers=h)
check("损坏下载410说清重新拼接", r.status_code == 410
      and "损坏" in r.text and "重新拼接" in r.text, r.text)
est = c.get(f"/api/tasks/{tid}/estimate", headers=h).json()
check("估算接口同样标corrupt", est["exports"][0]["corrupt"] is True
      and est["status"] != "exported", est)

# ---- 垃圾内容（头对内容坏）同样判损坏 ----
epath.write_bytes(b"ID3" + b"\x00" * (len(good) - 3))
task = c.get(f"/api/tasks/{tid}", headers=h).json()
check("垃圾内容标corrupt", task["exports"][0]["corrupt"] is True)

# ---- 重新拼接恢复已生成 ----
r = c.post(f"/api/tasks/{tid}/export", headers=h)
check("重新拼接成功", r.status_code == 200, r.text)
lst = c.get("/api/tasks", headers=h).json()
check("重新拼接后列表恢复已生成", lst[0]["status"] == "exported", lst)
task = c.get(f"/api/tasks/{tid}", headers=h).json()
check("重新拼接后corrupt清除", task["exports"][0]["corrupt"] is False
      and task["exports"][0]["missing"] is False)

# ---- 前端静态断言（第5轮体验口径）----
vue = (ROOT / "frontend/src/App.vue").read_text(encoding="utf-8")
check("去重前快照进撤销栈", "去重接撤销栈" in vue
      and "点错了可点「撤销」恢复" in vue)
check("全部保留记住同组合", "keepDuplicates" in vue
      and "dupKeepSigs" in vue and "showDupAlert" in vue
      and "task.duplicates=null" not in vue)
check("下一步确认尊重全部保留", "this.step === 3 && this.showDupAlert" in vue)
check("重新识别先确认", "重新识别会覆盖这张照片" in vue
      and "已校对/修改过" in vue)
check("重新识别不清撤销栈", "this.undoStack = []  // 不清新任务" not in vue
      and "识别前快照进撤销栈" in vue)
check("toast避让吸顶", "toast-home" in vue and "toast-task" in vue
      and ".toast { pointer-events: none; }" in vue)
check("功能框微信下载引导", vue.count("在浏览器打开") >= 2
      and "长按「下载 MP3」转发" in vue)
check("改读音停旧试听", "改读音立即停旧试听" in vue)
check("第5步不叠加播放条", "this.view === 'task' && this.step === 5) return null"
      in vue and "进第 5 步只留播放卡" in vue)
check("损坏文案说人话", "音频文件已损坏" in vue and "重新拼接" in vue)
# 375px逐页静态审查（无真机浏览器，逐页核对CSS口径）
check("多音字触控≥44", ".char.poly" in vue and "min-width: 44px; min-height: 44px" in vue)
check("大按钮长文案可换行", "button.big" in vue and "white-space: normal" in vue)
check("顶栏小屏不撑宽", "overflow-x: auto" in vue)
check("管理输入框小屏不撑宽", "min-width:min(220px,100%)" in vue)
check("底部栏安全区", vue.count("env(safe-area-inset-bottom)") >= 6)
check("深浅色变量齐全", 'data-theme="dark"' in vue and "--material" in vue)
# 词语卡固定两行（方案A）：上行词语+右上状态，下行按钮等宽平分
check("词语卡固定两行结构", vue.count('class="word-main"') == 2
      and vue.count('class="word-actions"') == 2
      and ".word { display: flex; flex-direction: column" in vue)
check("词语卡按钮等宽44px", ".word-actions { display: flex" in vue
      and ".word-actions button { flex: 1 1 0" in vue
      and "height: 44px" in vue)
check("状态徽标固定右上", ".word-main .status { margin-left: auto" in vue
      and "align-self: flex-start" in vue)
check("更多展开两列等宽", ".word-more { display: grid" in vue
      and "grid-template-columns: 1fr 1fr" in vue)

print(f"\n{len(fails)} failures: {fails}" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
