#!/usr/bin/env python3
"""多音字读音格式回归：pronunciation_dict 音节空格分隔（参差实测），
clip_key 带 fmt2 使 fmt1 错读音旧缓存永不命中。stub MiniMax，不耗额度。
运行：python3 backend/test_pronunciation.py
"""
import hashlib, json, os, pathlib, sys, tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-pron-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("OK  " if cond else "FAIL ") + name
          + (f" | {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


# 格式字符串：空格分隔每个音节
check("参差格式", A.pronunciation_tone("参差", ["cēn", "cī"]) == "参差/(cen1) (ci1)",
      A.pronunciation_tone("参差", ["cēn", "cī"]))
check("单薄格式", A.pronunciation_tone("单薄", ["dān", "báo"]) == "单薄/(dan1) (bao2)")
check("四字成语格式",
      A.pronunciation_tone("参差不齐", ["cēn", "cī", "bù", "qí"])
      == "参差不齐/(cen1) (ci1) (bu4) (qi2)")
check("单字无多余空格", A.pronunciation_tone("渚", ["zhǔ"]) == "渚/(zhu3)")

# clip_key 带格式版本：与 fmt1 旧公式不同，旧错音缓存不命中
def old_key(text, py, voice, speed):
    raw = json.dumps([text, py, voice, speed], ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


for text, py in [("参差", ["cēn", "cī"]), ("单薄", ["dān", "báo"]),
                 ("六年级语文词语听写", None)]:
    check(f"clip_key 已换代 {text}",
          A.clip_key(text, py, "presenter_female", 0.9)
          != old_key(text, py, "presenter_female", 0.9))
check("clip_key 稳定",
      A.clip_key("参差", ["cēn", "cī"], "v", 0.9)
      == A.clip_key("参差", ["cēn", "cī"], "v", 0.9))

# synthesize 实际发出的 payload 带空格格式
captured = {}


def fake_call(path, payload, timeout=90):
    captured["path"], captured["payload"] = path, payload
    mp3 = b"ID3" + b"\x00" * 300
    return {"data": {"audio": mp3.hex()},
            "extra_info": {"usage_characters": 4}}


A._minimax_call = fake_call
A.log_usage = lambda *a, **k: None
A.synthesize(1, "参差", ["cēn", "cī"], "presenter_female", 0.9)
check("synthesize payload 读音格式",
      captured["payload"].get("pronunciation_dict")
      == {"tone": ["参差/(cen1) (ci1)"]},
      json.dumps(captured["payload"].get("pronunciation_dict"),
                 ensure_ascii=False))

print(f"\n{'全部通过' if not fails else '失败: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
