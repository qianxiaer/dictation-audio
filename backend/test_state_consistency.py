#!/usr/bin/env python3
"""审查第1轮回归：数据一致性与状态机。隔离数据目录 + stub MiniMax，不耗额度。

运行：python3 backend/test_state_consistency.py（需 fastapi/httpx/Pillow/ffmpeg）
"""
import io, json, os, pathlib, random, subprocess, sys, tempfile, threading

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-test-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
synth_calls, synth_hook = [], [None]


def fake_synth(user_id, text, py_list, voice_id, speed, model=A.TTS_MODEL):
    synth_calls.append(text)
    if synth_hook[0]:
        synth_hook[0](text)
    if text == "额度词":
        raise A.QuotaError("quota")
    return MP3, len(text) * 2


A.synthesize = fake_synth
recog = []
A.recognize_image = lambda uid, data, mime="image/jpeg": recog.pop(0)
A.init_db()
c = TestClient(A.app, raise_server_exceptions=False)
admin = {"Authorization": "Bearer " + c.post(
    "/api/setup", json={"username": "admin", "password": "adminpass"}).json()["token"]}
for u in ("teacher", "teacher2"):
    c.post("/api/admin/users", json={"username": u, "password": "teacherpass"}, headers=admin)
H = {"Authorization": "Bearer " + c.post(
    "/api/login", json={"username": "teacher", "password": "teacherpass"}).json()["token"]}
H2 = {"Authorization": "Bearer " + c.post(
    "/api/login", json={"username": "teacher2", "password": "teacherpass"}).json()["token"]}
with A.db() as conn:
    uid = conn.execute("SELECT id FROM users WHERE username='teacher'").fetchone()["id"]
buf = io.BytesIO()
Image.new("RGB", (10, 10), "white").save(buf, "JPEG")
JPG = buf.getvalue()

fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def nt(title="t", h=H):
    return c.post("/api/tasks", json={"title": title}, headers=h).json()["id"]


def add(t, x, after=None, h=H):
    body = {"text": x}
    if after:
        body["after_id"] = after
    r = c.post(f"/api/tasks/{t}/words", json=body, headers=h)
    return r.json().get("id"), r.status_code


def get(t, h=H):
    return c.get(f"/api/tasks/{t}", headers=h).json()


def words(t):
    return get(t)["words"]


def upload_recog(t, ws):
    recog.append(ws)
    pid = c.post(f"/api/tasks/{t}/photos",
                 files=[("files", ("p.jpg", JPG, "image/jpeg"))], headers=H).json()["photo_ids"][0]
    assert c.post(f"/api/photos/{pid}/recognize", headers=H).status_code == 200
    return pid


# --- 词语库：优先级 / 链 / 手动读音 / 撤销标记 / seed ---
t = nt(); upload_recog(t, ["单薄"])
w = words(t)[0]
check("seed读音生效", w["pinyin"] == ["dān", "báo"], w["pinyin"])
c.patch(f"/api/words/{w['id']}", json={"pinyin": ["dān", "bó"]}, headers=H)
t = nt(); upload_recog(t, ["单薄"])
check("个人读音优先于共享seed", words(t)[0]["pinyin"] == ["dān", "bó"], words(t)[0]["pinyin"])
with A.db() as conn:
    conn.execute("INSERT INTO wordbook(scope,owner_id,kind,wrong,correct,created_at,updated_at)"
                 " VALUES('shared',NULL,'word','错词','共享正',?,?)", (A.now(), A.now()))
    conn.execute("INSERT INTO wordbook(scope,owner_id,kind,wrong,correct,created_by,created_at,updated_at)"
                 " VALUES('personal',?,'word','错词','个人正',?,?,?)", (uid, uid, A.now(), A.now()))
    for a, b in [("甲甲", "乙乙"), ("乙乙", "丙丙")]:
        conn.execute("INSERT INTO wordbook(scope,owner_id,kind,wrong,correct,created_by,created_at,updated_at)"
                     " VALUES('personal',?,'word',?,?,?,?,?)", (uid, a, b, uid, A.now(), A.now()))
check("个人改词优先于共享", A.wordbook_lookup(uid, "错词")[0] == "个人正")
check("纠正链甲->乙->丙", A.wordbook_lookup(uid, "甲甲")[0] == "丙丙")
t = nt(); add(t, "蒙古")
check("手动加词应用读音库", words(t)[0]["pinyin"] == ["měng", "gǔ"], words(t)[0]["pinyin"])
t = nt(); pid = upload_recog(t, ["蒙古"])
w = words(t)[0]
c.patch(f"/api/words/{w['id']}", json={"undo_auto_correct": True}, headers=H)
recog.append(["蒙古"]); c.post(f"/api/photos/{pid}/recognize", headers=H)
check("撤销自动纠正后重识别不重犯", words(t)[0]["pinyin"] == ["méng", "gǔ"], words(t)[0]["pinyin"])
# 手动改读音后（标记之后）新读音生效
w = words(t)[0]
c.patch(f"/api/words/{w['id']}", json={"pinyin": ["měng", "gǔ"]}, headers=H)
recog.append(["蒙古"]); c.post(f"/api/photos/{pid}/recognize", headers=H)
check("撤销后手动改读音重新生效", words(t)[0]["pinyin"] == ["měng", "gǔ"], words(t)[0]["pinyin"])
with A.db() as conn:
    seed_id = conn.execute(
        "SELECT id FROM wordbook WHERE scope='shared' AND wrong='蒙骗'").fetchone()["id"]
c.delete(f"/api/wordbook/{seed_id}", headers=admin); A.init_db()
with A.db() as conn:
    n = conn.execute("SELECT COUNT(*) n FROM wordbook WHERE scope='shared' AND wrong='蒙骗'").fetchone()["n"]
check("删seed后重启不复活", n == 0)
with A.db() as conn:
    conn.execute("INSERT INTO wordbook(scope,owner_id,kind,wrong,correct,reading,created_by,created_at,updated_at)"
                 " VALUES('personal',?,'reading','长词组','长词组',?,?,?,?)",
                 (uid, json.dumps(["cháng"]), uid, A.now(), A.now()))
check("读音长度不符不标auto", A.wordbook_lookup(uid, "长词组")[2] is False)

# --- 拆分/合并勾选与读音、标记清理 ---
t = nt(); wid, _ = add(t, "四字成语")
c.patch(f"/api/words/{wid}", json={"selected": 0}, headers=H)
c.post(f"/api/words/{wid}/split", json={"at": 2}, headers=H)
check("拆分未勾选词第二半不勾选", all(not x["selected"] for x in words(t)), words(t))
t = nt(); a, _ = add(t, "蒙"); b, _ = add(t, "古")
c.patch(f"/api/words/{b}", json={"selected": 0}, headers=H)
c.post(f"/api/words/{a}/merge-next", headers=H)
mw = words(t)[0]
check("合并含未勾选词不勾选+读音库", mw["selected"] == 0 and mw["pinyin"] == ["měng", "gǔ"], mw)
t = nt(); upload_recog(t, ["单薄"]); w = words(t)[0]
c.post(f"/api/words/{w['id']}/split", json={"at": 1}, headers=H)
first = words(t)[0]
c.patch(f"/api/words/{first['id']}", json={"undo_auto_correct": True}, headers=H)
check("拆分后撤销不塞回整词", [x["text"] for x in words(t)] == ["单", "薄"], words(t))

# --- 顺序/分段 ---
t = nt()
for i in range(10):
    add(t, "词语" + chr(0x4E00 + i))
c.patch(f"/api/tasks/{t}", json={"settings": {"segment_on": True, "segment_size": 5}}, headers=H)
check("部分设置改分段segment_no更新",
      [x["segment_no"] for x in words(t)] == [1] * 5 + [2] * 5, words(t))
t = nt(); ids = [add(t, x)[0] for x in ("一词", "二词", "三词")]
r = c.post(f"/api/tasks/{t}/words/order", json={"word_ids": [ids[2]]}, headers=H)
check("部分word_order被拒", r.status_code == 400, r.status_code)
check("sort_orig无重复", sorted(x["sort_orig"] for x in words(t)) == [0, 1, 2])
t = nt(); add(t, "原词一"); add(t, "原词二")
other = nt(); foreign, _ = add(other, "外词")
_, code = add(t, "新词", after=foreign)
check("after_id跨任务被拒", code == 400, code)
# 照片重排/识别保手动词位置
t = nt(); p1 = upload_recog(t, ["甲词", "乙词"])
add(t, "手动词", after=words(t)[0]["id"])
p2 = upload_recog(t, ["丙词"])
check("首次识别不挤手动词", [x["text"] for x in words(t)] == ["甲词", "手动词", "乙词", "丙词"],
      [x["text"] for x in words(t)])
c.post(f"/api/tasks/{t}/photos/order", json={"photo_ids": [p2, p1]}, headers=H)
check("照片重排手动词留原槽位", [x["text"] for x in words(t)] == ["丙词", "手动词", "甲词", "乙词"],
      [x["text"] for x in words(t)])
# 随机操作不变量
random.seed(7); t = nt()
for i in range(12):
    add(t, "词语" + chr(0x4E00 + i))
c.patch(f"/api/tasks/{t}", json={"settings": {**A.DEFAULT_SETTINGS, "shuffle": True,
                                              "segment_on": True, "segment_size": 5}}, headers=H)
bad = []
for step in range(60):
    d = get(t); ws = d["words"]
    op = random.choice(["toggle", "add", "del", "move", "dedupe", "selectall", "reshuffle", "seg"])
    if op == "toggle" and ws:
        w = random.choice(ws)
        c.patch(f"/api/words/{w['id']}", json={"selected": 0 if w["selected"] else 1}, headers=H)
    elif op == "add":
        add(t, "新词" + chr(0x5000 + step))
    elif op == "del" and len(ws) > 3:
        c.delete(f"/api/words/{random.choice(ws)['id']}", headers=H)
    elif op == "move" and ws:
        order = [x["id"] for x in sorted(ws, key=lambda x: x["sort_orig"])]
        random.shuffle(order)
        c.post(f"/api/tasks/{t}/words/order", json={"word_ids": order}, headers=H)
    elif op == "dedupe":
        c.post(f"/api/tasks/{t}/dedupe", headers=H)
    elif op == "selectall":
        c.post(f"/api/tasks/{t}/select-all", json={"selected": random.random() < 0.7}, headers=H)
    elif op == "reshuffle":
        c.post(f"/api/tasks/{t}/reshuffle", headers=H)
    elif op == "seg":
        s = {**get(t)["settings"], "segment_size": random.choice([5, 6, 40]),
             "segment_on": random.random() < 0.8}
        c.patch(f"/api/tasks/{t}", json={"settings": s}, headers=H)
    d = get(t); ws = d["words"]; sel = [x for x in ws if x["selected"]]
    so = sorted(x["sort_orig"] for x in ws)
    sd = sorted(x["sort_dict"] for x in sel)
    s = d["settings"]; exp = {}
    for i, x in enumerate(sorted(sel, key=lambda y: y["sort_orig"])):
        exp[x["id"]] = (i // s["segment_size"] + 1) if s["segment_on"] else 1
    wl = c.get(f"/api/tasks/{t}/wordlist.txt", headers=H).text
    dict_order = [x["text"] for x in sorted(sel, key=lambda y: y["sort_dict"])]
    wl_order = [ln.split(". ", 1)[1].split("（")[0] for ln in wl.splitlines()
                if ln[:1].isdigit() and ". " in ln]
    if so != list(range(len(ws))) or sd != list(range(len(sel))) \
            or any(x["segment_no"] != exp[x["id"]] for x in sel) or dict_order != wl_order:
        bad.append((step, op))
check("随机60步顺序/分段/清单不变量", not bad, bad)

# --- 状态与文件一致性 ---
t = nt(); add(t, "苹果"); add(t, "香蕉")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
assert c.post(f"/api/tasks/{t}/export", headers=H).status_code == 200
c.delete(f"/api/words/{words(t)[0]['id']}", headers=H)
d = get(t)
check("导出word_count快照+删词回draft",
      d["exports"][0]["word_count"] == 2 and d["status"] == "draft", d["exports"])
with A.db() as conn:
    conn.execute("UPDATE tasks SET status='exported',files_expire_at='2000-01-01' WHERE id=?", (t,))
A.cleanup_expired()
check("过期清理后回draft", get(t)["status"] == "draft" and not get(t)["exports"])
t = nt(); add(t, "桃子")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
w = words(t)[0]
(A.CLIP_DIR / f"{w['clip_key']}.mp3").unlink()
d = get(t)
check("片段丢失词回待生成+估算字符>0",
      d["words"][0]["status"] == "pending" and d["estimate"]["est_chars"] > 0, d["estimate"])
t = nt(); add(t, "李子")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
old_model = A.TTS_MODEL; A.TTS_MODEL = "other-model"
check("TTS模型变更已生成失效", words(t)[0]["status"] == "pending", words(t)[0]["status"])
A.TTS_MODEL = old_model
t = nt(); add(t, "葡萄")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
c.post(f"/api/tasks/{t}/export", headers=H)
e = get(t)["exports"][0]
(A.EXPORT_DIR / e["filename"]).unlink()
d = get(t)
check("导出文件丢失status回draft+missing标注",
      d["status"] == "draft" and d["exports"][0]["missing"], d["exports"])
t = nt(); wid, _ = add(t, "西瓜")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
c.post(f"/api/tasks/{t}/export", headers=H)
c.patch(f"/api/words/{wid}", json={"selected": 1}, headers=H)
check("无变化勾选不回draft", get(t)["status"] == "exported")
c.post(f"/api/words/{wid}/regenerate", headers=H)
check("导出后重新生成回draft", get(t)["status"] == "draft")
t = nt(); upload_recog(t, ["苹果", "香蕉"])
c.delete(f"/api/words/{words(t)[0]['id']}", headers=H)
check("照片word_count随现存词", get(t)["photos"][0]["word_count"] == 1)
# 副本保留标记与片段状态
t = nt(); upload_recog(t, ["单薄"])
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
nt_id = c.post(f"/api/tasks/{t}/copy", headers=H).json()["id"]
cw = words(nt_id)[0]
check("副本保留auto/original/done",
      cw["auto_corrected"] == 1 and cw["original_text"] == "单薄" and cw["status"] == "done", cw)

# --- 额度熔断不降级缓存 ---
t = nt(); add(t, "橙子")
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
w = words(t)[0]
ev = threading.Event(); ev.set()
res = A.synth_one(uid, {**w}, A.DEFAULT_SETTINGS, quota_event=ev)
check("额度熔断不降级已缓存done", res["status"] == "done", res)

# --- 设置沿用/并发 ---
t1 = nt(); c.patch(f"/api/tasks/{t1}", json={"settings": {"repeat": 5}}, headers=H)
t2 = nt()
check("新任务沿用设置", get(t2)["settings"]["repeat"] == 5)
c.patch(f"/api/tasks/{t2}", json={"settings": {"repeat": 2}}, headers=H)
check("旧任务不被新设置污染", get(t1)["settings"]["repeat"] == 5)
c.patch(f"/api/tasks/{t1}", json={"settings": {"gap_after": 7}}, headers=H)
s = get(nt())["settings"]
check("改旧任务只沿用改动字段", s["repeat"] == 2 and s["gap_after"] == 7, s)
t = nt(); c.patch(f"/api/tasks/{t}", json={"settings": {"voice_id": "presenter_male"}}, headers=H)
check("只改voice_id名称跟上", "男" in get(t)["settings"]["voice_name"], get(t)["settings"])
lost = 0
for i in range(20):
    t = nt(f"conc{i}"); tok = H["Authorization"]
    ths = [threading.Thread(target=lambda: A.patch_task(t, A.TaskPatch(settings={"repeat": 5}), tok)),
           threading.Thread(target=lambda: A.patch_task(t, A.TaskPatch(settings={"gap_after": 9}), tok))]
    [x.start() for x in ths]; [x.join() for x in ths]
    s = get(t)["settings"]
    if not (s["repeat"] == 5 and s["gap_after"] == 9):
        lost += 1
check("并发部分改设置不丢更新", lost == 0, f"lost={lost}/20")

# --- 生成途中编辑被拒，旧结果不覆盖 ---
t = nt(); wid, _ = add(t, "竞态词")
started, release = threading.Event(), threading.Event()
synth_hook[0] = lambda text: (started.set(), release.wait(5)) if text == "竞态词" else None
th = threading.Thread(target=lambda: c.post(f"/api/tasks/{t}/generate", json={}, headers=H))
th.start(); started.wait(5)
r = c.patch(f"/api/words/{wid}", json={"text": "改后词"}, headers=H)
release.set(); th.join(10); synth_hook[0] = None
check("生成途中改词被409且不被旧结果覆盖",
      r.status_code == 409 and words(t)[0]["text"] == "竞态词" and words(t)[0]["status"] == "done",
      (r.status_code, words(t)[0]))

# --- 估算分段片头片尾 / 空片头不合成段号 ---
t = nt()
for i in range(10):
    add(t, "词语" + chr(0x4E00 + i))
c.patch(f"/api/tasks/{t}", json={"settings": {**A.DEFAULT_SETTINGS, "segment_on": True,
                                              "segment_size": 5}}, headers=H)
seg_est = get(t)["estimate"]["seconds"]
t1 = nt()
for i in range(10):
    add(t1, "词语" + chr(0x4E00 + i))
c.patch(f"/api/tasks/{t1}", json={"settings": {"segment_on": False}}, headers=H)
check("分段估算含每段片头片尾", seg_est > get(t1)["estimate"]["seconds"],
      (seg_est, get(t1)["estimate"]["seconds"]))
t = nt()
for i in range(6):
    add(t, "词语" + chr(0x4E00 + i))
c.patch(f"/api/tasks/{t}", json={"settings": {**A.DEFAULT_SETTINGS, "segment_on": True,
                                              "segment_size": 5, "intro_text": "",
                                              "outro_text": ""}}, headers=H)
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
synth_calls.clear(); c.post(f"/api/tasks/{t}/export", headers=H)
check("片头为空不合成段号", not any("段" in x for x in synth_calls), synth_calls)

# --- 只读清单不写库 ---
t = nt()
for i in range(10):
    add(t, "词语" + chr(0x4E00 + i))
c.patch(f"/api/tasks/{t}", json={"visibility": "all"}, headers=H)
with A.db() as conn:
    before = [r["segment_no"] for r in conn.execute(
        "SELECT segment_no FROM words WHERE task_id=? ORDER BY sort_orig", (t,))]
c.get(f"/api/tasks/{t}/wordlist.txt", headers=H2)
with A.db() as conn:
    after = [r["segment_no"] for r in conn.execute(
        "SELECT segment_no FROM words WHERE task_id=? ORDER BY sort_orig", (t,))]
check("只读导出清单不改库", before == after, (before, after))

print("\n" + ("全部通过" if not fails else f"失败 {len(fails)} 项: {fails}"))
sys.exit(1 if fails else 0)
