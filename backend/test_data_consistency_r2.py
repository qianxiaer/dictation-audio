#!/usr/bin/env python3
"""审查第2轮回归：数据一致性与失效传播。隔离数据目录 + stub MiniMax，不耗额度。

运行：python3 backend/test_data_consistency_r2.py
覆盖：读音缓存换代后旧任务状态、改词/读音/设置/顺序/分段/勾选/加删词
失效链完整且不过度、清单与音频同序、设置沿用隔离与并发、词语库纠正链
（撤销不反向污染）、复制完整性、删除级联、过期清理与状态对账。
"""
import hashlib, io, json, os, pathlib, subprocess, sys, tempfile, threading

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-r2-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

MP3 = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
     "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
    capture_output=True, check=True).stdout
synth_calls = []
A.synthesize = lambda uid, text, py, v, s, model=A.TTS_MODEL: (
    synth_calls.append(text), (MP3, len(text) * 2))[1]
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


def add(t, x, h=H, **kw):
    return c.post(f"/api/tasks/{t}/words", json={"text": x, **kw}, headers=h).json()["id"]


def get(t, h=H):
    return c.get(f"/api/tasks/{t}", headers=h).json()


def exported(t, h=H):
    assert c.post(f"/api/tasks/{t}/generate", json={}, headers=h).status_code == 200
    assert c.post(f"/api/tasks/{t}/export", headers=h).status_code == 200
    assert get(t, h)["status"] == "exported"


def upload(t, ws=None):
    pid = c.post(f"/api/tasks/{t}/photos",
                 files=[("files", ("p.jpg", JPG, "image/jpeg"))],
                 headers=H).json()["photo_ids"][0]
    if ws is not None:
        recog.append(ws)
        assert c.post(f"/api/photos/{pid}/recognize", headers=H).status_code == 200
    return pid


# --- 读音缓存换代：旧任务状态/导出拦截/片头片尾 ---
t = nt("fmt旧任务"); wid = add(t, "参差"); exported(t)
w = get(t)["words"][0]; st = get(t)["settings"]
old_key = hashlib.sha256(json.dumps(
    [w["text"], w["pinyin"], st["voice_id"], st["speed"]],
    ensure_ascii=False).encode()).hexdigest()[:32]  # fmt1 公式（无格式版本）
(A.CLIP_DIR / f"{old_key}.mp3").write_bytes(MP3)
with A.db() as conn:
    conn.execute("INSERT OR REPLACE INTO clip_cache VALUES(?,?,?,?,?)",
                 (old_key, old_key + ".mp3", 4, A.now(), A.TTS_MODEL))
    conn.execute("UPDATE words SET status='done',clip_key=? WHERE id=?", (old_key, wid))
    # 模拟换代前存量库：无 pron_fmt 标记，重启迁移一次性失效
    conn.execute("DELETE FROM settings WHERE key='pron_fmt'")
    # 片头也删掉 fmt2 缓存，验证重新拼接时片头重新合成
    intro_key = A.clip_key(st["intro_text"], None, st["voice_id"], st["speed"])
    conn.execute("DELETE FROM clip_cache WHERE cache_key=?", (intro_key,))
    # 本词 fmt2 缓存也删掉（模拟换代前从未合成过 fmt2），验证重新合成
    conn.execute("DELETE FROM clip_cache WHERE cache_key=?", (w["clip_key"],))
(A.CLIP_DIR / f"{intro_key}.mp3").unlink(missing_ok=True)
(A.CLIP_DIR / f"{w['clip_key']}.mp3").unlink(missing_ok=True)
A.init_db()
d = get(t)
check("换代后已生成词回待生成", d["words"][0]["status"] == "pending", d["words"][0])
check("换代后任务回草稿但旧导出保留",
      d["status"] == "draft" and len(d["exports"]) == 1 and not d["exports"][0]["missing"], d)
check("换代后导出被拦截", c.post(f"/api/tasks/{t}/export", headers=H).status_code == 400)
r = c.patch(f"/api/words/{wid}", json={"selected": 1}, headers=H).json()
check("改词响应不回旧done状态", r["status"] == "pending", r)
synth_calls.clear()
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
check("换代后重新生成合成新片段", "参差" in synth_calls, synth_calls)
check("只重新生成未重新拼接仍草稿", get(t)["status"] == "draft", get(t)["status"])
synth_calls.clear()
assert c.post(f"/api/tasks/{t}/export", headers=H).status_code == 200
check("重新拼接恢复已生成且片头重新合成",
      get(t)["status"] == "exported" and st["intro_text"] in synth_calls, synth_calls)
A.init_db()  # 标记已落，重复启动不再次失效
check("重复启动不重复失效", get(t)["status"] == "exported")

# 片段丢失：任务状态对账降级（列表+详情）
t = nt("片段丢失"); add(t, "苹果"); exported(t)
w = get(t)["words"][0]
(A.CLIP_DIR / f"{w['clip_key']}.mp3").unlink()
lst = [x for x in c.get("/api/tasks", headers=H).json() if x["id"] == t][0]
check("片段丢失详情+列表回草稿",
      get(t)["status"] == "draft" and lst["status"] == "draft", (get(t)["status"], lst))

# --- 失效链不过度：无变化/未勾选/关着的设置 ---
t = nt("无变化拼音"); wid = add(t, "苹果"); exported(t)
w = get(t)["words"][0]
r = c.patch(f"/api/words/{wid}", json={"pinyin": w["pinyin"]}, headers=H).json()
check("无变化拼音不打回待生成不回草稿",
      r["status"] == "done" and get(t)["status"] == "exported", (r, get(t)["status"]))

t = nt("未勾选编辑"); add(t, "苹果"); b = add(t, "香蕉")
c.patch(f"/api/words/{b}", json={"selected": 0}, headers=H); exported(t)
c.patch(f"/api/words/{b}", json={"text": "橘子"}, headers=H)
check("改未勾选词不回草稿", get(t)["status"] == "exported")
add(t, "葡萄", selected=0)
check("加未勾选词不回草稿", get(t)["status"] == "exported")
c.delete(f"/api/words/{b}", headers=H)
check("删未勾选词不回草稿", get(t)["status"] == "exported")
a = get(t)["words"][0]["id"]
c.patch(f"/api/words/{a}", json={"text": "香蕉"}, headers=H)
check("改选中词回草稿", get(t)["status"] == "draft")

t = nt("未勾选合并拆分"); add(t, "苹果"); b = add(t, "香"); d2 = add(t, "蕉")
for x in (b, d2):
    c.patch(f"/api/words/{x}", json={"selected": 0}, headers=H)
exported(t)
c.post(f"/api/words/{b}/merge-next", headers=H)
check("合并未勾选词不回草稿", get(t)["status"] == "exported")
c.post(f"/api/words/{b}/split", json={"at": 1}, headers=H)
check("拆分未勾选词不回草稿", get(t)["status"] == "exported")

with A.db() as conn:  # 前面改词记的纠正链会把识别词改掉，清掉个人库隔离
    conn.execute("DELETE FROM wordbook WHERE scope='personal'")
t = nt("照片过度失效"); add(t, "苹果"); pid = upload(t, ["香蕉"])
w = [x for x in get(t)["words"] if x["text"] == "香蕉"][0]
c.patch(f"/api/words/{w['id']}", json={"selected": 0}, headers=H); exported(t)
upload(t)  # 仅上传未识别
check("仅上传照片不回草稿", get(t)["status"] == "exported")
c.delete(f"/api/photos/{pid}", headers=H)
check("删照片(词未勾选)不回草稿", get(t)["status"] == "exported")

t = nt("关着的设置"); add(t, "苹果"); add(t, "香蕉"); exported(t)
c.patch(f"/api/tasks/{t}", json={"settings": {"segment_size": 99}}, headers=H)
check("分段关时改每段词数不回草稿", get(t)["status"] == "exported")
c.patch(f"/api/tasks/{t}", json={"settings": {"intro_on": False}}, headers=H)
check("关片头回草稿", get(t)["status"] == "draft")
exported(t)
c.patch(f"/api/tasks/{t}", json={"settings": {"intro_text": "新片头"}}, headers=H)
check("片头关时改片头文字不回草稿", get(t)["status"] == "exported")
c.patch(f"/api/tasks/{t}", json={"settings": {"segment_on": True, "segment_size": 40}},
        headers=H)
exported(t)
c.patch(f"/api/tasks/{t}", json={"settings": {"segment_size": 41}}, headers=H)
check("分段大小改但段界不变不回草稿", get(t)["status"] == "exported")
c.patch(f"/api/tasks/{t}", json={"settings": {"segment_size": 5}}, headers=H)
check("分段大小5但2词仍1段不回草稿", get(t)["status"] == "exported")
for i in range(5):
    add(t, "词语" + chr(0x4E00 + i))
exported(t)
c.patch(f"/api/tasks/{t}", json={"settings": {"segment_size": 6}}, headers=H)
check("分段段界真变回草稿", get(t)["status"] == "draft")

# 只挪未勾选词顺序不回草稿；挪选中词回
t = nt("挪词"); a = add(t, "苹果"); b = add(t, "香蕉"); d2 = add(t, "葡萄")
c.patch(f"/api/words/{b}", json={"selected": 0}, headers=H); exported(t)
c.post(f"/api/tasks/{t}/words/order", json={"word_ids": [b, a, d2]}, headers=H)
check("只挪未勾选词不回草稿", get(t)["status"] == "exported")
c.post(f"/api/tasks/{t}/words/order", json={"word_ids": [b, d2, a]}, headers=H)
check("挪选中词相对顺序回草稿", get(t)["status"] == "draft")

# --- 清单与音频同序：打乱+分段+勾选变化+重新打乱 ---
t = nt("同序")
for i in range(12):
    add(t, "词语" + chr(0x4E00 + i))
c.patch(f"/api/tasks/{t}", json={"settings": {"shuffle": True, "segment_on": True,
                                              "segment_size": 5}}, headers=H)
for op in range(3):
    if op == 1:
        w = get(t)["words"][0]
        c.patch(f"/api/words/{w['id']}", json={"selected": 0}, headers=H)
    if op == 2:
        c.post(f"/api/tasks/{t}/reshuffle", headers=H)
    d = get(t)
    sel = [x for x in d["words"] if x["selected"]]
    dict_order = [x["text"] for x in sorted(sel, key=lambda y: y["sort_dict"])]
    wl = c.get(f"/api/tasks/{t}/wordlist.txt", headers=H).text
    wl_order = [ln.split(". ", 1)[1].split("（")[0] for ln in wl.splitlines()
                if ln[:1].isdigit() and ". " in ln]
    segs = [x["segment_no"] for x in sorted(sel, key=lambda y: y["sort_dict"])]
    check(f"清单同序+段号单调 op{op}",
          dict_order == wl_order and segs == sorted(segs), (dict_order, wl_order, segs))
exported(t)
d = get(t)
check("导出分段词数与清单分段一致",
      [e["word_count"] for e in d["exports"]] == [5, 5, 1], d["exports"])

# --- 设置沿用：老师隔离 + 并发保存 ---
t1 = nt("沿用甲"); c.patch(f"/api/tasks/{t1}", json={"settings": {"repeat": 5}}, headers=H)
check("新任务沿用本人设置", get(nt("沿用乙"))["settings"]["repeat"] == 5)
check("其他老师不串设置", get(nt("沿用丙", H2), H2)["settings"]["repeat"] == 3)
ta, tb = nt("并发甲"), nt("并发乙")
tok = H["Authorization"]
ths = [threading.Thread(target=lambda: A.patch_task(
           ta, A.TaskPatch(settings={"gap_after": 9}), tok)),
       threading.Thread(target=lambda: A.patch_task(
           tb, A.TaskPatch(settings={"gap_between": 4}), tok))]
[x.start() for x in ths]; [x.join() for x in ths]
s = get(nt("并发新"))["settings"]
check("并发改不同任务沿用设置不丢字段",
      s["gap_after"] == 9 and s["gap_between"] == 4, s)

# --- 词语库纠正链：撤销不反向污染；恢复完整性 ---
t = nt("撤销污染"); wid = add(t, "错词甲")
c.patch(f"/api/words/{wid}", json={"text": "正词乙"}, headers=H)
check("改词记纠正链", A.wordbook_lookup(uid, "错词甲")[0] == "正词乙")
c.patch(f"/api/words/{wid}", json={"text": "错词甲", "skip_wordbook": True}, headers=H)
check("撤销恢复不反向记链", A.wordbook_lookup(uid, "错词甲")[0] == "正词乙")
t = nt("恢复读音"); wid = add(t, "蒙古", pinyin=["méng", "gǔ"])
w = get(t)["words"][0]
check("恢复带读音不标假auto",
      w["auto_corrected"] == 0 and w["original_text"] is None
      and w["pinyin"] == ["méng", "gǔ"], w)

t = nt("恢复完整"); pid = upload(t, ["单薄", "苹果", "香蕉"])
ws = get(t)["words"]
c.patch(f"/api/tasks/{t}", json={"settings": {"shuffle": True}}, headers=H)
c.patch(f"/api/words/{ws[0]['id']}",
        json={"repeat_override": 2, "pause_override": 7}, headers=H)
exported(t)
snap = [x for x in get(t)["words"] if x["text"] == "单薄"][0]
c.delete(f"/api/words/{snap['id']}", headers=H)
nid = add(t, snap["text"], after_id=0, selected=snap["selected"],
          pinyin=snap["pinyin"], repeat_override=snap["repeat_override"],
          pause_override=snap["pause_override"], sort_dict=snap["sort_dict"],
          photo_id=snap["photo_id"], auto_corrected=bool(snap["auto_corrected"]),
          original_text=snap["original_text"], clip_key=snap["clip_key"])
w = [x for x in get(t)["words"] if x["id"] == nid][0]
check("撤销恢复单独设置/照片/标记/片段状态",
      w["repeat_override"] == 2 and w["pause_override"] == 7
      and w["photo_id"] == pid and w["auto_corrected"] == 1
      and w["status"] == "done" and w["clip_key"] == snap["clip_key"], w)
sel = sorted([x for x in get(t)["words"] if x["selected"]],
             key=lambda y: y["sort_dict"])
check("撤销恢复打乱听写位置",
      [x["text"] for x in sel].index("单薄") == snap["sort_dict"],
      ([x["text"] for x in sel], snap["sort_dict"]))

# --- 复制完整性 ---
t = nt("复制源")
for i in range(7):
    add(t, "词语" + chr(0x4E00 + i))
c.patch(f"/api/tasks/{t}", json={"settings": {"shuffle": True, "segment_on": True,
                                              "segment_size": 5, "repeat": 2},
                                 "visibility": "all"}, headers=H)
w0 = get(t)["words"][0]
c.patch(f"/api/words/{w0['id']}", json={"repeat_override": 4}, headers=H)
exported(t)
src = get(t)
cp = c.post(f"/api/tasks/{t}/copy", headers=H2).json()["id"]
dst = get(cp, H2)
key = lambda ws: [(x["text"], x["pinyin"], x["selected"], x["sort_orig"],
                   x["sort_dict"], x["segment_no"], x["status"],
                   x["repeat_override"]) for x in ws]
check("副本词语/顺序/分段/状态完整",
      key(src["words"]) == key(dst["words"]) and dst["settings"] == src["settings"],
      (key(src["words"]), key(dst["words"])))
check("副本私有草稿无导出",
      dst["visibility"] == "private" and dst["status"] == "draft"
      and dst["exports"] == [] and dst["mine"] is True, dst)
wl_src = c.get(f"/api/tasks/{t}/wordlist.txt", headers=H).text.splitlines()[2:]
wl_dst = c.get(f"/api/tasks/{cp}/wordlist.txt", headers=H2).text.splitlines()[2:]
check("副本清单与源同序", wl_src == wl_dst, (wl_src, wl_dst))
check("副本可直接拼接(缓存复用)",
      c.post(f"/api/tasks/{cp}/export", headers=H2).status_code == 200
      and len(get(cp, H2)["exports"]) == 2)

# --- 管理员后端生成不封死 ---
t = nt("管理员生成"); add(t, "苹果")
r = c.post(f"/api/tasks/{t}/generate", json={}, headers=admin)
check("管理员可生成老师任务", r.status_code == 200 and r.json()["done"] == 1, r.text)
check("管理员可导出老师任务",
      c.post(f"/api/tasks/{t}/export", headers=admin).status_code == 200)

# --- 过期清理与状态对账 ---
t = nt("过期"); pid = upload(t, ["苹果", "香蕉"]); exported(t)
wl_before = c.get(f"/api/tasks/{t}/wordlist.txt", headers=H).text
with A.db() as conn:
    conn.execute("UPDATE tasks SET files_expire_at='2000-01-01' WHERE id=?", (t,))
A.cleanup_expired()
d = get(t)
check("过期后回草稿/词待生成/导出清/照片过期",
      d["status"] == "draft" and all(x["status"] == "pending" for x in d["words"])
      and d["exports"] == [] and d["photos"][0]["status"] == "expired", d)
check("过期后清单保留同序",
      c.get(f"/api/tasks/{t}/wordlist.txt", headers=H).text == wl_before)
synth_calls.clear()
c.post(f"/api/tasks/{t}/generate", json={}, headers=H)
check("过期后重新生成走缓存零合成", synth_calls == [], synth_calls)
check("过期后可重新拼接",
      c.post(f"/api/tasks/{t}/export", headers=H).status_code == 200
      and get(t)["status"] == "exported")

# --- 删除级联：照片/导出文件清，共享片段不误伤其他任务 ---
t1 = nt("删除甲"); pid = upload(t1, ["苹果"]); exported(t1)
t2 = nt("删除乙"); add(t2, "苹果"); exported(t2)  # 与甲同词同设置共享片段
photo_name = get(t1)["photos"][0]["filename"]
export_name = get(t1)["exports"][0]["filename"]
assert c.delete(f"/api/tasks/{t1}", headers=H).status_code == 200
check("删任务照片/导出文件清掉",
      not (A.PHOTO_DIR / photo_name).exists()
      and not (A.EXPORT_DIR / export_name).exists()
      and c.get(f"/api/tasks/{t1}", headers=H).status_code == 404)
d2 = get(t2)
check("删任务不误伤共享片段的其他任务",
      d2["status"] == "exported" and d2["words"][0]["status"] == "done", d2)

print("\n" + ("全部通过" if not fails else f"失败 {len(fails)} 项: {fails}"))
sys.exit(1 if fails else 0)
