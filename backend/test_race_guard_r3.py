#!/usr/bin/env python3
"""审查修复第3轮回归：并发与竞态。

前端静态断言（无浏览器环境）：异步回调守卫（refresh/复制/新建/
生成/拼接/短编辑不把老师拽回旧任务、长按删当前任务回首页）、
任务内临时状态跨任务清理与旧读音框失效、fetch 超时覆盖读响应
体全程且非幂等不自动重试、任务卡防连点+打开中反馈、功能框不
叠任务页且整段播放控件可达、音色/试听连点不重复计费。
运行：python3 backend/test_race_guard_r3.py
"""
import pathlib, re, sys

vue = (pathlib.Path(__file__).resolve().parent.parent
       / "frontend" / "src" / "App.vue").read_text(encoding="utf-8")
fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name
          + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def seg(start, end):
    i = vue.index(start)
    return vue[i:vue.index(end, i)]


# --- 7. 异步结果不把老师拽回任务 ---
check("refresh只刷新仍在看的任务",
      "async refresh(tid = this.task?.id)" in vue
      and "if (this.isCurrentTask(tid)) await this.openTask(tid, true)" in vue
      and "if (keepStep && !this.isCurrentTask(id)) return" in vue)
check("无无参refresh裸调用", "this.refresh()" not in vue)
check("短编辑响应只落回原任务",
      "if (this.task?.id === tid)" in seg("patchWord(w, patch) {", "refreshEstimate() {")
      and "applyWordResponse(w, nw, tid)" in vue
      and "markLocalStale(tid)" in vue)
check("复制/新建完成守卫当前视图",
      "if (this.isCurrentTask(srcId)) await this.openTask(t.id)" in seg("copyTask()", "delTask()")
      and "this.view === 'home' && !this.openingTaskId && !this.sheetTask"
      in seg("newTask()", "lpStart(")
      and "this.view === 'home' && !this.openingTaskId && !this.sheetTask"
      in seg("sheetCopy()", "sheetDelete()"))
check("生成/拼接完成守卫当前任务页",
      seg("generate() {", "exportAudio() {").count("isCurrentTask(tid)") >= 1
      and seg("exportAudio() {", "exportUrl(e)").count("isCurrentTask(tid)") >= 1
      and "await this.refresh(tid)" in seg("generate() {", "exportAudio() {")
      and "await this.refresh(tid)" in seg("exportAudio() {", "exportUrl(e)"))
check("长按删当前编辑任务回首页不留已删页",
      "this.task?.id === delId && this.view === 'task'" in seg("sheetDelete()", "sheetPatch(")
      and "this.task = null" in seg("sheetDelete()", "sheetPatch(")
      and "this.openingTaskId === delId" in seg("sheetDelete()", "sheetPatch("))
check("步进/完成等待期间离开不再步进弹窗",
      "if (!this.isCurrentTask(tid) || this.step !== fromStep) return"
      in seg("async prevStep()", "finishTask()")
      and "if (!this.isCurrentTask(tid)) return"
      in seg("async finishFromStep5()", "confirmStaleReexport()"))

# --- 8. 状态跨任务清理 ---
reset = seg("resetTaskUiState() {", "// ---- 状态同步")
check("统一清理读音框/筛选/加词/顺序/展开/弹窗",
      all(x in reset for x in ["readingPick = null", "filter = 'all'",
                                "newWord = ''", "orderView = 'orig'",
                                "expandedWord = null", "showWordlist = false",
                                "showStaleFinishConfirm = false"]))
check("打开新任务/回首页/导航/退出都清理",
      "this.resetTaskUiState()" in seg("openTask(id", "stepDone(n)")
      and "this.resetTaskUiState()" in seg("finishTask()", "async finishFromStep5()")
      and "this.resetTaskUiState()" in seg("goNav(view)", "onSearch()")
      and "this.resetTaskUiState()" in seg("_clearSession()", "logout()"))
check("旧读音框绑定任务且过期不改词",
      "readingPick = { taskId: this.task.id" in vue
      and "读音选择已过期" in seg("applyReading(c)", "editWord(w)")
      and "lock('applyReading'" in vue)

# --- 14. fetch 超时覆盖读体 / 非幂等不自动重试 ---
api = seg("    api(path, opts = {}) {", "    // 防连点锁")
check("api超时覆盖读响应体且abort不被吞",
      api.index("await r.json()") < api.index("finally { clearTimeout(timer) }")
      and "if (e?.name === 'AbortError') throw e" in api)
check("非幂等超时明确提示先确认不直接重试",
      "不要直接再点一次，以免重复添加、复制或扣费" in api
      and "非幂等请求不自动重试" in api)
upload = seg("uploadPhotos(ev)", "recognize(p, opts")
check("上传超时覆盖读响应体",
      upload.index("await r.json()") < upload.index("finally { clearTimeout(timer) }")
      and "if (e?.name === 'AbortError') throw e" in upload)
download = seg("downloadWordlist()", "openWordlist()")
check("清单下载有超时且覆盖读体",
      "AbortController" in download and "signal: ctrl.signal" in download
      and download.index("await r.text()") < download.index("finally { clearTimeout(timer) }"))

# --- 14. 任务卡防连点+加载态 / 功能框与播放控件 ---
check("任务卡连点不排队打开且有打开中反馈",
      "if (this.openingTaskId || this.sheetTask) return" in seg("lpClick(t)", "async openSheet")
      and "if (this.openingTaskId || this.sheetTask) return" in seg("lpStart(t, e)", "lpMove(e)")
      and "打开中…" in vue and "openingTaskId: null" in vue
      and "this.openingTaskId = id" in seg("openTask(id", "stepDone(n)"))
check("功能框只在首页且不叠已打开任务",
      "v-if=\"sheetTask && view==='home'\"" in vue
      and "if (this.view !== 'home' || this.openingTaskId) return"
      in seg("async openSheet(t)", "closeSheet()")
      and "this.closeSheet()" in seg("openTask(id", "stepDone(n)"))
# 口径已由 alex 定版（审查修复第5轮复查）：第5步只留播放卡，
# 底部条只在第5步外可达，进第5步停残留播放不断控件。
check("整段播放条第5步外可达、第5步不叠加",
      "if (this.view === 'task' && this.step === 5) return null" in vue
      and "if (this.nowPlaying) return" in seg("playBar() {", "shownWordbook()"))

# --- 防连点计费入口 ---
check("音色连点同音色不重复试听计费",
      "_pickingVoiceId === v.voice_id" in seg("async pickVoice(v)", "async previewWord")
      and "已换任务，不再发计费试听" in vue)
check("未生成词试听连点同词不重复生成计费",
      "_previewingId === w.id" in seg("async previewWord(w)", "generate() {"))
check("弹窗/新入口按钮有锁或禁用态",
      all(x in vue for x in ["pending.applyReading", "pending.addWord",
                              "pending.dedupe", "pending['delPhoto'+p.id]",
                              "pending.newTask || openingTaskId",
                              "lock('sheetCopy'", "lock('generate'",
                              "lock('export'", "lock('recognize' + p.id"]))

print("\n" + ("全部通过" if not fails else f"失败 {len(fails)} 项: {fails}"))
sys.exit(1 if fails else 0)
