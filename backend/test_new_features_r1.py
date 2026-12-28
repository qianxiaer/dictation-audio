#!/usr/bin/env python3
"""审查第1轮（新增功能正确性）回归：长按功能框操作矩阵（只读共享/
自己的/已导出/草稿）、改密码全路径、查看清单复制同序（带/不带拼音、
分段、打乱）、打乱分段第4步状态、主题/播放条前端静态守卫。

隔离数据目录，不耗额度。运行：python3 backend/test_new_features_r1.py
"""
import os, pathlib, sys, tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-r1-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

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


c.post("/api/setup", json={"username": "admin1", "password": "adminpass1"})
admin = c.post("/api/login", json={"username": "admin1",
                                   "password": "adminpass1"}).json()["token"]
for u in ("t1", "t2"):
    c.post("/api/admin/users", headers=H(admin), json={
        "username": u, "password": "teacherpass", "display_name": u})
t1 = c.post("/api/login", json={"username": "t1",
                                "password": "teacherpass"}).json()["token"]
t2 = c.post("/api/login", json={"username": "t2",
                                "password": "teacherpass"}).json()["token"]

# ---- 打乱+分段：段成员按原顺序切、段内打乱，清单与听写顺序同序 ----
tid = c.post("/api/tasks", headers=H(t1), json={"title": "第1课"}).json()["id"]
words = ["苹果", "香蕉", "葡萄", "西瓜", "桃子", "李子",
         "橙子", "梨子", "枣子", "柿子", "杏子", "梅子"]
for w in words:
    c.post(f"/api/tasks/{tid}/words", headers=H(t1), json={"text": w})
c.patch(f"/api/tasks/{tid}", headers=H(t1), json={"settings": {
    "shuffle": True, "segment_on": True, "segment_size": 5}})


def dict_words(token=t1):
    d = c.get(f"/api/tasks/{tid}", headers=H(token)).json()
    return d, sorted([w for w in d["words"] if w["selected"]],
                     key=lambda w: w["sort_dict"])


d, dw = dict_words()
check("分段号在听写顺序中连续 1/2/3",
      [w["segment_no"] for w in dw] == [1] * 5 + [2] * 5 + [3] * 2,
      str([(w["text"], w["segment_no"]) for w in dw]))
for _ in range(5):
    c.post(f"/api/tasks/{tid}/reshuffle", headers=H(t1))
    _, dw = dict_words()
    pairs = {}
    for w in dw:
        pairs.setdefault(w["segment_no"], set()).add(w["text"])
    check("重新打乱段成员不变",
          pairs[1] == set(words[:5]) and pairs[2] == set(words[5:10])
          and pairs[3] == set(words[10:]), str(pairs))
wl = c.get(f"/api/tasks/{tid}/wordlist.txt", headers=H(t1)).text
check("清单 txt 带 BOM", wl.startswith("\ufeff"))
check("清单带拼音且分段标题齐",
      "（" in wl and "—— 第1段 ——" in wl and "—— 第3段 ——" in wl)
wl_order = [ln.split(". ", 1)[1].split("（")[0]
            for ln in wl.splitlines() if ln[:2].rstrip(".").isdigit()
            or (ln.split(". ", 1)[0].isdigit() if ". " in ln else False)]
check("清单顺序=听写顺序", wl_order == [w["text"] for w in dw],
      f"{wl_order} vs {[w['text'] for w in dw]}")
wl2 = c.get(f"/api/tasks/{tid}/wordlist.txt?with_pinyin=0",
            headers=H(t1)).text
check("清单不带拼音无拼音括号", "（" not in wl2.splitlines()[3])
c.patch(f"/api/tasks/{tid}", headers=H(t1),
        json={"settings": {"shuffle": False}})
_, dw = dict_words()
check("关打乱回到原顺序", [w["text"] for w in dw] == words)

# ---- 长按功能框矩阵：只读共享只能看/复制/清单，改名/删除/分享被拒 ----
c.patch(f"/api/tasks/{tid}", headers=H(t1), json={"visibility": "all"})
check("共享只读可看", c.get(f"/api/tasks/{tid}", headers=H(t2)).status_code == 200)
check("共享只读改名被拒",
      c.patch(f"/api/tasks/{tid}", headers=H(t2),
              json={"title": "x"}).status_code == 403)
check("共享只读改分享被拒",
      c.patch(f"/api/tasks/{tid}", headers=H(t2),
              json={"visibility": "private"}).status_code == 403)
check("共享只读删除被拒",
      c.delete(f"/api/tasks/{tid}", headers=H(t2)).status_code == 403)
r = c.post(f"/api/tasks/{tid}/copy", headers=H(t2))
check("共享只读可复制", r.status_code == 200, r.text)
check("副本归复制者且为草稿",
      r.json()["mine"] is True and r.json()["status"] == "draft")
check("共享只读可导出清单",
      c.get(f"/api/tasks/{tid}/wordlist.txt", headers=H(t2)).status_code == 200)

# 草稿带旧导出：详情 status=draft 且 exports 仍在（前端须提示上次拼接）
A.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
# 旧导出须是真 MP3（审查修复第5轮起假头文件判损坏、标 missing）
(A.EXPORT_DIR / "fake1.mp3").write_bytes(A.silence_mp3(1).read_bytes())
with A.db() as conn:
    conn.execute("INSERT INTO exports(task_id,filename,segment_no,created_at,"
                 "word_count) VALUES(?,?,?,?,?)",
                 (tid, "fake1.mp3", 1, A.now(), 12))
d, _ = dict_words()
check("草稿+旧导出状态对账", d["status"] == "draft"
      and d["has_stale_export"] is True
      and len(d["exports"]) == 1 and not d["exports"][0]["missing"]
      and d["exports"][0]["corrupt"] is False)
lst = [x for x in c.get("/api/tasks", headers=H(t2)).json() if x["id"] == tid][0]
check("共享列表也标待重新拼接", lst["has_stale_export"] is True, lst)
# 自己的改名/删除
check("自己改名", c.patch(f"/api/tasks/{tid}", headers=H(t1),
      json={"title": "第2课"}).status_code == 200)
check("自己删除", c.delete(f"/api/tasks/{tid}", headers=H(t1)).status_code == 200)
check("删后详情 404", c.get(f"/api/tasks/{tid}", headers=H(t1)).status_code == 404)

# ---- 改密码全路径补漏 ----
check("新密码超长被拒", c.post("/api/me/password", headers=H(t1), json={
    "old_password": "teacherpass", "new_password": "x" * 129}).status_code == 400)
check("新密码为空被拒", c.post("/api/me/password", headers=H(t1), json={
    "old_password": "teacherpass", "new_password": ""}).status_code == 400)
check("原密码为空被拒", c.post("/api/me/password", headers=H(t1), json={
    "old_password": "", "new_password": "newpass1"}).status_code == 400)
A._login_fails.clear()
check("带空格新密码可改", c.post("/api/me/password", headers=H(t1), json={
    "old_password": "teacherpass", "new_password": " new pass "}).status_code == 200)
check("带空格密码精确登录", c.post("/api/login", json={
    "username": "t1", "password": " new pass "}).status_code == 200)
check("去空格密码登录失败", c.post("/api/login", json={
    "username": "t1", "password": "new pass"}).status_code == 401)

# ---- 前端静态守卫（审查第1轮修复点）----
vue = (ROOT / "frontend/src/App.vue").read_text(encoding="utf-8")
check("深色 sheet 规则选择器全部作用域（浅色清单/取消按钮不串深底）",
      ':root[data-theme="dark"] .sheet-btn, .sheet-cancel' not in vue
      and ':root[data-theme="dark"] .wl-list' in vue)
check("功能框保存串行排队+身份守卫",
      "lockQueue('sheetPatch'" in vue and "sheetTask?.id === id" in vue)
check("会话失效清功能框", "this.sheetTask = null; this.sheetDetail = null"
      in vue and "this.resetTaskUiState()" in vue)  # 读音框等统一清理（修复第3轮）
check("切页清播放兜底", "this.playFallback = null" in vue
      and "this._nextVoice = null; this._nextPreview = null" in vue)  # 第3轮连排队试听一并清
check("长按抑制标记会过期+右键不触发",
      "_lpSuppressToken" in vue and "e.button !== 0" in vue)
check("清单复制前刷新顺序", "await this._refreshEstimate()" in vue
      and "openWordlist" in vue)
check("功能框旧拼接/过期提示", "上次拼接的音频" in vue
      and "音频文件已过期清理" in vue)
check("主题跨标签同步+老Safari监听",
      "addEventListener('storage'" in vue and "addListener" in vue)
check("导出清单按钮标注拼音版本", "导出清单 txt（' + (wlPinyin" in vue)
check("首页/功能框待重新拼接徽标与文案同步",
      "taskBadgeClass(t)" in vue and "taskStatusText(sheetDetail || sheetTask)" in vue
      and "return '待重新拼接'" in vue and ".badge.warn" in vue)
step5 = vue[vue.index("<h3>第 5 步 · 拼接完成</h3>"):]
check("第5步顶部待重新拼接醒目提示",
      "待重新拼接：" in step5
      and step5.index("待重新拼接：") < step5.index('<div class="card summary">')
      and "读音已升级或内容已变更" in step5
      and "重新拼接后才会恢复「已生成」" in step5)
check("第5步完成时待重新拼接先确认",
      '@click="finishFromStep5"' in vue and "showStaleFinishConfirm" in vue
      and "现在重新拼接" in vue and "先回首页" in vue
      and "confirmStaleReexport" in vue and "confirmStaleFinishHome" in vue)

print(f"\n{len(fails)} failures" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
