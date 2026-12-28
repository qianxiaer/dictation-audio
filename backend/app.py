#!/usr/bin/env python3
"""词语听写音频工具 后端（FastAPI + SQLite）。

一个服务同时托管前端静态页面与 API。MiniMax key 读取优先级：
环境变量 MINIMAX_API_KEY > 管理员页面填写（Fernet 加密存 SQLite，
主密钥在 data/.master_key）> 本地开发安全保险库代理注入（可选）。
"""
import base64, gzip, hashlib, hmac, io, ipaddress, json, logging, logging.handlers, math, os, pathlib, random, re, secrets, traceback
import sqlite3, subprocess, threading, time, unicodedata, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from urllib.parse import quote as _url_quote
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pypinyin import Style, pinyin

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = pathlib.Path(os.environ.get("DATA_DIR", ROOT / "data"))
DATA.mkdir(parents=True, exist_ok=True)
(DB_PATH := DATA / "app.db")
PHOTO_DIR, CLIP_DIR, EXPORT_DIR = DATA / "photos", DATA / "clips", DATA / "exports"
for d in (PHOTO_DIR, CLIP_DIR, EXPORT_DIR):
    d.mkdir(exist_ok=True)
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "30"))
MINIMAX_HOST = os.environ.get("MINIMAX_HOST", "api.minimaxi.com")
VISION_MODEL = os.environ.get("MINIMAX_VISION_MODEL", "MiniMax-M3.1-Flash")
TTS_MODEL = os.environ.get("MINIMAX_TTS_MODEL", "speech-2.8-turbo")
DAILY_CHAR_LIMIT = int(os.environ.get("DAILY_CHAR_LIMIT", "0"))  # 0=不设阈值
# 导出 MP3：64kbps 单声道（alex 已定，原 32kbps 人声发闷）。
# 约 0.48MB/分钟，服务器带宽 4Mbps 时整段播放边下边播也够用。
EXPORT_BITRATE_KBPS = 64
# 照片长边上限：前端上传前已压到 1600，识别也用同一口径，
# 后端再兜底压一次（直连 API/旧客户端/压缩失败回退原图时不爆带宽）。
PHOTO_MAX_EDGE = 1600
WEEKLY_CHAR_LIMIT = int(os.environ.get("WEEKLY_CHAR_LIMIT", "0"))
# 首次设置一次性令牌（可选，审查修复第4轮）：公网新部署在环境变量里设
# SETUP_TOKEN 后，首次建管理员必须带对令牌，抢先注册窗口关闭；不设则
# 沿用旧口径（users 为空时页面可建，建完入口失效），现有部署不受影响。
SETUP_TOKEN = os.environ.get("SETUP_TOKEN", "").strip()
# 只信任可信反代 peer 的 X-Forwarded-For（默认本机 Caddy 同机反代）。
# Docker 部署时容器内 peer 是网桥网关，需在环境变量里把网桥网段加进来
# （如 TRUSTED_PROXY_CIDRS=127.0.0.0/8,::1/128,172.16.0.0/12），且后端
# 端口只能绑 127.0.0.1 对外只经 Caddy，否则直连者可伪造 XFF 绕限流。
def _parse_proxy_nets(raw):
    nets = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            pass  # 写错的网段忽略，退回只认 peer 本身，不误信 XFF
    return nets


_TRUSTED_PROXY_NETS = _parse_proxy_nets(
    os.environ.get("TRUSTED_PROXY_CIDRS", "127.0.0.0/8,::1/128"))
_MAX_SQLITE_ID = 9223372036854775807  # 超 int64 的 id 绑 SQLite 会 OverflowError 500

DEFAULT_SETTINGS = {
    "voice_id": "presenter_female", "voice_name": "女老师",
    "repeat": 3, "gap_between": 2.0, "gap_after": 5.0, "speed": 0.9,
    "intro_on": True, "intro_text": "六年级语文词语听写，请准备好纸笔",
    "outro_on": True, "outro_text": "听写结束，请认真检查",
    "intro_gap": 2.0, "outro_gap": 2.0,
    "segment_on": False, "segment_size": 40, "shuffle": False,
    "long_word_extra": True,
}
PREVIEW_TEXT = "六年级语文词语听写，请准备好纸笔"  # 音色试听固定句
VOICE_CANDIDATES = [
    {"voice_id": "presenter_female", "voice_name": "女老师（女性主持人）"},
    {"voice_id": "Chinese (Mandarin)_News_Anchor", "voice_name": "新闻女声"},
    {"voice_id": "audiobook_female_1", "voice_name": "女性有声书1"},
    {"voice_id": "female-chengshu", "voice_name": "成熟女性"},
    {"voice_id": "female-shaonv", "voice_name": "少女音色"},
    {"voice_id": "female-tianmei", "voice_name": "甜美女性"},
    {"voice_id": "male-qn-qingse", "voice_name": "青涩青年男声"},
    {"voice_id": "presenter_male", "voice_name": "男性主持人"},
]
# 内置共享读音纠正（pypinyin 默认易错词），老师可改，个人库优先
SEED_READINGS = {"单薄": ["dān", "báo"], "蒙古": ["měng", "gǔ"], "蒙骗": ["méng", "piàn"]}

app = FastAPI(title="词语听写音频工具")

_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';"
        " img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self';"
        " font-src 'self' data:; object-src 'none'; base-uri 'none';"
        " frame-ancestors 'none'; form-action 'self'")
# 请求体封顶（审查第4轮复查）：只看 Content-Length 会被 chunked 编码绕过，
# 未登录的大 multipart 还会在鉴权前被框架解析落盘。守卫中间件在读体前先
# 预鉴权写接口，再按实际流式字节数封顶（见 _RequestGuardMiddleware）。
_MAX_JSON_BODY = 2 * 1024 * 1024
_MAX_MULTIPART_BODY = 10 * 20 * 1024 * 1024 + 2 * 1024 * 1024  # 10 张×20MB+开销


@app.middleware("http")
async def _security_headers(request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    # 文件/日志链接带 token，禁止 Referer 把 token 带去外站
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    # 前端全是同源脚本/样式/图片/音频：CSP 封死注入脚本外带 localStorage 令牌。
    # Vue 模板有少量 style="" 属性，style-src 需保留 unsafe-inline。
    resp.headers.setdefault("Content-Security-Policy", _CSP)
    resp.headers.setdefault("Permissions-Policy",
                            "camera=(), microphone=(), geolocation=()")
    if request.url.path.startswith("/api/"):
        # 接口响应含任务/照片/用量/key 状态：共享电脑上不进浏览器缓存
        resp.headers.setdefault("Cache-Control", "no-store")
    elif request.url.path.startswith("/assets/") and resp.status_code == 200:
        # Vite 产物文件名带内容哈希：可长期缓存，更新自动换新文件名，
        # 4Mbps 带宽下回访不再重复下载 JS/CSS
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        # index.html 必须每次校验，否则新版 JS 的哈希文件名刷不出来
        resp.headers.setdefault("Cache-Control", "no-cache")
    if request.url.scheme == "https" or \
            request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https":
        resp.headers.setdefault("Strict-Transport-Security",
                                "max-age=31536000; includeSubDomains")
    return resp


class _GzipTextMiddleware:
    """只 gzip 文本类小响应（JSON/JS/CSS/HTML），省 4Mbps 带宽。

    绝不碰音频/图片（已压缩，gzip 只费 CPU）和 Range 响应
    （206 的 Content-Range 与整文件字节对应，压缩会让拖进度错位）。
    只处理已知 Content-Length 且不超过 8MB 的 200 响应，其余原样透传，
    流式文件响应不被缓冲。"""
    _TYPES = ("text/", "application/json", "application/javascript",
              "image/svg+xml")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        req_headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                       for k, v in scope.get("headers", [])}
        if "gzip" not in req_headers.get("accept-encoding", "") \
                or "range" in req_headers:
            return await self.app(scope, receive, send)
        start = None
        body = []

        async def send_wrapper(message):
            nonlocal start
            if message["type"] == "http.response.start":
                headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                           for k, v in message.get("headers", [])}
                ctype = headers.get("content-type", "")
                clen = headers.get("content-length", "")
                if (message["status"] == 200
                        and ctype.startswith(self._TYPES)
                        and "content-encoding" not in headers
                        and clen.isdigit() and 1024 <= int(clen) <= 8 * 1024 * 1024):
                    start = message  # 先攒着，压缩后再发
                    return
                await send(message)
            elif start is not None and message["type"] == "http.response.body":
                body.append(message.get("body", b""))
                if not message.get("more_body"):
                    raw = b"".join(body)
                    packed = gzip.compress(raw, compresslevel=6)
                    if len(packed) < len(raw):
                        hdrs = [(k, v) for k, v in start.get("headers", [])
                                if k.decode("latin-1").lower()
                                not in ("content-length", "etag")]
                        hdrs += [(b"content-length", str(len(packed)).encode()),
                                 (b"content-encoding", b"gzip"),
                                 (b"vary", b"Accept-Encoding")]
                        start = {**start, "headers": hdrs}
                        await send(start)
                        await send({"type": "http.response.body",
                                    "body": packed})
                    else:
                        await send(start)
                        await send({"type": "http.response.body", "body": raw})
                    start = None
            else:
                await send(message)

        await self.app(scope, receive, send_wrapper)


app.add_middleware(_GzipTextMiddleware)


class _RequestGuardMiddleware:
    """最外层守卫（审查第4轮复查）：写接口先预鉴权再读请求体，
    请求体按实际字节流封顶。

    - 未登录的大 multipart 原先会先被框架解析、临时文件落盘，之后才在
      处理函数里 401：公网未授权即可刷磁盘/带宽。现在 POST/PATCH/PUT/
      DELETE 的 /api/ 接口（登录/首次设置/登出除外）先验 Bearer 会话，
      无效直接 401，不读体。
    - JSON 体原先只查 Content-Length，chunked 编码可绕过 2MB 上限把
      超大体读进内存。现在逐块计数，超限回 413 并截断后续字节；
      照片 multipart 上限为 10 张×20MB+开销，其余请求体一律 2MB。
    预鉴权只验「是有效登录会话」，具体权限仍由各接口判定。"""
    _PUBLIC_WRITE = {"/api/login", "/api/setup", "/api/logout"}

    def __init__(self, app):
        self.app = app

    async def _reject(self, send, status, detail):
        body = json.dumps({"detail": detail}, ensure_ascii=False).encode()
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"content-security-policy", _CSP.encode()),
        ]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        # 路径 id 越界钳制（审查修复第4轮）：超 int64 的数字 id 绑 SQLite
        # 会 OverflowError 变 500，入口直接 404。片段 key 是 32 位十六进制
        # （极小概率全数字）不走这条；文件名段带扩展名也不是纯数字。
        if path.startswith("/api/") and not path.startswith("/api/clips/"):
            for seg in path.split("/"):
                digits = seg.lstrip("0") or "0"
                if seg.isdigit() and (len(digits) > 19
                                      or int(digits) > _MAX_SQLITE_ID):
                    return await self._reject(send, 404, "内容不存在")
        if scope.get("method") not in ("POST", "PATCH", "PUT", "DELETE"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        if path.startswith("/api/") and path not in self._PUBLIC_WRITE:
            try:
                await run_in_threadpool(current_user,
                                        headers.get("authorization"))
            except HTTPException:
                return await self._reject(send, 401, "请先登录")
            except Exception:
                log.exception("预鉴权失败 path=%s", _log_safe(path))
                return await self._reject(send, 503, "服务暂时不可用，请稍后重试")
        is_photo_upload = bool(re.fullmatch(r"/api/tasks/\d+/photos", path)) \
            and headers.get("content-type", "").startswith("multipart/form-data")
        cap = _MAX_MULTIPART_BODY if is_photo_upload else _MAX_JSON_BODY
        cl = headers.get("content-length", "")
        if cl.isdigit() and int(cl) > cap:
            return await self._reject(send, 413, "请求内容太大了，请刷新页面后重试")
        state = {"seen": 0, "over": False, "responded": False}

        async def guarded_receive():
            if state["over"]:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                state["seen"] += len(message.get("body", b""))
                if state["seen"] > cap:
                    state["over"] = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            if state["over"]:
                if not state["responded"] \
                        and message["type"] == "http.response.start":
                    state["responded"] = True
                    await self._reject(send, 413,
                                       "请求内容太大了，请刷新页面后重试")
                return  # 吞掉应用在超限后的响应，只回守卫的 413
            if message["type"] == "http.response.start":
                state["responded"] = True
            await send(message)

        try:
            await self.app(scope, guarded_receive, guarded_send)
        except Exception:
            if state["over"] and not state["responded"]:
                state["responded"] = True
                await self._reject(send, 413, "请求内容太大了，请刷新页面后重试")
                return
            raise
        if state["over"] and not state["responded"]:
            await self._reject(send, 413, "请求内容太大了，请刷新页面后重试")


app.add_middleware(_RequestGuardMiddleware)
_lock = threading.Lock()

# ---------- 服务端防连点（互斥/幂等） ----------
# 前端禁用按钮只是第一道；后端对耗时操作再加互斥：同一操作进行中
# 重复请求直接 409 中文提示，不重复调 MiniMax、不重复写库/导出。
# 单进程部署（uvicorn 单 worker）下进程内锁足够；多 worker 需换分布式锁。
# 锁注册表带引用计数：clip/task 锁 key 随词语与任务无限增长，
# 无人持有/等待时立即回收，长驻进程不泄漏锁对象。
_op_locks_guard = threading.Lock()
_op_locks = {}  # key -> [threading.Lock, refs]


def _acquire_keyed(key, timeout=-1):
    with _op_locks_guard:
        entry = _op_locks.get(key)
        if entry is None:
            entry = _op_locks[key] = [threading.Lock(), 0]
        entry[1] += 1
        lock = entry[0]
    if not lock.acquire(timeout=timeout):
        with _op_locks_guard:
            entry[1] -= 1
            if entry[1] == 0:
                _op_locks.pop(key, None)
        return None
    return lock


def _release_keyed(key, lock):
    lock.release()
    with _op_locks_guard:
        entry = _op_locks.get(key)
        if entry is not None and entry[0] is lock:
            entry[1] -= 1
            if entry[1] == 0:
                _op_locks.pop(key, None)


class _KeyedLock:
    """按 key 互斥的阻塞锁（clip 合成/ffmpeg/音色刷新等内部串行用）。"""
    def __init__(self, key, timeout=-1):
        self.key, self.timeout, self.lock = key, timeout, None

    def __enter__(self):
        self.lock = _acquire_keyed(self.key, self.timeout)
        if self.lock is None:
            raise TimeoutError(f"keyed lock timeout: {self.key}")
        return self

    def __exit__(self, *exc):
        _release_keyed(self.key, self.lock)
        return False


def _keyed_lock(key, timeout=-1):
    return _KeyedLock(key, timeout)


class _OpGuard:
    """互斥：拿不到锁 = 同一操作正在进行，抛 409。异常自动释放。

    timeout=0 非阻塞（耗时操作防连点）；短时编辑操作用 mutation_guard
    带几秒超时排队：与另一处短编辑撞上时等它做完，与生成/导出/识别
    撞上时等几秒后 409，避免编辑被耗时操作的旧快照覆盖。"""
    def __init__(self, key, label, timeout=0):
        self.key, self.label, self.lock, self.timeout = key, label, None, timeout

    def __enter__(self):
        self.lock = _acquire_keyed(self.key, self.timeout)
        if self.lock is None:
            log_event("op_blocked_duplicate", level=logging.WARNING,
                      op=self.key, label=self.label)
            raise HTTPException(409, f"{self.label}正在进行中，请稍等，不要连点")
        return self

    def __exit__(self, *exc):
        _release_keyed(self.key, self.lock)
        return False


def op_guard(key, label):
    return _OpGuard(key, label)


def mutation_guard(tid):
    """任务内容短编辑与生成/识别/导出共用同一把锁（带短超时排队）。"""
    return _OpGuard(f"task-heavy:{tid}", "这个听写的生成/识别/导出", timeout=3)


# 多位老师同时操作时的全局并发上限（审查第3轮）：单任务生成已用
# 4 线程池，但多任务叠加会让合成/识别请求数无上限地打 MiniMax
# （4Mbps 带宽下互相拖到超时重试、触发限流熔断），拼接 ffmpeg
# 则是本地 CPU 密集，多份并行只会互相拖慢。超限的排队等待，
# 不拒绝、不封死管理员后端生成；上限可用环境变量调。
def _sem_from_env(name, default):
    try:
        return threading.Semaphore(max(1, int(os.environ.get(name, default))))
    except (TypeError, ValueError):
        return threading.Semaphore(default)


_synth_sem = _sem_from_env("SYNTH_CONCURRENCY", 6)
_recognize_sem = _sem_from_env("RECOGNIZE_CONCURRENCY", 3)
_splice_sem = _sem_from_env("SPLICE_CONCURRENCY", 2)
# 照片解码同样封顶（审查第1轮）：40MP 上限单张解码后 RGB/RGBA 就有
# 120–160MB，EXIF 转置/convert 还各复制一份，多位老师同时传原图或
# 拉缩略图能把内存打爆。信号量罩住「解码→缩放→转码→编码」全过程
# （只罩解码、返回后在锁外 convert 仍是无上限并发），超限排队不拒绝；
# 服务器内存小可设 IMAGE_DECODE_CONCURRENCY=1。像素上限保持 40MP 不降，
# 前端已压到 1600、后端落盘也压 1600，降上限只会误拒合法原图。
_image_decode_sem = _sem_from_env("IMAGE_DECODE_CONCURRENCY", 2)
log = logging.getLogger("dictation")
LOG_DIR = DATA / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "app.log"
if not log.handlers:
    _fh = logging.handlers.RotatingFileHandler(
        LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(_fh)
    log.setLevel(logging.INFO)
    log.propagate = False


def _log_safe(v):
    """日志字段去控制字符/空白/等号：外部输入（登录用户名、任务标题等）
    不能换行伪造日志行，也不能用空格拼出假的 action=/user_id= 字段。"""
    return re.sub(r"[\x00-\x20\x7f=]", "_", str(v))


def log_event(action, user=None, level=logging.INFO, **fields):
    """结构化关键步骤日志。只记动作与 id/计数/耗时，严禁 key/密码/token/照片内容。"""
    parts = [f"action={action}"]
    if user:
        parts.append(f"user_id={user.get('id')} "
                     f"username={_log_safe(user.get('username'))}")
    for k, v in fields.items():
        if k.lower() in ("key", "api_key", "password", "token", "secret"):
            continue
        parts.append(f"{k}={_log_safe(v)}")
    log.log(level, " ".join(parts))


@app.exception_handler(RequestValidationError)
async def _validation_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422,
                        content={"detail": "请求参数不对，请刷新页面后重试"})


@app.exception_handler(Exception)
async def _unhandled_handler(request: Request, exc: Exception):
    # 未预期错误返回可定位的中文类别；堆栈只进服务端日志，不回前端
    log.error("未处理异常 %s %s\n%s", request.method, _log_safe(request.url.path),
              "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
    # 类别判断只看异常类型与粗粒度关键词，不把内部细节透传给前端
    name = type(exc).__name__
    msg = str(exc).lower()
    if isinstance(exc, sqlite3.OperationalError) and ("locked" in msg or "busy" in msg):
        status, detail = 503, "数据库忙，请稍等几秒再试（不要连点）"
    elif isinstance(exc, sqlite3.IntegrityError):
        status, detail = 409, "数据冲突（可能已存在或已被修改），请刷新后重试"
    elif isinstance(exc, OverflowError):
        # 越界数值兜底（审查修复第4轮）：入口已钳制，漏网的也回 400 不 500
        status, detail = 400, "请求参数超出范围，请刷新页面后重试"
    elif isinstance(exc, sqlite3.Error):
        status, detail = 500, "数据库处理失败，请稍后重试；如反复出现请告诉管理员"
    elif name in ("MiniMaxError", "QuotaError") or isinstance(
            exc, (urllib.error.URLError, TimeoutError, ConnectionError)):
        status, detail = 502, "外部接口（MiniMax）调用失败，请稍后重试；如反复出现请管理员检查密钥与额度"
    elif isinstance(exc, (OSError, subprocess.SubprocessError)):
        status, detail = 500, "文件/音频处理失败，请稍后重试；如反复出现请告诉管理员"
    elif isinstance(exc, (ValueError, KeyError, TypeError, json.JSONDecodeError)):
        status, detail = 500, "数据格式处理失败，请刷新页面后重试；如反复出现请告诉管理员"
    else:
        status, detail = 500, "服务器内部错误，请稍后重试；如反复出现，请把操作步骤告诉管理员"
    return JSONResponse(status_code=status, content={"detail": detail})


class _ClosingConnection(sqlite3.Connection):
    """with 退出即关闭连接。

    sqlite3.Connection.__exit__ 只 commit/rollback、不 close，全站 57 处
    with db() 每请求泄漏一个连接（fd+WAL 句柄），长期运行耗尽文件描述符
    致站点 500（2026-12-26 服务器实测，LimitNOFILE 只是临时缓解）。
    覆写 __exit__：先按原语义 commit/rollback，再强制 close，
    调用点零改动。手动 close 过的连接重复 close 无害。"""

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def db():
    conn = sqlite3.connect(DB_PATH, timeout=30, factory=_ClosingConnection)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA synchronous=NORMAL")
    except BaseException:
        # PRAGMA 抛错（DB 损坏/磁盘问题）时连接还没交到调用方手里，
        # 不在此关闭就泄漏一个 fd+WAL 句柄（审查第1轮）
        conn.close()
        raise
    return conn


def now():
    return datetime.now(timezone.utc).isoformat()


def _today_cn():
    """老师看到的日期一律按 Asia/Shanghai：服务器/Docker 常是 UTC，
    用本地时间会在凌晨把标题/导出文件名写成昨天，与列表口径对不上。"""
    return datetime.now(timezone.utc) + timedelta(hours=8)


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
 id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, pass_hash TEXT, role TEXT DEFAULT 'teacher',
 display_name TEXT, active INTEGER DEFAULT 1, created_at TEXT);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS tasks(
 id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER, title TEXT, settings TEXT, visibility TEXT DEFAULT 'private',
 shared_with TEXT DEFAULT '[]', status TEXT DEFAULT 'draft', created_at TEXT, updated_at TEXT,
 files_expire_at TEXT);
CREATE TABLE IF NOT EXISTS photos(
 id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER, filename TEXT, sort INTEGER, status TEXT DEFAULT 'pending',
 error TEXT, word_count INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS words(
 id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER, photo_id INTEGER, text TEXT, pinyin TEXT,
 polyphone TEXT, selected INTEGER DEFAULT 1, repeat_override INTEGER, pause_override REAL,
 status TEXT DEFAULT 'pending', clip_key TEXT, modified INTEGER DEFAULT 0, suspect INTEGER DEFAULT 0,
 auto_corrected INTEGER DEFAULT 0, original_text TEXT, sort_orig INTEGER, sort_dict INTEGER,
 segment_no INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS wordbook(
 id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT, owner_id INTEGER, kind TEXT, wrong TEXT, correct TEXT,
 reading TEXT, hits INTEGER DEFAULT 0, created_by INTEGER, created_at TEXT, updated_at TEXT,
 UNIQUE(scope, owner_id, kind, wrong));
CREATE TABLE IF NOT EXISTS usage_log(
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, kind TEXT, chars INTEGER DEFAULT 0,
 calls INTEGER DEFAULT 1, detail TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS clip_cache(
 cache_key TEXT PRIMARY KEY, filename TEXT, chars INTEGER, created_at TEXT, model TEXT);
CREATE TABLE IF NOT EXISTS exports(
 id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER, filename TEXT, segment_no INTEGER, created_at TEXT,
 word_count INTEGER);
CREATE TABLE IF NOT EXISTS settings(
 key TEXT PRIMARY KEY, value TEXT, updated_at TEXT, updated_by INTEGER);
CREATE TABLE IF NOT EXISTS user_settings(
 user_id INTEGER PRIMARY KEY, settings TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS usage_log_archive(
 month TEXT, user_id INTEGER, kind TEXT, chars INTEGER DEFAULT 0,
 calls INTEGER DEFAULT 0, PRIMARY KEY(month, user_id, kind));
"""


def _add_column(c, table, column, decl):
    cols = [r["name"] for r in c.execute(f"PRAGMA table_info({table})")]
    if column not in cols:
        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


# id 永不复用：INTEGER PRIMARY KEY 删掉最大 id 后新行会复用同一 id，
# 另一台设备/标签页拿着旧 id 的迟到请求（删/改词/改设置）会打到新任务/新词上。
# 存量库在 init_db 里一次性重建为 AUTOINCREMENT（单事务，崩溃回滚）。
_AUTOINCREMENT_DDL = {
    "users": "id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, pass_hash TEXT,"
             " role TEXT DEFAULT 'teacher', display_name TEXT, active INTEGER DEFAULT 1,"
             " created_at TEXT",
    "tasks": "id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER, title TEXT, settings TEXT,"
             " visibility TEXT DEFAULT 'private', shared_with TEXT DEFAULT '[]',"
             " status TEXT DEFAULT 'draft', created_at TEXT, updated_at TEXT, files_expire_at TEXT",
    "photos": "id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER, filename TEXT, sort INTEGER,"
              " status TEXT DEFAULT 'pending', error TEXT, word_count INTEGER DEFAULT 0,"
              " created_at TEXT",
    "words": "id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER, photo_id INTEGER, text TEXT,"
             " pinyin TEXT, polyphone TEXT, selected INTEGER DEFAULT 1, repeat_override INTEGER,"
             " pause_override REAL, status TEXT DEFAULT 'pending', clip_key TEXT,"
             " modified INTEGER DEFAULT 0, suspect INTEGER DEFAULT 0,"
             " auto_corrected INTEGER DEFAULT 0, original_text TEXT, sort_orig INTEGER,"
             " sort_dict INTEGER, segment_no INTEGER DEFAULT 1",
    "wordbook": "id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT, owner_id INTEGER, kind TEXT,"
                " wrong TEXT, correct TEXT, reading TEXT, hits INTEGER DEFAULT 0,"
                " created_by INTEGER, created_at TEXT, updated_at TEXT,"
                " UNIQUE(scope, owner_id, kind, wrong)",
    "usage_log": "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, kind TEXT,"
                 " chars INTEGER DEFAULT 0, calls INTEGER DEFAULT 1, detail TEXT, created_at TEXT",
    "exports": "id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER, filename TEXT,"
               " segment_no INTEGER, created_at TEXT, word_count INTEGER",
}


def _migrate_autoincrement(c):
    for table, ddl in _AUTOINCREMENT_DDL.items():
        row = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                        (table,)).fetchone()
        if not row or "AUTOINCREMENT" in (row["sql"] or "").upper():
            continue
        cols = ",".join(r["name"] for r in c.execute(f"PRAGMA table_info({table})"))
        c.execute(f"DROP TABLE IF EXISTS _new_{table}")
        c.execute(f"CREATE TABLE _new_{table}({ddl})")
        c.execute(f"INSERT INTO _new_{table}({cols}) SELECT {cols} FROM {table}")
        c.execute(f"DROP TABLE {table}")
        c.execute(f"ALTER TABLE _new_{table} RENAME TO {table}")


def init_db():
    with db() as c:
        # WAL 是数据库级持久设置，启动时设一次即可，不必每连接重复执行
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        _add_column(c, "clip_cache", "model", "TEXT")
        _add_column(c, "exports", "word_count", "INTEGER")
        c.execute("BEGIN IMMEDIATE")
        _migrate_autoincrement(c)
        c.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user"
                  " ON sessions(user_id)")
        # 全表扫描治理（审查修复第4轮）：任务列表按可见范围+更新时间、
        # 片段鉴权按 clip_key、词/照片/导出按 task_id、用量按时间查，
        # 全部走索引，历史任务/用量再多也不整表扫。
        for ddl in (
                "CREATE INDEX IF NOT EXISTS idx_tasks_owner_updated"
                " ON tasks(owner_id, updated_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_tasks_visibility_updated"
                " ON tasks(visibility, updated_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_tasks_updated"
                " ON tasks(updated_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_words_task"
                " ON words(task_id, selected)",
                "CREATE INDEX IF NOT EXISTS idx_words_clip_key"
                " ON words(clip_key)",
                "CREATE INDEX IF NOT EXISTS idx_words_photo"
                " ON words(photo_id)",
                "CREATE INDEX IF NOT EXISTS idx_photos_task"
                " ON photos(task_id)",
                "CREATE INDEX IF NOT EXISTS idx_exports_task"
                " ON exports(task_id)",
                "CREATE INDEX IF NOT EXISTS idx_usage_created"
                " ON usage_log(created_at)",
                "CREATE INDEX IF NOT EXISTS idx_usage_user_created"
                " ON usage_log(user_id, created_at)",
                "CREATE INDEX IF NOT EXISTS idx_wordbook_owner"
                " ON wordbook(owner_id)"):
            c.execute(ddl)
        # 会话令牌只存 SHA-256：DB 文件泄露也不能直接拿令牌登录。
        # 存量明文令牌一次性哈希化，在线会话不中断。
        for r in c.execute("SELECT token FROM sessions").fetchall():
            if not re.fullmatch(r"[0-9a-f]{64}", r["token"] or ""):
                c.execute("UPDATE OR IGNORE sessions SET token=? WHERE token=?",
                          (hashlib.sha256((r["token"] or "").encode()).hexdigest(),
                           r["token"]))
        # 共享词条 owner_id 为 NULL，原 UNIQUE 约束对 NULL 不生效，
        # 并发升共享可能留下两条同词共享词条、读音取哪条不确定：
        # 先按 updated_at 最新去重，再建部分唯一索引兜底。
        seen = {}
        for r in c.execute("SELECT id,kind,wrong FROM wordbook WHERE scope='shared'"
                           " ORDER BY COALESCE(updated_at,''), id"):
            if (r["kind"], r["wrong"]) in seen:
                c.execute("DELETE FROM wordbook WHERE id=?",
                          (seen[(r["kind"], r["wrong"])],))
            seen[(r["kind"], r["wrong"])] = r["id"]
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_wordbook_shared"
                  " ON wordbook(kind,wrong) WHERE scope='shared'")
        # 识别中途进程被杀留下的 recognizing 状态复位，不永久卡住
        c.execute("UPDATE photos SET status=CASE WHEN EXISTS"
                  " (SELECT 1 FROM words WHERE words.photo_id=photos.id)"
                  " THEN 'done' ELSE 'pending' END WHERE status='recognizing'")
        # TTS 模型变更（改环境变量需重启）：旧模型片段全部失效待重生成，
        # 不能拿旧模型音频拼接。首次记录时假定存量片段即当前模型所合成。
        row = c.execute("SELECT value FROM settings WHERE key='clip_model'").fetchone()
        if not row:
            c.execute("INSERT INTO settings(key,value,updated_at) VALUES('clip_model',?,?)",
                      (TTS_MODEL, now()))
            c.execute("UPDATE clip_cache SET model=? WHERE model IS NULL", (TTS_MODEL,))
        elif row["value"] != TTS_MODEL:
            c.execute("UPDATE words SET status='pending' WHERE status='done'")
            # 旧导出是旧模型拼的：回草稿并保留文件，前端提示「上次拼接」，
            # 不能词已待生成、任务还显示已生成，重新生成后更不能冒充新导出。
            c.execute("UPDATE tasks SET status='draft' WHERE status='exported'")
            c.execute("UPDATE settings SET value=?,updated_at=? WHERE key='clip_model'",
                      (TTS_MODEL, now()))
        # 读音格式换代（fmt1 无空格读错多音字 -> fmt2）：clip_key 换代后
        # 旧词靠对账显示待生成，但任务 exported 状态与旧导出文件不会自己
        # 失效，老师会把错读音的整段音频当最新版下载。首次记录/版本变化时
        # 一次性落库失效：clip_key 与当前设置算出的不一致的 done 词回
        # 待生成，已导出任务一律回草稿（文件保留，前端提示上次拼接，
        # 重新生成+重新拼接后才恢复已生成）。无标记的存量库无法区分
        # 导出是在换代前还是后拼的，保守全回草稿，只此一次。
        pron = c.execute("SELECT value FROM settings WHERE key='pron_fmt'").fetchone()
        if not pron or pron["value"] != PRON_FMT:
            if pron or c.execute("SELECT 1 FROM tasks LIMIT 1").fetchone():
                settings_by_task = {}
                for t in c.execute("SELECT id,settings FROM tasks"):
                    try:
                        settings_by_task[t["id"]] = clean_settings(
                            json.loads(t["settings"] or "{}"))
                    except (json.JSONDecodeError, TypeError):
                        settings_by_task[t["id"]] = dict(DEFAULT_SETTINGS)
                for w in c.execute("SELECT id,task_id,text,pinyin,clip_key"
                                   " FROM words WHERE status='done'").fetchall():
                    st = settings_by_task.get(w["task_id"], DEFAULT_SETTINGS)
                    try:
                        py = json.loads(w["pinyin"] or "[]")
                    except (json.JSONDecodeError, TypeError):
                        py = None
                    if w["clip_key"] != clip_key(w["text"], py, st["voice_id"],
                                                  st["speed"]):
                        c.execute("UPDATE words SET status='pending' WHERE id=?",
                                  (w["id"],))
                c.execute("UPDATE tasks SET status='draft' WHERE status='exported'")
            c.execute("INSERT INTO settings(key,value,updated_at) VALUES('pron_fmt',?,?)"
                      " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                      " updated_at=excluded.updated_at", (PRON_FMT, now()))
        # 日志访问令牌：首次启动自动生成，管理员可在管理页查看/重新生成
        if not c.execute("SELECT value FROM settings WHERE key='log_token'").fetchone():
            c.execute("INSERT INTO settings(key,value,updated_at) VALUES('log_token',?,?)",
                      (secrets.token_urlsafe(32), now()))
        seeded = c.execute("SELECT value FROM settings WHERE key='seeded_readings_v1'").fetchone()
        if not seeded:
            c.execute("INSERT INTO settings(key,value,updated_at) VALUES('seeded_readings_v1','1',?)",
                      (now(),))
        for word, reading in (SEED_READINGS.items() if not seeded else []):
            exists = c.execute("SELECT id FROM wordbook WHERE scope='shared' AND kind='reading'"
                               " AND wrong=?", (word,)).fetchone()
            if not exists:
                c.execute(
                    "INSERT INTO wordbook(scope,owner_id,kind,wrong,correct,reading,created_at,updated_at)"
                    " VALUES('shared',NULL,'reading',?,?,?,?,?)",
                    (word, word, json.dumps(reading, ensure_ascii=False), now(), now()))



def _clean_text(s, limit=200):
    """外部文本去控制字符与双向覆盖符（防清单/文件名伪造），再截断。"""
    return re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "",
                  str(s))[:limit]


def _valid_pinyin(py, text):
    """拼音校验（加词/改词共用）：与字数一致、每音节 1–10 字符。
    只封能伪造 MiniMax pronunciation_dict 读音指令的字符（空白/控制/
    双向覆盖符与 /、括号），超长音节会把任务响应/DB 撑大（审查第4轮）。
    数字等自动拼音本身会产出的字符（如「第3课」的 3）必须放行，
    否则撤销恢复这类词会被误拒（最后全量审查）。"""
    return (isinstance(py, list) and len(py) == len(text)
            and all(isinstance(x, str) and 1 <= len(x) <= 10
                    and not any(ch.isspace() or ch in "/()"
                                or unicodedata.category(ch) in ("Cc", "Cf")
                                for ch in x)
                    for x in py))


def _finite_float(v):
    """转有限浮点，NaN/无穷大/布尔/不可转一律 None（审查修复第4轮）：
    JSON 的 1e400 解析成 inf、NaN 也能进请求体，int(inf) 抛
    OverflowError 变 500，NaN 参与 min/max 还会静默变成上限值。"""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _clean_pause(v):
    """单独停顿清洗：有限且 >=0 才钳到 0–60，NaN/无穷大/负数=不设
    （审查修复第4轮，NaN 原先经 min/max 静默变成 60 秒）。"""
    f = _finite_float(v)
    return round(max(0.0, min(60.0, f)), 2) if f is not None and f >= 0 else None


# ---------- 听写设置（每位老师沿用上一次） ----------
def clean_settings(raw, base=None):
    """只保留已知字段并钳制范围，防止脏数据/越界值进库。"""
    out = dict(base or DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return out
    def num(key, lo, hi, cast=float):
        if key in raw:
            f = _finite_float(raw[key])
            if f is None:
                return  # 越界/NaN/无穷大保留原值，不抛错不变 500
            v = max(lo, min(hi, cast(f)))
            # 浮点参数只留 2 位小数：语速/间隔微抖动不能绕过片段缓存
            # 与静音文件复用、逐次重新合成烧额度/堆文件
            out[key] = round(v, 2) if cast is float else v
    def boolean(key):
        if key in raw:
            out[key] = bool(raw[key])
    def text(key, limit=200):
        if key in raw and isinstance(raw[key], str):
            out[key] = _clean_text(raw[key], limit)
    text("voice_id", 100); text("voice_name", 100)
    text("intro_text"); text("outro_text")
    num("repeat", 1, 5, int); num("segment_size", 5, 200, int)
    num("gap_between", 0, 30); num("gap_after", 0, 60); num("speed", 0.5, 2)
    num("intro_gap", 0, 30); num("outro_gap", 0, 30)
    for k in ("intro_on", "outro_on", "segment_on", "shuffle", "long_word_extra"):
        boolean(k)
    if not out.get("voice_id"):
        out["voice_id"] = DEFAULT_SETTINGS["voice_id"]
        out["voice_name"] = DEFAULT_SETTINGS["voice_name"]
    # 只改 voice_id 没带 voice_name 时名称必须跟上，否则界面/沿用设置显示错音色；
    # 只改 voice_name 不改 id 是纯显示造假，恢复原名。
    if "voice_id" in raw and "voice_name" not in raw:
        cand = next((v["voice_name"] for v in VOICE_CANDIDATES
                     if v["voice_id"] == out["voice_id"]), None)
        out["voice_name"] = cand or out["voice_id"]
    elif "voice_name" in raw and "voice_id" not in raw and base:
        out["voice_name"] = base.get("voice_name", out["voice_name"])
    return out


def remember_settings_diff(c, user_id, changed):
    """只把本次真正改动的字段并入「沿用设置」。

    改旧任务的一个字段，不能把旧任务的整套设置顶掉老师最近的沿用设置；
    与任务 settings 在同一事务内双写，避免两处不一致。"""
    if not changed:
        return
    row = c.execute("SELECT settings FROM user_settings WHERE user_id=?",
                    (user_id,)).fetchone()
    try:
        base = clean_settings(json.loads(row["settings"] or "{}")) if row else dict(DEFAULT_SETTINGS)
    except json.JSONDecodeError:
        base = dict(DEFAULT_SETTINGS)
    merged = clean_settings(changed, base=base)
    c.execute("INSERT INTO user_settings(user_id,settings,updated_at) VALUES(?,?,?)"
              " ON CONFLICT(user_id) DO UPDATE SET settings=excluded.settings,"
              " updated_at=excluded.updated_at",
              (user_id, json.dumps(merged, ensure_ascii=False), now()))

# ---------- 拼音 ----------
def auto_pinyin(text):
    return [p[0] for p in pinyin(text, style=Style.TONE)]


def polyphone_info(text):
    info = {}
    for i, ch in enumerate(text):
        cands = pinyin(ch, style=Style.TONE, heteronym=True)[0]
        cands = list(dict.fromkeys(cands))
        if len(cands) > 1:
            info[str(i)] = cands
    return info


def tone_numbers(py_list):
    """带声调符号拼音 -> 声调数字拼音（供 TTS pronunciation_dict）。"""
    marks = {"ā": ("a", 1), "á": ("a", 2), "ǎ": ("a", 3), "à": ("a", 4),
             "ē": ("e", 1), "é": ("e", 2), "ě": ("e", 3), "è": ("e", 4),
             "ī": ("i", 1), "í": ("i", 2), "ǐ": ("i", 3), "ì": ("i", 4),
             "ō": ("o", 1), "ó": ("o", 2), "ǒ": ("o", 3), "ò": ("o", 4),
             "ū": ("u", 1), "ú": ("u", 2), "ǔ": ("u", 3), "ù": ("u", 4),
             "ǖ": ("v", 1), "ǘ": ("v", 2), "ǚ": ("v", 3), "ǜ": ("v", 4), "ü": ("v", 0)}
    out = []
    for py in py_list:
        tone, s = 5, ""
        for ch in py:
            if ch in marks:
                base, t = marks[ch]
                s += base
                if t:
                    tone = t
            else:
                s += ch
        out.append(f"{s}{tone}")
    return out


def is_suspect(text):
    return len(text) <= 1 or not re.fullmatch(r"[一-鿿]+", text)


# ---------- MiniMax ----------
class MiniMaxError(Exception):
    """retryable=False：鉴权/参数等重试也不会好的错误，不许乱重试耗额度/时间。
    fatal=True：整批都会失败（额度/鉴权/断网），批量生成立即熔断剩余词。"""
    def __init__(self, msg, retryable=True, fatal=False, kind=""):
        super().__init__(msg)
        self.retryable, self.fatal, self.kind = retryable, fatal, kind


class QuotaError(MiniMaxError):
    def __init__(self, msg="额度不足"):
        super().__init__(msg, retryable=False, fatal=True, kind="quota")


RETRY_DELAY = 1.0  # 重试前小退避，避免限流/抖动时立刻再打


def _retryable(e):
    # 只重试 MiniMax 可重试错误；本地 DB/文件错误重试会重复合成耗额度
    return isinstance(e, MiniMaxError) and e.retryable


def _err_text(e):
    """给老师看的错误文案：只透传已分类的中文信息，内部异常不漏英文堆栈词。"""
    if isinstance(e, MiniMaxError):
        return str(e)
    if isinstance(e, (OSError, subprocess.SubprocessError)):
        return "文件/音频处理失败（可能磁盘满或权限不对），请稍后重试；如反复出现请告诉管理员"
    if isinstance(e, sqlite3.Error):
        return "数据库处理失败，请稍后重试；如反复出现请告诉管理员"
    return "处理失败，请稍后重试；如反复出现请告诉管理员"


# ---------- MiniMax key 存储（管理员页面填写，加密落库） ----------
MASTER_KEY_PATH = DATA / ".master_key"
SETTING_MINIMAX_KEY = "minimax_api_key_encrypted"
_fernet = None
_fernet_lock = threading.Lock()


def _get_fernet():
    """主密钥文件 data/.master_key（600 权限），不存在则自动生成。
    文件损坏（写一半进程被杀等）时旧页面 key 已不可解密：把坏文件改名留档
    并生成新主密钥，管理员重新填写 key 即可恢复，而不是永远保存失败。"""
    global _fernet
    if _fernet is not None:
        return _fernet
    from cryptography.fernet import Fernet
    with _fernet_lock:
        if _fernet is not None:
            return _fernet
        raw = None
        if MASTER_KEY_PATH.exists():
            raw = MASTER_KEY_PATH.read_bytes().strip()
            try:
                Fernet(raw)
            except Exception:
                backup = MASTER_KEY_PATH.with_name(
                    f".master_key.corrupt-{int(time.time())}")
                try:
                    MASTER_KEY_PATH.replace(backup)
                except OSError:
                    pass
                log.error("主密钥文件损坏，已改名留档 %s 并重新生成；"
                          "页面保存的 MiniMax key 需管理员重新填写", backup.name)
                raw = None
        if raw is None:
            raw = Fernet.generate_key()
            fd = os.open(MASTER_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                f = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)  # fdopen 失败时 fd 还没被接管，不关泄漏
                raise
            with f:
                f.write(raw)
        try:
            os.chmod(MASTER_KEY_PATH, 0o600)
        except OSError:
            pass
        _fernet = Fernet(raw)
        return _fernet


def _page_key_row():
    with db() as c:
        return c.execute(
            "SELECT s.value, s.updated_at, u.username AS updated_by_name"
            " FROM settings s LEFT JOIN users u ON u.id=s.updated_by WHERE s.key=?",
            (SETTING_MINIMAX_KEY,)).fetchone()


def _page_key():
    """返回 (key或None, 解密是否失败)。"""
    row = _page_key_row()
    if not row or not row["value"]:
        return None, False
    try:
        return _get_fernet().decrypt(row["value"].encode()).decode(), False
    except Exception:
        return None, True


def effective_minimax_key():
    """统一取 key：环境变量 > 页面保存 > None（调用方再走本地代理注入）。
    返回 (key或None, 来源 env/page/none, 页面key解密失败标记)。"""
    env = os.environ.get("MINIMAX_API_KEY", "").strip()
    if env:
        return env, "env", False
    key, broken = _page_key()
    if key:
        return key, "page", False
    return None, "none", broken


def minimax_key_status():
    """脱敏状态，绝不包含完整 key。"""
    env = os.environ.get("MINIMAX_API_KEY", "").strip()
    row = _page_key_row()
    page_key, broken = _page_key()
    if env:
        configured, source, masked = True, "env", "****" + env[-4:]
    elif page_key:
        configured, source, masked = True, "page", "****" + page_key[-4:]
    else:
        configured, source, masked = False, "none", None
    return {
        "configured": configured, "source": source, "masked": masked,
        "page_configured": bool(row and row["value"]),
        "page_masked": ("****" + page_key[-4:]) if page_key else None,
        "decrypt_error": broken,
        "updated_at": row["updated_at"] if row else None,
        "updated_by": row["updated_by_name"] if row else None,
    }


# MiniMax 响应封顶（审查第1轮）：原先 r.read() 无上限，上游异常/被劫持
# 时超大响应直接吃光内存；socket timeout 只管单次 recv 间隔，慢速滴流
# （每隔几十秒发一点）能把合成/识别名额无限期占住。合法响应最大的是
# TTS 音频 hex（片头 200 字约几十秒音频，hex 后不到 1MB），8MB 已留足
# 余量；总时长以 timeout 为全程预算（连接+读体），超限明确报错不重试。
try:
    _MINIMAX_MAX_RESPONSE_BYTES = max(
        1024, int(os.environ.get("MINIMAX_MAX_RESPONSE_BYTES", 8 * 1024 * 1024)))
except (TypeError, ValueError):
    _MINIMAX_MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class _ResponseTooLarge(Exception):
    pass


def _read_capped(stream, cap, deadline):
    """分块读响应体：累计超 cap 抛 _ResponseTooLarge，
    全程超过 deadline 抛 TimeoutError。调用方负责关闭 stream。"""
    read = getattr(stream, "read1", None) or stream.read
    chunks, total = [], 0
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError("minimax response deadline exceeded")
        try:
            chunk = read(65536)
        except TypeError:
            chunk = read()  # 极少数流的 read 不接受长度参数，整读后仍查上限
            read = lambda n: b""
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > cap:
            raise _ResponseTooLarge(f"minimax response over {cap} bytes")
        chunks.append(chunk)


def _minimax_call(path, payload, timeout=180):
    req = urllib.request.Request(
        f"https://{MINIMAX_HOST}{path}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    key, _source, broken = effective_minimax_key()
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    elif broken:
        raise MiniMaxError("页面保存的 MiniMax 密钥无法解密（主密钥文件可能丢失），"
                           "请管理员在管理页重新填写", retryable=False, fatal=True, kind="auth")
    else:  # 本地开发：安全保险库代理注入（生产靠页面填写或环境变量）
        try:
            import sys
            sys.path.insert(0, os.environ.get(
                "MINIMAX_SURROGATE_PATH", "/opt/muse/skills/custom-connector-setup/bin"))
            from dynamic_credentials import add_surrogate_to_request
            add_surrogate_to_request(req, "custom.minimax", allowed_hosts=[MINIMAX_HOST])
        except Exception:
            raise MiniMaxError("未配置 MiniMax 密钥，请管理员登录后在「管理」页填写",
                               retryable=False, fatal=True, kind="auth")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a):
            raise RuntimeError("redirect refused")

    http_code = None
    deadline = time.monotonic() + timeout  # 连接+读体全程预算，慢滴流也封顶
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as r:
            body = _read_capped(r, _MINIMAX_MAX_RESPONSE_BYTES, deadline)
    except _ResponseTooLarge:
        raise MiniMaxError("MiniMax 接口返回数据过大，请稍后重试；"
                           "如反复出现请告诉管理员", retryable=False)
    except urllib.error.HTTPError as e:
        http_code = e.code
        try:
            body = _read_capped(e, _MINIMAX_MAX_RESPONSE_BYTES, deadline)
        except Exception:
            body = b""  # 错误体读不了/过大/超时：按 HTTP 状态码分类即可
        finally:
            e.close()  # HTTPError 也是响应对象，不关泄漏连接（审查第1轮）
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        # 断网/超时/DNS：重试一次仍失败则整批熔断，别逐词各等两个超时
        raise MiniMaxError("连接 MiniMax 接口失败（网络超时或中断），请稍后重试",
                           retryable=True, fatal=True, kind="network") from e
    except RuntimeError as e:  # 重定向被拒等
        raise MiniMaxError("MiniMax 接口连接异常，请管理员检查接口配置",
                           retryable=False, fatal=True, kind="auth") from e
    try:
        resp = json.loads(body.decode(errors="replace"))
    except Exception:
        resp = None
    if not isinstance(resp, dict):
        if http_code == 429:
            raise QuotaError("接口限流或额度已用完，请稍后再试")
        if http_code in (401, 403):
            raise MiniMaxError("MiniMax 密钥无效或无权限，请管理员在管理页检查密钥",
                               retryable=False, fatal=True, kind="auth")
        if http_code and 400 <= http_code < 500:
            raise MiniMaxError(f"MiniMax 接口请求被拒（HTTP {http_code}），请稍后重试；"
                               "如反复出现请告诉管理员", retryable=False)
        raise MiniMaxError("MiniMax 接口返回格式异常，请稍后重试")
    base = resp.get("base_resp")
    if not isinstance(base, dict):
        base = {}
    code = base.get("status_code", 0)
    # 上游 msg 会透传给老师看：去控制字符并封顶，不原样回显任意内容
    msg = _clean_text(str(base.get("status_msg", "") or ""), 200)
    if isinstance(code, str) and code.strip().lstrip("-").isdigit():
        code = int(code)
    if code not in (0, None):
        low = msg.lower()
        if code in (1002,) or "rate limit" in low or "too many" in low or http_code == 429:
            raise QuotaError("接口限流或额度已用完，请稍后再试")
        if code in (1008, 1026, 1039) or any(k in low for k in
                ("quota", "balance", "insufficient", "limit exceeded", "额度", "余额", "用量")):
            raise QuotaError(msg or f"额度不足（{code}）")
        if code in (1004,) or http_code in (401, 403) or any(k in low for k in
                ("unauthorized", "invalid api key", "authentication", "鉴权", "无权限")):
            raise MiniMaxError("MiniMax 密钥无效或无权限，请管理员在管理页检查密钥",
                               retryable=False, fatal=True, kind="auth")
        if code in (2013,) or (http_code and 400 <= http_code < 500):
            raise MiniMaxError(f"MiniMax 接口参数错误（{code}）：{msg}" if msg else
                               "MiniMax 接口参数错误，请检查音色/词语后重试",
                               retryable=False)
        raise MiniMaxError(f"MiniMax 接口错误 {code}：{msg}" if msg else
                           f"MiniMax 接口错误 {code}，请稍后重试")
    if http_code and http_code >= 400:  # HTTP 报错但业务码为 0，按 HTTP 分类
        if http_code == 429:
            raise QuotaError("接口限流或额度已用完，请稍后再试")
        if http_code in (401, 403):
            raise MiniMaxError("MiniMax 密钥无效或无权限，请管理员在管理页检查密钥",
                               retryable=False, fatal=True, kind="auth")
        raise MiniMaxError(f"MiniMax 接口 HTTP {http_code}，请稍后重试",
                           retryable=http_code >= 500)
    return resp


def _safe_int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def log_usage(user_id, kind, chars=0, calls=1, detail=""):
    # 用量统计是旁路：写失败（磁盘满/DB忙）绝不能把已成功的识别/合成打回去
    # 重调 MiniMax 再耗一遍额度。失败只记日志。
    try:
        with db() as c:
            c.execute("INSERT INTO usage_log(user_id,kind,chars,calls,detail,created_at) VALUES(?,?,?,?,?,?)",
                      (user_id, kind, _safe_int(chars), calls, detail, now()))
    except Exception:
        log.exception("log_usage failed kind=%s", kind)


def recognize_image(user_id, img_bytes, mime="image/jpeg"):
    b64 = base64.b64encode(img_bytes).decode()
    prompt = ("这是一张小学语文词语表照片。请逐字转录图中全部词语，按阅读顺序输出。"
              "词语之间以顿号分隔，换行处被拆开的词要合并成完整词语。"
              "只提取词语，忽略标题、页码、拼音标注和释义。"
              "不要纠正、不要增删、不要解释，只输出一个 JSON 数组，元素是词语字符串。")
    payload = {"model": VISION_MODEL, "reasoning_effort": "low",
               "max_completion_tokens": 8192,
               "messages": [{"role": "user", "content": [
                   {"type": "text", "text": prompt},
                   {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]}]}
    resp = _minimax_call("/v1/text/chatcompletion_v2", payload)
    usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
    log_usage(user_id, "vision", chars=_safe_int(usage.get("total_tokens")), detail=VISION_MODEL)
    try:
        content = resp["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise MiniMaxError("识别接口返回格式异常，请重试")
    if not isinstance(content, str):
        raise MiniMaxError("识别接口返回格式异常，请重试")
    m = re.search(r"\[.*\]", content, re.S)
    if not m:
        raise MiniMaxError("识别结果格式异常，未返回词语数组")
    try:
        raw_words = json.loads(m.group(0))
    except json.JSONDecodeError:
        raise MiniMaxError("识别结果格式异常，未返回词语数组")
    if not isinstance(raw_words, list) or any(not isinstance(w, str) for w in raw_words):
        # 半成品响应（对象/数字数组）不能 str() 后当词语塞进清单
        raise MiniMaxError("识别结果格式异常，未返回词语数组")
    # 识别结果是外部输入（照片里可藏字）：去控制字符/双向覆盖符，
    # 否则换行能伪造词语清单行、覆盖符能让清单显示与实际词序对不上
    words = [x for x in (_clean_text(w.strip(), 30) for w in raw_words) if x]
    if not words:
        raise MiniMaxError("未识别到词语，请重拍")
    if len(words) > 1000 or any(len(w) > 30 for w in words):
        raise MiniMaxError("识别结果异常（词语过多或过长），请重拍或分开拍")
    return words


PRON_FMT = "fmt2"  # 读音指令格式版本：fmt1 无空格拼接读错多音字（参差实测）


def pronunciation_tone(text, py_list):
    """MiniMax pronunciation_dict tone 串：音节间必须空格分隔，
    如「参差/(cen1) (ci1)」；无空格「(cen1)(ci1)」实测读错。"""
    nums = tone_numbers(py_list)
    return f"{text}/" + " ".join(f"({n})" for n in nums)


def synthesize(user_id, text, py_list, voice_id, speed, model=TTS_MODEL):
    payload = {"model": model, "text": text, "stream": False,
               "voice_setting": {"voice_id": voice_id, "speed": speed, "vol": 1, "pitch": 0},
               "audio_setting": {"sample_rate": 32000, "bitrate": 64000,
                                 "format": "mp3", "channel": 1}}
    if py_list and len(py_list) == len(text):
        payload["pronunciation_dict"] = {
            "tone": [pronunciation_tone(text, py_list)]}
    resp = _minimax_call("/v1/t2a_v2", payload, timeout=90)
    data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    audio_hex = data.get("audio")
    if not audio_hex or not isinstance(audio_hex, str):
        raise MiniMaxError("语音合成未返回音频")
    extra = resp.get("extra_info") if isinstance(resp.get("extra_info"), dict) else {}
    chars = _safe_int(extra.get("usage_characters"), len(text) * 2)
    try:
        audio = bytes.fromhex(audio_hex)
    except ValueError:
        raise MiniMaxError("语音合成返回的音频数据异常")
    if not _mp3_bytes_ok(audio):
        # 截断/垃圾音频绝不能进缓存毒化后续拼接（导出才爆且无从定位）
        raise MiniMaxError("语音合成返回的音频数据异常（不完整），请重试")
    log_usage(user_id, "tts", chars=chars, detail=model)
    return audio, chars


def _mp3_bytes_ok(data):
    return (len(data) >= 256 and (data[:3] == b"ID3"
            or (data[0] == 0xFF and data[1] & 0xE0 == 0xE0)))


def _mp3_file_ok(path):
    try:
        if path.stat().st_size < 256:
            return False
        with open(path, "rb") as f:
            head = f.read(3)
    except OSError:
        return False
    return head == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)


# MP3 帧头表（MPEG1/2/2.5 Layer III）：帧扫描判截断/损坏用。
_MP3_BITRATES = {
    3: [None, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, None],
    2: [None, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, None],
    0: [None, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, None],
}
_MP3_RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000],
              0: [11025, 12000, 8000]}


def _mp3_frames_ok(data):
    """逐帧走完整个 MP3：帧头合法、帧长不越界、最后一帧正好到文件尾
    （允许尾部 128 字节 ID3v1）。只查文件头会放过截断文件——拼接
    中途断电/磁盘满留下的半截导出，头是好的、播到一半就没了
    （审查修复第5轮）。ffprobe 单独也查不出截断：时长取自 Xing
    头，半截文件仍报完整时长，所以帧扫描与 ffprobe 要配合用。"""
    n = len(data)
    if n < 256:
        return False
    i = 0
    if data[:3] == b"ID3":
        if n < 10:
            return False
        size = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) \
            | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
        i = 10 + size + (10 if data[5] & 0x10 else 0)
    frames = 0
    while i + 4 <= n:
        if data[i:i + 3] == b"TAG" and i + 128 == n:
            break
        head = int.from_bytes(data[i:i + 4], "big")
        if head >> 21 != 0x7FF:
            return False
        ver, layer = (head >> 19) & 3, (head >> 17) & 3
        if ver == 1 or layer != 1:  # 只认 Layer III
            return False
        bri, sri, pad = (head >> 12) & 15, (head >> 10) & 3, (head >> 9) & 1
        if bri in (0, 15) or sri == 3:
            return False
        flen = (144 if ver == 3 else 72) * _MP3_BITRATES[ver][bri] * 1000 \
            // _MP3_RATES[ver][sri] + pad
        if flen < 4 or i + flen > n:
            return False
        i += flen
        frames += 1
    return frames > 0 and n - i in (0, 128)


# 导出文件校验结果缓存：键含 mtime+大小，文件一变自动失效。
# 列表页每条已生成听写都要对账，不缓存会反复读整段音频。
_export_ok_cache = {}
_export_ok_lock = threading.Lock()


def _export_file_ok(path):
    """导出文件可读 = 存在、大小够、逐帧完整（审查修复第5轮）。
    以前只查 exists：截断/损坏文件在列表里仍显示「已生成」，
    老师下载转发出去才发现播不了。"""
    try:
        st = path.stat()
    except OSError:
        return False
    if st.st_size < 1024:
        return False
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _export_ok_lock:
        hit = _export_ok_cache.get(key)
    if hit is not None:
        return hit
    try:
        ok = _mp3_frames_ok(path.read_bytes())
    except OSError:
        ok = False
    with _export_ok_lock:
        if len(_export_ok_cache) > 512:
            _export_ok_cache.clear()
        _export_ok_cache[key] = ok
    return ok


def _probe_export_ok(path):
    """拼接后落库前再用 ffprobe 验一遍（审查修复第5轮）：能解出
    mp3 音频流、时长为正，且文件大小与时长×码率对得上（截断文件
    ffprobe 时长取 Xing 头不缩水，大小对账才能发现）。ffprobe
    缺失时退回帧扫描，不因少个工具把拼接全打成失败。"""
    if not _export_file_ok(path):
        return False
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name,bit_rate:format=duration",
             "-of", "json", str(path)],
            capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return True  # ffprobe 不可用/超时：帧扫描已通过，不误杀
    if r.returncode != 0:
        return False
    try:
        info = json.loads(r.stdout or b"{}")
        stream = (info.get("streams") or [{}])[0]
        duration = float((info.get("format") or {}).get("duration") or 0)
        bit_rate = float(stream.get("bit_rate") or 0)
    except (ValueError, TypeError, IndexError):
        return False
    if stream.get("codec_name") != "mp3" or duration <= 0.1:
        return False
    if bit_rate > 0:
        expected = duration * bit_rate / 8
        size = path.stat().st_size
        # ID3/Xing 头让实际略大于理论值；截断则明显小于。留足余量
        # 只抓真截断，不误伤存量 32kbps 旧导出（按其自身码率对账）。
        if size < expected * 0.9 or size > expected * 1.2 + 16384:
            return False
    return True


def clip_key(text, py_list, voice_id, speed):
    # 带读音格式版本：fmt1 旧缓存是错读音合成的，换 key 后永不命中，
    # 已生成词经状态对账自动回待生成、重新合成；旧文件由片段淘汰回收。
    raw = json.dumps([PRON_FMT, text, py_list, voice_id, speed],
                     ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def clip_cache_valid(key):
    """片段缓存可用 = 文件在且是完整 MP3 且是当前 TTS 模型合成的。
    损坏/截断片段判无效，生成时自动重合成自愈，不等导出拼接才爆。"""
    if not key or not _mp3_file_ok(CLIP_DIR / f"{key}.mp3"):
        return False
    with db() as c:
        row = c.execute("SELECT model FROM clip_cache WHERE cache_key=?", (key,)).fetchone()
    return bool(row) and row["model"] == TTS_MODEL


def _touch_clip_cache(key):
    """缓存命中时刷新 clip_cache.created_at（片段淘汰的「最近使用」依据）。

    只在超过 1 天未刷新时才写库，避免每次生成都写；best effort，
    刷新失败只记日志、绝不能把已命中的片段打成失败。
    不 touch 文件 mtime：trim 文件名带片段 mtime 版本，动了会让
    全部 trim 失效重跑 ffmpeg。"""
    try:
        stale_before = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        with db() as c:
            # 先读后写：未过期只读不拿写锁，批量生成逐词命中不串行化
            row = c.execute("SELECT created_at FROM clip_cache WHERE cache_key=?",
                            (key,)).fetchone()
            if row and (not row["created_at"] or row["created_at"] < stale_before):
                c.execute("UPDATE clip_cache SET created_at=? WHERE cache_key=?",
                          (now(), key))
    except Exception:
        log.exception("clip cache touch failed key=%s", key)


def get_or_make_clip(user_id, text, py_list, voice_id, speed, force=False,
                     quota_event=None):
    key = clip_key(text, py_list, voice_id, speed)
    path = CLIP_DIR / f"{key}.mp3"
    if clip_cache_valid(key) and not force:
        _touch_clip_cache(key)
        return key, path, 0
    # 同一 cache_key 并发只合成一次：等锁后双检缓存，命中直接复用不调 MiniMax。
    # force（单个重新生成）也要串行，避免并发写同一文件互相覆盖。
    with _keyed_lock(f"clip:{key}"):
        if clip_cache_valid(key) and not force:
            _touch_clip_cache(key)
            return key, path, 0
        if quota_event is not None and quota_event.is_set():
            # 等锁期间同批已熔断（额度/鉴权/断网）：重复词的等待者不能
            # 逐个再打一遍接口耗额度/时间，直接按熔断结果返回。
            kind = getattr(quota_event, "kind", "quota")
            if kind == "quota":
                raise QuotaError(getattr(quota_event, "message", None) or "额度不足")
            raise MiniMaxError(getattr(quota_event, "message", None) or "接口调用失败",
                               retryable=False, fatal=True, kind=kind)
        with _synth_sem:
            # 排队等合成名额期间同批可能已熔断：再查一次，
            # 不能排完队又逐词打一遍已确认失败的接口。
            if quota_event is not None and quota_event.is_set():
                kind = getattr(quota_event, "kind", "quota")
                if kind == "quota":
                    raise QuotaError(getattr(quota_event, "message", None) or "额度不足")
                raise MiniMaxError(getattr(quota_event, "message", None) or "接口调用失败",
                                   retryable=False, fatal=True, kind=kind)
            audio, chars = synthesize(user_id, text, py_list, voice_id, speed)
        tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
        try:
            tmp.write_bytes(audio)
            tmp.replace(path)  # 原子替换，读端不会读到半个文件
        except BaseException:
            tmp.unlink(missing_ok=True)  # 磁盘满等失败不留半成品 tmp
            raise
        # 不删旧 trim：另一任务的导出拼接可能正引用它，删了拼接就报缺文件。
        # trim 文件名带片段版本（mtime+大小），新片段自动用新 trim，
        # 旧 trim 由启动清扫/片段淘汰回收。
        with db() as c:
            c.execute("INSERT OR REPLACE INTO clip_cache VALUES(?,?,?,?,?)",
                      (key, path.name, chars, now(), TTS_MODEL))
        return key, path, chars


# ---------- 账号 ----------
def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 120_000).hex()
    return f"{salt}${h}"


def check_pw(pw, stored):
    try:
        salt, _ = stored.split("$", 1)
        return hmac.compare_digest(hash_pw(pw, salt), stored)
    except Exception:
        return False


# 用户名不存在/已停用时也跑一遍同等耗时的验密，响应时间不泄露账号是否存在
_DUMMY_HASH = hash_pw("dummy-password-for-timing")


def _token_hash(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def _new_session(c, uid):
    """发会话令牌：明文只回给客户端，库里只存 SHA-256。

    顺手清理全部过期会话、每人最多保留 20 个会话（审查第4轮复查）：
    反复登录不能把 sessions 表无限刷大，旧设备会话自然淘汰。"""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    c.execute("DELETE FROM sessions WHERE created_at<?", (cutoff,))
    c.execute("DELETE FROM sessions WHERE user_id=? AND token NOT IN"
              " (SELECT token FROM sessions WHERE user_id=?"
              "  ORDER BY created_at DESC, rowid DESC LIMIT 19)", (uid, uid))
    token = secrets.token_urlsafe(32)
    c.execute("INSERT INTO sessions VALUES(?,?,?)", (_token_hash(token), uid, now()))
    return token


def _valid_username(username):
    # 只许 ASCII 字母/数字、中文与 ._-（审查第4轮复查）：全角字母、
    # 西里尔字母等形近字能冒充已有账号（ｏｗｎｅｒ 与 owner 并存），
    # isalnum() 会把它们全放行。存量账号登录按原名精确匹配，不受影响。
    def ok(ch):
        return (ch.isascii() and ch.isalnum()) or ch in "._-" \
            or "㐀" <= ch <= "䶿" or "一" <= ch <= "鿿" \
            or "豈" <= ch <= "﫿"
    return 2 <= len(username) <= 32 and all(ok(ch) for ch in username)


def _username_taken(c, username):
    # 大小写不敏感 + NFKC 归一防冒充（Admin/admin、全角变体并存会让
    # 老师认错账号）；存量变体账号登录仍按原名精确匹配，不受影响
    key = unicodedata.normalize("NFKC", username).lower()
    return any(unicodedata.normalize("NFKC", r["username"] or "").lower() == key
               for r in c.execute("SELECT username FROM users"))


def _clean_display(s, default=""):
    return _clean_text(str(s or "").strip(), 32) or default


def _check_new_password(pw, minimum):
    if len(pw) < minimum:
        raise HTTPException(400, f"密码至少 {minimum} 位")
    if len(pw) > 128:
        raise HTTPException(400, "密码太长了（最多 128 位）")


def current_user(authorization, token_q=None):
    # 文件类接口（img/audio/a 标签）无法带 Authorization 头，允许 ?token=
    if token_q:
        token = token_q
    elif authorization and authorization.startswith("Bearer "):
        token = authorization[7:]
    else:
        raise HTTPException(401, "请先登录")
    th = _token_hash(token)
    with db() as c:
        row = c.execute("SELECT u.*, s.created_at AS session_at FROM sessions s"
                        " JOIN users u ON u.id=s.user_id"
                        " WHERE s.token=? AND u.active=1 AND u.active=1", (th,)).fetchone()
        if row:
            try:
                age = datetime.now(timezone.utc) - datetime.fromisoformat(row["session_at"])
            except Exception:
                age = timedelta(days=999)
            if age > timedelta(days=30):  # 会话 30 天过期，token 泄露影响有界
                c.execute("DELETE FROM sessions WHERE token=?", (th,))
                row = None
    if not row:
        raise HTTPException(401, "登录已失效，请重新登录")
    user = dict(row)
    user.pop("session_at", None)
    user.pop("pass_hash", None)  # 密码哈希不进业务层，防将来误回前端
    return user


def require_admin(user):
    if user["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")
    return user


def _client_ip(request):
    """真实客户端 IP（审查修复第4轮）：只信任可信反代 peer 转发的
    X-Forwarded-For。部署口径是 Caddy 同机反代到 127.0.0.1:8000
    （deploy/Caddyfile.example），peer 为回环时 XFF 最后一项是 Caddy
    追加的真实客户端 IP——取最后一项，客户端自己伪造的前缀不算数；
    peer 不是可信反代（直连后端）时完全忽略 XFF，用 peer 本身，
    伪造 XFF 轮换绕不过 IP 限流。Docker 部署 peer 是网桥网关，
    需用 TRUSTED_PROXY_CIDRS 把网桥网段加为可信（见 README）。"""
    peer = ""
    if request is not None and getattr(request, "client", None):
        peer = request.client.host or ""
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer or "unknown"
    if getattr(peer_ip, "ipv4_mapped", None):
        peer_ip = peer_ip.ipv4_mapped
    if any(peer_ip in net for net in _TRUSTED_PROXY_NETS):
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            last = xff.split(",")[-1].strip()
            try:
                addr = ipaddress.ip_address(last)
                if getattr(addr, "ipv4_mapped", None):
                    addr = addr.ipv4_mapped
                return str(addr)
            except ValueError:
                pass  # XFF 最后一项不是合法 IP：不信，退回 peer
    return str(peer_ip)


# 登录限流（审查修复第4轮）：原先只按用户名 10 次/10 分钟，攻击者
# 轮换用户名逐个走 dummy 验密占 PBKDF2 CPU，还能故意把老师账号锁死。
# 现在三层：① IP+账号组合 10 次/10 分钟（别人猜错不锁老师本人 IP）；
# ② 单 IP 总失败 60 次/10 分钟（轮换用户名刷验密被封顶，学校 NAT
# 多位老师共用出口 IP 时正常输错几次不受影响）；③ 全局验密并发上限
# 4（PBKDF2 同时最多跑 4 个，分布式轮换也占不满 CPU，正常登录排队
# 最多等 3 秒）。改密码与登录共用同一套桶与信号量，口径一致。
_login_fails = {}  # ("acct",ip,username)/("ip",ip) -> [失败时间戳]
_login_fails_lock = threading.Lock()
_LOGIN_WINDOW = 600
_LOGIN_ACCT_LIMIT = 10
_LOGIN_IP_LIMIT = 60
_verify_sem = threading.BoundedSemaphore(4)


def _prune_login_fails():
    """限流表封顶（审查第4轮复查，调用方须持 _login_fails_lock）：
    轮换随机用户名/IP 刷表时先清过期条目，仍超 5000 条则淘汰最久
    未失败的，进程内存有界；近期被猜的条目保留，限流不被刷表冲掉。"""
    if len(_login_fails) <= 1000:
        return
    cutoff = time.time() - _LOGIN_WINDOW
    for k in [k for k, v in _login_fails.items()
              if not any(t > cutoff for t in v)]:
        _login_fails.pop(k, None)
    if len(_login_fails) > 5000:
        keep = sorted(_login_fails,
                      key=lambda k: max(_login_fails[k] or [0]))[-4000:]
        for k in [k for k in _login_fails if k not in set(keep)]:
            _login_fails.pop(k, None)


def _reserve_login(ip, username, detail):
    """先预占失败名额再验密码：并行爆破时每个在途尝试都计数，
    不能靠 check_pw 的耗时窗口绕过上限。返回预占时间戳。"""
    reserve = time.time()
    acct_key, ip_key = ("acct", ip, username), ("ip", ip)
    with _login_fails_lock:
        _prune_login_fails()
        acct = [t for t in _login_fails.get(acct_key, [])
                if reserve - t < _LOGIN_WINDOW]
        ip_recent = [t for t in _login_fails.get(ip_key, [])
                     if reserve - t < _LOGIN_WINDOW]
        if len(acct) >= _LOGIN_ACCT_LIMIT or len(ip_recent) >= _LOGIN_IP_LIMIT:
            _login_fails[acct_key], _login_fails[ip_key] = acct, ip_recent
            raise HTTPException(429, detail)
        acct.append(reserve)
        ip_recent.append(reserve)
        _login_fails[acct_key], _login_fails[ip_key] = acct, ip_recent
    return reserve


def _settle_login(ip, username, reserve, outcome):
    """预占结算：fail=计数保留（并发成功清零抹掉的补回）；
    release=本次不算失败，只撤预占；success=本 IP+账号清零，
    IP 总账只撤本次预占（同 IP 其他失败不清，防借成功洗限流）。"""
    acct_key, ip_key = ("acct", ip, username), ("ip", ip)
    now_ts = time.time()
    with _login_fails_lock:
        for key in (acct_key, ip_key):
            recent = [t for t in _login_fails.get(key, [])
                      if now_ts - t < _LOGIN_WINDOW]
            if outcome == "fail":
                if reserve not in recent:
                    recent.append(reserve)
            elif reserve in recent:
                recent.remove(reserve)
            if recent:
                _login_fails[key] = recent
            else:
                _login_fails.pop(key, None)
        if outcome == "success":
            _login_fails.pop(acct_key, None)


class LoginIn(BaseModel):
    username: str
    password: str


def _users_empty():
    with db() as c:
        return c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"] == 0


@app.get("/api/setup/status")
def setup_status():
    """前端据此决定显示「首次设置」页还是登录页。"""
    return {"need_setup": _users_empty(),
            "setup_token_required": bool(SETUP_TOKEN)}


class SetupIn(BaseModel):
    username: str
    password: str
    display_name: str = "管理员"
    setup_token: str = ""


@app.post("/api/setup")
def setup(body: SetupIn):
    """仅 users 表为空时可用：创建第一个管理员，创建后立即失效。

    设了 SETUP_TOKEN 环境变量时必须带对一次性令牌（公网新部署防
    抢先注册）；不设沿用旧口径，现有部署已建号、入口本就失效。
    先查空表与令牌再做耗时哈希：已建号后未授权反复打本接口
    不能再白占 PBKDF2 CPU。"""
    if not _users_empty():
        raise HTTPException(409, "已完成首次设置，不能重复创建管理员")
    if SETUP_TOKEN and not hmac.compare_digest(
            (body.setup_token or "").encode(), SETUP_TOKEN.encode()):
        raise HTTPException(403, "首次设置令牌不对，请向管理员确认")
    username = body.username.strip()
    if not _valid_username(username):
        raise HTTPException(400, "用户名需 2–32 位，只能用字母、数字、中文和 ._-")
    _check_new_password(body.password, 8)
    display = _clean_display(body.display_name, "管理员")
    if not _verify_sem.acquire(timeout=3):
        raise HTTPException(429, "系统正忙，请稍等几秒再试")
    try:
        pw_hash = hash_pw(body.password)  # 耗时哈希不占锁/写事务
    finally:
        _verify_sem.release()
    with _lock, db() as c:  # 锁内复查，防止并发重复初始化
        if c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"] > 0:
            raise HTTPException(409, "已完成首次设置，不能重复创建管理员")
        cur = c.execute(
            "INSERT INTO users(username,pass_hash,role,display_name,created_at)"
            " VALUES(?,?,?,?,?)",
            (username, pw_hash, "admin", display, now()))
        uid = cur.lastrowid
        token = _new_session(c, uid)
    log_event("setup_admin_created", {"id": uid, "username": username})
    return {"token": token, "user": {"id": uid, "username": username,
            "role": "admin", "display_name": display}}


@app.post("/api/login")
def login(body: LoginIn, request: Request):
    # 超长输入直接按凭据错误处理：不进限流表（防巨型 key 撑内存）、不做哈希
    if len(body.username) > 128 or len(body.password) > 1024:
        raise HTTPException(401, "账号或密码不对")
    ip = _client_ip(request)
    reserve = _reserve_login(ip, body.username,
                             "登录失败次数太多，请 10 分钟后再试")
    if not _verify_sem.acquire(timeout=3):
        _settle_login(ip, body.username, reserve, "release")
        raise HTTPException(429, "登录的人有点多，请稍等几秒再试")
    try:
        with db() as c:
            row = c.execute("SELECT * FROM users WHERE username=? AND active=1",
                            (body.username,)).fetchone()
        # 账号不存在/已停用也跑 dummy 验密，耗时与密码错误一致，不可枚举账号
        pw_ok = check_pw(body.password, row["pass_hash"] if row else _DUMMY_HASH)
    finally:
        _verify_sem.release()
    if not row or not pw_ok:
        _settle_login(ip, body.username, reserve, "fail")
        log_event("login_failed", level=logging.WARNING, username=body.username)
        raise HTTPException(401, "账号或密码不对")
    with db() as c:
        # 与改密码/停用串行：验密码期间密码已被重置或账号被停用时，
        # 不能再凭旧密码拿到新会话（重置删会话会被迟到登录绕过）。
        c.execute("BEGIN IMMEDIATE")
        fresh = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
        if not fresh or not fresh["active"] or fresh["pass_hash"] != row["pass_hash"]:
            _settle_login(ip, body.username, reserve, "fail")
            log_event("login_failed", level=logging.WARNING, username=body.username)
            raise HTTPException(401, "账号或密码不对")
        token = _new_session(c, row["id"])
        row = fresh
    _settle_login(ip, body.username, reserve, "success")
    log_event("login_ok", {"id": row["id"], "username": row["username"]})
    return {"token": token, "user": {"id": row["id"], "username": row["username"],
            "role": row["role"], "display_name": row["display_name"]}}


@app.post("/api/logout")
def logout(authorization: str = Header(None)):
    if authorization and authorization.startswith("Bearer "):
        with db() as c:
            c.execute("DELETE FROM sessions WHERE token=?",
                      (_token_hash(authorization[7:]),))
    return {"ok": True}


class PasswordIn(BaseModel):
    old_password: str
    new_password: str


@app.post("/api/me/password")
def change_password(body: PasswordIn, request: Request,
                    authorization: str = Header(None)):
    """登录用户自助改自己的密码（老师/管理员都可用）。

    原密码错误计入与登录共用的 IP+账号/IP 总量限流与验密并发上限
    （审查修复第4轮，口径与登录一致）：被盗会话也不能拿这个接口
    无限猜原密码，别人猜错也不会把老师本人 IP 的登录锁死。
    改后踢其他设备会话、只保留当前会话。
    """
    user = current_user(authorization)
    ip = _client_ip(request)
    reserve = _reserve_login(ip, user["username"],
                             "原密码错误次数太多，请 10 分钟后再试")
    if not _verify_sem.acquire(timeout=3):
        _settle_login(ip, user["username"], reserve, "release")
        raise HTTPException(429, "系统正忙，请稍等几秒再试")
    try:
        with db() as c:
            stored = c.execute("SELECT pass_hash FROM users WHERE id=?",
                               (user["id"],)).fetchone()
        pw_ok = bool(stored and len(body.old_password) <= 1024
                     and check_pw(body.old_password, stored["pass_hash"]))
    finally:
        _verify_sem.release()
    if not pw_ok:
        _settle_login(ip, user["username"], reserve, "fail")
        log_event("password_change_failed", user, level=logging.WARNING)
        raise HTTPException(400, "原密码不对，请重新输入")
    # 原密码验对后释放预占，新密码格式不对不算猜测失败
    _settle_login(ip, user["username"], reserve, "release")
    if body.new_password == body.old_password:
        raise HTTPException(400, "新密码不能和原密码相同")
    _check_new_password(body.new_password, 6)
    if not _verify_sem.acquire(timeout=3):
        raise HTTPException(429, "系统正忙，请稍等几秒再试")
    try:
        new_hash = hash_pw(body.new_password)  # 耗时哈希不占 DB 写锁
    finally:
        _verify_sem.release()
    with db() as c:
        # 与登录/管理员重置串行：期间密码已变则原密码校验作废
        c.execute("BEGIN IMMEDIATE")
        fresh = c.execute("SELECT pass_hash FROM users WHERE id=?",
                          (user["id"],)).fetchone()
        if not fresh or fresh["pass_hash"] != stored["pass_hash"]:
            raise HTTPException(400, "密码已被修改，请重新登录后再改")
        c.execute("UPDATE users SET pass_hash=? WHERE id=?", (new_hash, user["id"]))
        # 改密码后其他设备会话失效，只保留当前这个
        cur = _token_hash(authorization[7:]) if authorization \
            and authorization.startswith("Bearer ") else ""
        c.execute("DELETE FROM sessions WHERE user_id=? AND token<>?", (user["id"], cur))
    _settle_login(ip, user["username"], reserve, "success")
    log_event("password_changed", user)
    return {"ok": True}


class UserIn(BaseModel):
    username: str
    password: str
    display_name: str = ""
    role: str = "teacher"


@app.get("/api/admin/users")
def admin_users(authorization: str = Header(None)):
    require_admin(current_user(authorization))
    with db() as c:
        rows = c.execute("SELECT id,username,role,display_name,active,created_at FROM users").fetchall()
    return [dict(r) for r in rows]


@app.post("/api/admin/users")
def admin_create_user(body: UserIn, authorization: str = Header(None)):
    admin = require_admin(current_user(authorization))
    username = body.username.strip()
    if not _valid_username(username):
        raise HTTPException(400, "用户名需 2–32 位，只能用字母、数字、中文和 ._-")
    _check_new_password(body.password, 6)
    if body.role not in ("teacher", "admin"):
        raise HTTPException(400, "角色只能是 teacher 或 admin")
    pw_hash = hash_pw(body.password)  # 耗时哈希不占 DB 写锁（审查第3轮）
    try:
        with db() as c:
            c.execute("BEGIN IMMEDIATE")  # 大小写不敏感查重与插入串行
            if _username_taken(c, username):
                raise HTTPException(400, "用户名已存在（大小写不同也算同一个）")
            cur = c.execute(
                "INSERT INTO users(username,pass_hash,role,display_name,created_at) VALUES(?,?,?,?,?)",
                (username, pw_hash, body.role,
                 _clean_display(body.display_name), now()))
            uid = cur.lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(400, "用户名已存在")
    log_event("user_created", admin, target_id=uid, target_username=username, role=body.role)
    return {"id": uid}


class UserPatch(BaseModel):
    active: int | None = None
    password: str | None = None
    display_name: str | None = None


@app.patch("/api/admin/users/{uid}")
def admin_patch_user(uid: int, body: UserPatch, authorization: str = Header(None)):
    admin = require_admin(current_user(authorization))
    if body.password:
        _check_new_password(body.password, 6)
    new_hash = hash_pw(body.password) if body.password else None
    with db() as c:
        # BEGIN IMMEDIATE 串行化「最后一个管理员」检查与停用/重置：
        # 两位管理员同时停用对方不能把启用管理员清零，
        # 重置删会话与迟到登录建会话也不能交错。
        c.execute("BEGIN IMMEDIATE")
        target = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not target:
            raise HTTPException(404, "账号不存在")
        if body.active is not None:
            if body.active not in (0, 1):
                raise HTTPException(400, "active 只能是 0 或 1")
            if not body.active and uid == admin["id"]:
                raise HTTPException(400, "不能停用自己的管理员账号")
            if not body.active and target["role"] == "admin":
                n = c.execute("SELECT COUNT(*) n FROM users WHERE role='admin' AND active=1"
                              ).fetchone()["n"]
                if n <= 1:
                    raise HTTPException(400, "这是最后一个启用的管理员，不能停用")
            c.execute("UPDATE users SET active=? WHERE id=?", (body.active, uid))
            if not body.active:
                # 停用即注销全部会话：重新启用后旧令牌不能复活，
                # 必须用密码重新登录
                c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        if body.password:
            c.execute("UPDATE users SET pass_hash=? WHERE id=?", (new_hash, uid))
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        if body.display_name is not None:
            c.execute("UPDATE users SET display_name=? WHERE id=?",
                      (_clean_display(body.display_name), uid))
    log_event("user_patched", admin, target_id=uid,
              active=body.active, password_reset=bool(body.password))
    return {"ok": True}


@app.get("/api/teachers")
def teachers(authorization: str = Header(None)):
    current_user(authorization)
    with db() as c:
        rows = c.execute("SELECT id,username,display_name FROM users"
                         " WHERE active=1 AND role='teacher'").fetchall()
    return [dict(r) for r in rows]


# ---------- 用量 ----------
def usage_summary(user_id=None, conn=None):
    today = (datetime.now(timezone.utc) + timedelta(hours=8)).date()  # 按 Asia/Shanghai
    out = {}
    # 同一读快照内算 today/week/month，并发写入不能让三档口径互相矛盾
    c = conn or db()
    try:
        if conn is None:
            c.execute("BEGIN")
        for name, days in (("today", 0), ("week", 6), ("month", 29)):
            # 上海日期界换算成 UTC 时刻界直接比 created_at（审查修复
            # 第4轮）：date(created_at,...) 对每行算函数走不了索引，
            # 用量表大了整表扫；created_at 是 UTC ISO 字符串可字典序比。
            since_day = today - timedelta(days=days)
            since = (datetime(since_day.year, since_day.month, since_day.day,
                              tzinfo=timezone.utc) - timedelta(hours=8)).isoformat()
            q = ("SELECT kind, COALESCE(SUM(chars),0) chars, COALESCE(SUM(calls),0) calls"
                 " FROM usage_log WHERE created_at>=?")
            args = [since]
            if user_id:
                q += " AND user_id=?"
                args.append(user_id)
            rows = c.execute(q + " GROUP BY kind", args).fetchall()
            out[name] = {r["kind"]: {"chars": r["chars"], "calls": r["calls"]} for r in rows}
    finally:
        if conn is None:
            try:
                c.rollback()
            finally:
                c.close()  # rollback 抛错也不能跳过 close（审查第1轮）
    out["limits"] = {"daily_chars": DAILY_CHAR_LIMIT, "weekly_chars": WEEKLY_CHAR_LIMIT}
    return out


@app.get("/api/usage")
def my_usage(authorization: str = Header(None)):
    user = current_user(authorization)
    return usage_summary(None if user["role"] == "admin" else user["id"])


@app.get("/api/admin/usage")
def admin_usage(authorization: str = Header(None)):
    require_admin(current_user(authorization))
    with db() as c:
        c.execute("BEGIN")  # summary 与 by_user 同一快照
        today = (datetime.now(timezone.utc) + timedelta(hours=8)).date()
        since_day = today - timedelta(days=29)
        since = (datetime(since_day.year, since_day.month, since_day.day,
                          tzinfo=timezone.utc) - timedelta(hours=8)).isoformat()
        rows = c.execute(
            "SELECT u.username, l.kind, SUM(l.chars) chars, SUM(l.calls) calls FROM usage_log l"
            " LEFT JOIN users u ON u.id=l.user_id"
            " WHERE l.created_at>=?"
            " GROUP BY u.username,l.kind", (since,)).fetchall()
        return {"summary": usage_summary(conn=c), "by_user": [dict(r) for r in rows]}


# ---------- 管理员：MiniMax key（页面填写，加密存储） ----------
class MinimaxKeyIn(BaseModel):
    api_key: str


@app.get("/api/admin/minimax-key")
def admin_minimax_key_status(authorization: str = Header(None)):
    require_admin(current_user(authorization))
    return minimax_key_status()


@app.post("/api/admin/minimax-key")
def admin_minimax_key_save(body: MinimaxKeyIn, authorization: str = Header(None)):
    user = require_admin(current_user(authorization))
    # 保存/清除/测试互斥（审查第3轮）：测试途中换 key 会让结果对不上号
    with op_guard("admin-minimax-key", "MiniMax key 保存/测试"):
        key = body.api_key.strip()
        if not key:
            raise HTTPException(400, "key 不能为空")
        if len(key) < 10 or len(key) > 512 or any(ch.isspace() for ch in key):
            raise HTTPException(400, "key 格式不对：长度应在 10–512 之间且不能含空格，请完整粘贴")
        encrypted = _get_fernet().encrypt(key.encode()).decode()
        with db() as c:
            c.execute(
                "INSERT INTO settings(key,value,updated_at,updated_by) VALUES(?,?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                " updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (SETTING_MINIMAX_KEY, encrypted, now(), user["id"]))
        log_event("minimax_key_saved", user)
        return minimax_key_status()


@app.delete("/api/admin/minimax-key")
def admin_minimax_key_clear(authorization: str = Header(None)):
    admin = require_admin(current_user(authorization))
    # 保存/清除/测试互斥（审查第3轮）：测试途中换 key 会让结果对不上号
    with op_guard("admin-minimax-key", "MiniMax key 保存/测试"):
        with db() as c:
            c.execute("DELETE FROM settings WHERE key=?", (SETTING_MINIMAX_KEY,))
        log_event("minimax_key_cleared", admin)
        return minimax_key_status()


@app.post("/api/admin/minimax-key/test")
def admin_minimax_key_test(authorization: str = Header(None)):
    """用当前生效 key 调音色列表接口验证连通性（不产生合成用量）。"""
    user = require_admin(current_user(authorization))
    # 保存/清除/测试互斥（审查第3轮）：测试途中换 key 会让结果对不上号
    with op_guard("admin-minimax-key", "MiniMax key 保存/测试"):
        _key, source, broken = effective_minimax_key()
        if broken:
            return {"ok": False, "source": "page",
                    "message": "页面保存的 key 无法解密（主密钥文件可能丢失），请重新填写"}
        try:
            resp = _minimax_call("/v1/get_voice", {"voice_type": "system"}, timeout=60)
        except QuotaError:
            log_event("minimax_key_test_quota", user, level=logging.WARNING, source=source)
            return {"ok": False, "source": source,
                    "message": "key 有效，但模型额度已用完（日/周额度），请等额度恢复"}
        except Exception as e:
            log_event("minimax_key_test_failed", user, level=logging.WARNING,
                      source=source, error_type=type(e).__name__)
            return {"ok": False, "source": source, "message": f"连接失败：{e}"}
        log_usage(user["id"], "voices_test", chars=0)
        log_event("minimax_key_test_ok", user, source=source)
        sv = resp.get("system_voice")
        n = len(sv) if isinstance(sv, list) else 0
        src = {"env": "环境变量", "page": "页面填写", "none": "本地代理"}.get(source, source)
        return {"ok": True, "source": source,
                "message": f"连接成功（key 来源：{src}），共 {n} 个系统音色可用"}


def _log_token():
    with db() as c:
        row = c.execute("SELECT value FROM settings WHERE key='log_token'").fetchone()
    return row["value"] if row else None


@app.get("/api/admin/logs/token")
def admin_log_token(authorization: str = Header(None)):
    """管理员查看日志令牌（管理页拼完整链接给可乐调用）。"""
    require_admin(current_user(authorization))
    return {"token": _log_token()}


@app.post("/api/admin/logs/token/regenerate")
def admin_log_token_regenerate(authorization: str = Header(None)):
    admin = require_admin(current_user(authorization))
    # 并发重新生成只认一份（审查第3轮）：否则先返回的令牌立即失效
    with op_guard("admin-log-token", "日志令牌重新生成"):
        token = secrets.token_urlsafe(32)
        with db() as c:
            c.execute("INSERT INTO settings(key,value,updated_at,updated_by) VALUES('log_token',?,?,?)"
                      " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                      " updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                      (token, now(), admin["id"]))
        log_event("log_token_regenerated", admin)  # 只记动作，绝不记令牌值
        return {"token": token}


@app.get("/api/admin/logs")
def admin_logs(lines: int = 200, level: str = "", token: str = "",
               authorization: str = Header(None)):
    """读取最近日志（固定文件，不接受路径参数防穿越）。

    鉴权二选一：管理员登录，或 ?token=<日志令牌>（方便可乐直接调用）。
    无令牌无登录 401；老师登录访问 403；令牌错误 401。
    """
    if token:
        expected = _log_token()
        if not expected or not hmac.compare_digest(
                token.encode(), expected.encode()):
            raise HTTPException(401, "日志令牌不对")
    elif authorization:
        require_admin(current_user(authorization))
    else:
        raise HTTPException(401, "请先登录，或使用日志令牌链接")
    lines = max(1, min(1000, lines))
    level = level.upper().strip()
    if level and level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
        raise HTTPException(400, "level 只能是 DEBUG/INFO/WARNING/ERROR/CRITICAL")
    # 含滚动备份：app.log.3..1 + app.log，按时间顺序拼接后取尾部
    chunks = []
    for suffix in (".3", ".2", ".1", ""):
        f = LOG_FILE.with_name(LOG_FILE.name + suffix)
        if f.exists():
            # 只读尾部 4MB，避免日志大时整文件读入
            with open(f, "rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - 4 * 1024 * 1024))
                chunks.append(fh.read().decode("utf-8", errors="replace"))
    all_lines = "".join(chunks).splitlines()
    if level:
        # 堆栈续行没有级别标记：保留匹配行及其后续续行
        kept, keep = [], False
        for line in all_lines:
            m = re.match(r"^\d{4}-\d{2}-\d{2} .*? (DEBUG|INFO|WARNING|ERROR|CRITICAL) ", line)
            if m:
                keep = m.group(1) == level
            if keep:
                kept.append(line)
        all_lines = kept
    return {"lines": all_lines[-lines:], "total": len(all_lines)}


# ---------- 任务 ----------
def task_visible(user, task):
    if user["role"] == "admin" or task["owner_id"] == user["id"]:
        return True
    if task["visibility"] == "all":
        return True
    if task["visibility"] == "specified":
        return user["id"] in json.loads(task["shared_with"] or "[]")
    return False


def _visible_tasks_sql(user, alias="tasks"):
    """可见任务 SQL 条件（审查修复第4轮）：原先列表/片段鉴权把全部
    任务拉进内存逐条判可见，历史多了整表扫。条件与 task_visible
    等价：管理员全部；本人；visibility=all；specified 且共享名单
    含本人（json_each 展开，名单损坏时 json_valid 兜底不报错）。"""
    if user["role"] == "admin":
        return "1=1", []
    return (f"({alias}.owner_id=? OR {alias}.visibility='all'"
            f" OR ({alias}.visibility='specified'"
            f" AND json_valid({alias}.shared_with)"
            f" AND EXISTS (SELECT 1 FROM json_each({alias}.shared_with)"
            f" WHERE value=?)))",
            [user["id"], user["id"]])


def get_task(user, tid, write=False):
    with db() as c:
        row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not row or not task_visible(user, dict(row)):
        raise HTTPException(404, "听写不存在")
    task = dict(row)
    if write and task["owner_id"] != user["id"] and user["role"] != "admin":
        raise HTTPException(403, "共享的听写只读，请复制一份再修改")
    return task


def task_dict(task, user, conn=None):
    d = dict(task)
    d["settings"] = clean_settings(json.loads(task["settings"] or "{}"))
    d["mine"] = task["owner_id"] == user["id"]
    # 共享名单只给主人/管理员（审查第4轮复查）：被共享的老师只需知道
    # 自己能看，不能顺名单+老师列表摸清还分享给了谁
    d["shared_with"] = json.loads(task["shared_with"] or "[]") \
        if d["mine"] or user["role"] == "admin" else []
    c = conn or db()
    try:
        d["word_count"] = c.execute(
            "SELECT COUNT(*) n FROM words WHERE task_id=? AND selected=1", (task["id"],)).fetchone()["n"]
        d["owner_name"] = (c.execute("SELECT display_name,username FROM users WHERE id=?",
                           (task["owner_id"],)).fetchone() or {})
        if d["owner_name"]:
            d["owner_name"] = d["owner_name"]["display_name"] or d["owner_name"]["username"]
        files = [r["filename"] for r in c.execute(
            "SELECT filename FROM exports WHERE task_id=?", (task["id"],))]
        if d.get("status") == "exported":
            # 有效状态对账：导出文件被清理/丢失后不能再显示「已导出」；
            # 选中词片段失效（缓存换代/模型变更/文件丢失/参数已变）时
            # 同样回草稿呈现——旧导出文件保留并由前端提示「上次拼接」，
            # 不能词待生成、任务却已生成。只降级不升级：库里 draft 的
            # 任务重新生成词语后仍须重新拼接才恢复 exported。
            # 损坏/截断与丢失同等对待：回草稿呈现「待重新拼接」，
            # 列表不能假装已生成（审查修复第5轮）
            if not files or any(not _export_file_ok(EXPORT_DIR / f)
                                for f in files):
                d["status"] = "draft"
            else:
                sel = [dict(r) for r in c.execute(
                    "SELECT text,pinyin,status,clip_key FROM words"
                    " WHERE task_id=? AND selected=1", (task["id"],))]
                st = d["settings"]
                expected = []
                valid = bool(sel)
                for w in sel:
                    try:
                        py = json.loads(w["pinyin"] or "[]")
                    except (json.JSONDecodeError, TypeError):
                        py = None
                    key = clip_key(w["text"], py, st["voice_id"], st["speed"])
                    expected.append(key)
                    if w["status"] != "done" or w["clip_key"] != key:
                        valid = False
                if valid:
                    models = {r["cache_key"]: r["model"] for r in c.execute(
                        "SELECT cache_key,model FROM clip_cache"
                        " WHERE cache_key IN (%s)"
                        % ",".join("?" * len(expected)), tuple(expected))}
                    valid = all(models.get(k) == TTS_MODEL
                                and _mp3_file_ok(CLIP_DIR / f"{k}.mp3")
                                for k in expected)
                if not valid:
                    d["status"] = "draft"
        # 有旧导出记录但有效状态不是已生成：前端单独标「待重新拼接」，
        # 不能和从未拼接过的真草稿混在一起让老师误以为点完成就好了。
        d["has_stale_export"] = d.get("status") != "exported" and bool(files)
    finally:
        if conn is None:
            c.close()
    return d


def _task_state_fields(c, task, user):
    """轻量响应（改词/单字重新生成）附带任务有效状态（审查修复第2轮）：
    前端据此立即同步「已生成/待重新拼接」，不再靠 400ms 防抖估算请求
    回填状态——估算失败或竞态时旧「已生成」会留下来误导老师点完成。"""
    d = task_dict(task, user, conn=c)
    return {"task_status": d["status"],
            "has_stale_export": d["has_stale_export"]}


def _task_or_404(c, tid):
    """锁内重读任务：等待互斥锁期间任务可能已被另一台设备删除，
    必须报 404，不能 dict(None) 崩成 500 或对已删任务继续写。"""
    row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not row:
        raise HTTPException(404, "听写不存在（可能已被删除，请刷新）")
    return dict(row)


def task_settings(task):
    return clean_settings(json.loads(task["settings"] or "{}"))


def touch_expire(c, tid):
    """文件有活动就顺延过期时间，避免刚导出的文件被 30 天清理删掉。"""
    expire = (datetime.now(timezone.utc) + timedelta(days=RETENTION_DAYS)).isoformat()
    c.execute("UPDATE tasks SET files_expire_at=? WHERE id=?", (expire, tid))


def mark_draft(c, tid):
    """内容/节奏改动后旧导出不再代表当前清单，任务回到草稿状态。
    编辑本身是活动：顺延过期，避免老师刚复活旧任务改词，
    过期清理就把照片/导出删掉、词打回待生成。"""
    c.execute("UPDATE tasks SET status='draft',updated_at=? WHERE id=?", (now(), tid))
    touch_expire(c, tid)


class TaskIn(BaseModel):
    title: str = ""


# 每位老师任务上限（审查修复第4轮评估）：只防脚本刷库，定在远高于
# 真实使用量（每天一次听写也要 27 年才到），不误伤老师历史；
# 列表性能靠 SQL 过滤+分页+索引，不靠删历史或卡正常新建。
MAX_TASKS_PER_USER = 10000


@app.post("/api/tasks")
def create_task(body: TaskIn, authorization: str = Header(None)):
    user = current_user(authorization)
    title = _clean_text((body.title or "").strip(), 100) or f"{_today_cn().month}月{_today_cn().day}日听写"
    expire = (datetime.now(timezone.utc) + timedelta(days=RETENTION_DAYS)).isoformat()
    # 同一老师同标题并发新建只建一份（审查第3轮）：前端锁只防本标签页，
    # 双设备/双标签连点会建出一串同名听写；顺序再建同名不受影响。
    with op_guard(f"create-task:{user['id']}:{title}", "新建听写"), db() as c:
        c.execute("BEGIN IMMEDIATE")  # 与并发改设置串行，沿用设置取最新一份
        if c.execute("SELECT COUNT(*) n FROM tasks WHERE owner_id=?",
                     (user["id"],)).fetchone()["n"] >= MAX_TASKS_PER_USER:
            raise HTTPException(400, "听写数量太多了，请先删除一些旧听写")
        row = c.execute("SELECT settings FROM user_settings WHERE user_id=?",
                        (user["id"],)).fetchone()
        try:
            settings = clean_settings(json.loads(row["settings"] or "{}")) if row else dict(DEFAULT_SETTINGS)
        except json.JSONDecodeError:
            settings = dict(DEFAULT_SETTINGS)
        cur = c.execute(
            "INSERT INTO tasks(owner_id,title,settings,created_at,updated_at,files_expire_at)"
            " VALUES(?,?,?,?,?,?)",
            (user["id"], title,
             json.dumps(settings, ensure_ascii=False), now(), now(), expire))
        tid = cur.lastrowid
    log_event("task_created", user, task_id=tid)
    return task_dict(get_task(user, tid), user)


_last_cleanup = [0.0]


@app.get("/api/tasks")
def list_tasks(q: str = "", limit: int = 200, offset: int = 0,
               authorization: str = Header(None)):
    """任务列表：可见范围与标题搜索在 SQL 里过滤、分页回传
    （审查修复第4轮）。默认 limit=200/offset=0 与旧前端完全兼容
    （仍回数组）；更早的听写用搜索或 offset 翻页，不再整表拉回
    内存逐条判可见。limit 钳 1–200、offset 钳 0–100000，越界不 500。"""
    user = current_user(authorization)
    if time.time() - _last_cleanup[0] > 6 * 3600:  # 不只靠重启，定期机会性清理过期文件
        _last_cleanup[0] = time.time()
        try:
            cleanup_expired()
        except Exception:
            log.exception("cleanup_expired failed")
    limit = max(1, min(200, limit))
    offset = max(0, min(100000, offset))
    cond, args = _visible_tasks_sql(user)
    sql = f"SELECT * FROM tasks WHERE {cond}"
    q = (q or "")[:100]
    if q:
        # LIKE 通配符转义：老师搜 %/_ 按字面找，不当通配符扫全表
        sql += " AND title LIKE ? ESCAPE '\\'"
        args.append("%" + q.replace("\\", "\\\\").replace("%", "\\%")
                    .replace("_", "\\_") + "%")
    sql += " ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?"
    args += [limit, offset]
    with db() as c:
        c.execute("BEGIN")  # 列表与每项词数/状态同一读快照
        rows = c.execute(sql, args).fetchall()
        # 列表只回界面要用的字段（设置/共享名单整包回传纯费带宽）
        out = []
        for r in rows:
            d = task_dict(dict(r), user, conn=c)
            out.append({k: d.get(k) for k in
                        ("id", "title", "status", "has_stale_export",
                         "word_count", "mine", "owner_name", "updated_at",
                         "visibility")})
        return out


def _exports_list(c, task):
    """导出列表对外形状（含大小/缺失/下载名），详情与轻量估算共用。"""
    raw = [dict(r) for r in c.execute(
        "SELECT * FROM exports WHERE task_id=? ORDER BY segment_no", (task["id"],))]
    out = []
    for e in raw:
        try:
            created = datetime.fromisoformat(e["created_at"]) + timedelta(hours=8)
            date_str = f"{created.month}月{created.day}日"
        except Exception:
            date_str = ""
        safe = _clean_text(re.sub(r"[\\/:*?\"<>|]", "", task["title"]), 100)
        suffix = f"-第{e['segment_no']}段" if len(raw) > 1 else ""
        e["display_name"] = f"{date_str}-{safe}{suffix}.mp3" if date_str else f"{safe}{suffix}.mp3"
        path = EXPORT_DIR / e["filename"]
        exists = path.exists()
        # corrupt 单独标出供前端说清「文件损坏请重新拼接」；missing
        # 保持「不可播放/下载」总口径，前端既有判断不用逐处改。
        e["corrupt"] = exists and not _export_file_ok(path)
        e["missing"] = not exists or e["corrupt"]
        e["size_bytes"] = path.stat().st_size if exists else 0
        if e.get("word_count") is None:  # 旧导出无快照，回退现算
            e["word_count"] = c.execute(
                "SELECT COUNT(*) n FROM words WHERE task_id=? AND selected=1 AND segment_no=?",
                (task["id"], e["segment_no"])).fetchone()["n"]
        out.append(e)
    return out


def _cache_models(c, words, settings):
    need_keys = {clip_key(w["text"], w["pinyin"], settings["voice_id"],
                          settings["speed"]) for w in words}
    seg_n = 1
    if settings.get("segment_on") and any(w["selected"] for w in words):
        n_sel = sum(1 for w in words if w["selected"])
        seg_n = (n_sel + int(settings["segment_size"]) - 1) // int(settings["segment_size"])
    for seg in range(1, seg_n + 1):
        intro = settings["intro_text"] + (f"，第{seg}段" if seg_n > 1 else "")
        need_keys.add(clip_key(intro, None, settings["voice_id"], settings["speed"]))
        need_keys.add(clip_key(settings["outro_text"], None,
                               settings["voice_id"], settings["speed"]))
    if not need_keys:
        return {}
    return {r["cache_key"]: r["model"] for r in c.execute(
        "SELECT cache_key,model FROM clip_cache WHERE cache_key IN (%s)"
        % ",".join("?" * len(need_keys)), tuple(need_keys))}


def _reconcile_word_status(words, settings, cache_models):
    """有效状态对账（不写库）：词标 done 但片段丢失/参数已变/旧模型，
    对外一律按待生成呈现，估算与导出判定与之保持一致。"""
    for w in words:
        if w["status"] == "done":
            expected = clip_key(w["text"], w["pinyin"],
                                settings["voice_id"], settings["speed"])
            if (w["clip_key"] != expected
                    or not _mp3_file_ok(CLIP_DIR / f"{expected}.mp3")
                    or cache_models.get(expected) != TTS_MODEL):
                w["status"] = "pending"


@app.get("/api/tasks/{tid}")
def read_task(tid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    with db() as c:
        # 任务/照片/词语/导出/缓存模型同一读快照：另一台设备同时编辑时，
        # 不能拼出「旧设置 + 新词语」这类自相矛盾的界面状态与估算。
        c.execute("BEGIN")
        row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row or not task_visible(user, dict(row)):
            raise HTTPException(404, "听写不存在")
        task = dict(row)
        d = task_dict(task, user, conn=c)
        d["photos"] = [dict(r) for r in c.execute(
            "SELECT * FROM photos WHERE task_id=? ORDER BY sort", (tid,))]
        for p in d["photos"]:
            # 照片词数以现存关联词为准（删词/合并/拆分后不再显示识别时旧数）
            p["word_count"] = c.execute(
                "SELECT COUNT(*) n FROM words WHERE photo_id=?", (p["id"],)).fetchone()["n"]
            p["missing"] = not (PHOTO_DIR / p["filename"]).exists()
        d["words"] = [word_dict(r) for r in c.execute(
            "SELECT * FROM words WHERE task_id=? ORDER BY sort_orig", (tid,))]
        cache_models = _cache_models(c, d["words"], d["settings"])
        d["exports"] = _exports_list(c, task)
    _reconcile_word_status(d["words"], d["settings"], cache_models)
    # 分段号按当前设置+原顺序现算展示，存量旧值不影响清单/界面一致性
    selected = [w for w in d["words"] if w["selected"]]
    seg_size = int(d["settings"].get("segment_size") or 40) \
        if d["settings"].get("segment_on") else 10 ** 9
    for i, w in enumerate(selected):
        w["segment_no"] = i // seg_size + 1
    d["duplicates"] = duplicate_info(d["words"])
    d["estimate"] = estimate(d, cache_models)
    return d


@app.get("/api/tasks/{tid}/estimate")
def read_estimate(tid: int, authorization: str = Header(None)):
    """轻量刷新：勾选/改词后前端只需估算/重复/顺序，不必整包回传
    135 个词的拼音多音字（4Mbps 下每次勾选都拉全量太费）。"""
    user = current_user(authorization)
    with db() as c:
        c.execute("BEGIN")
        row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row or not task_visible(user, dict(row)):
            raise HTTPException(404, "听写不存在")
        task = dict(row)
        d = task_dict(task, user, conn=c)
        words = [word_dict(r) for r in c.execute(
            "SELECT * FROM words WHERE task_id=? ORDER BY sort_orig", (tid,))]
        cache_models = _cache_models(c, words, d["settings"])
        exports = _exports_list(c, task)
    _reconcile_word_status(words, d["settings"], cache_models)
    seg_size = int(d["settings"].get("segment_size") or 40) \
        if d["settings"].get("segment_on") else 10 ** 9
    seg_of, i = {}, 0
    for w in words:
        if w["selected"]:
            seg_of[w["id"]] = i // seg_size + 1
            i += 1
    return {"duplicates": duplicate_info(words),
            "estimate": estimate({"settings": d["settings"], "words": words},
                                 cache_models),
            "status": d["status"], "has_stale_export": d["has_stale_export"],
            "exports": exports,
            "word_order": [[w["id"], w["sort_dict"], seg_of.get(w["id"], 1)]
                           for w in words]}


class TaskPatch(BaseModel):
    title: str | None = None
    settings: dict | None = None
    visibility: str | None = None
    shared_with: list | None = None
    # 增量分享（审查第3轮）：两台设备各勾一位老师时，整表覆盖会丢掉
    # 先勾的那位；增量在锁内对最新名单增删，互不覆盖。
    shared_add: list | None = None
    shared_remove: list | None = None


def _settings_audio_changed(old, new, selected_words):
    """设置变更是否真的改变拼接音频。关着的片头/片尾改文字、分段关着
    改每段词数、分段大小改了但段界没变等，不让旧导出无故失效回草稿；
    反之开关/文字/间隔任一有效变化都必须失效。"""
    if any(new[k] != old[k] for k in ("voice_id", "speed", "repeat", "gap_after")):
        return True
    if new["gap_between"] != old["gap_between"] and (
            old["repeat"] > 1 or new["repeat"] > 1
            or any((w["repeat_override"] or 0) > 1 for w in selected_words)):
        return True
    if new["shuffle"] != old["shuffle"] and len(selected_words) > 1:
        return True
    if new["long_word_extra"] != old["long_word_extra"] and any(
            len(w["text"]) >= 4 and w["pause_override"] is None
            for w in selected_words):
        return True
    for prefix in ("intro", "outro"):
        if any(new[f"{prefix}_{k}"] != old[f"{prefix}_{k}"]
               for k in ("on", "text", "gap")) and (
                (old[f"{prefix}_on"] and old[f"{prefix}_text"].strip())
                or (new[f"{prefix}_on"] and new[f"{prefix}_text"].strip())):
            return True
    def seg_assign(s):
        size = int(s["segment_size"]) if s["segment_on"] else 10 ** 9
        return [i // size for i in range(len(selected_words))]
    return seg_assign(old) != seg_assign(new)


@app.patch("/api/tasks/{tid}")
def patch_task(tid: int, body: TaskPatch, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    if body.settings and "voice_id" in body.settings:
        # 改音色与试听同一白名单（审查修复第4轮）：否则绕过试听校验、
        # 把任意 voice_id 写进设置再批量生成同样能刷额度/堆片段。
        # 沿用设置里已有的音色不经此路，不受缓存过期影响。
        vid = body.settings.get("voice_id")
        if not isinstance(vid, str) or vid.strip() not in _voice_whitelist():
            raise HTTPException(400, "这个音色不在可选列表里，请刷新音色列表后重试")
    with mutation_guard(tid):
        with db() as c:
            c.execute("BEGIN IMMEDIATE")  # 锁内重读，并发改设置不丢更新
            task = _task_or_404(c, tid)
            if body.title is not None:
                title = _clean_text(body.title.strip(), 100)
                if not title:
                    raise HTTPException(400, "标题不能为空")
                c.execute("UPDATE tasks SET title=? WHERE id=?", (title, tid))
            if body.settings is not None:
                old = clean_settings(json.loads(task["settings"] or "{}"))
                merged = clean_settings(body.settings, base=old)
                c.execute("UPDATE tasks SET settings=? WHERE id=?",
                          (json.dumps(merged, ensure_ascii=False), tid))
                if task["owner_id"] == user["id"]:
                    changed = {k: merged[k] for k in merged if merged[k] != old[k]}
                    remember_settings_diff(c, user["id"], changed)
                if merged["voice_id"] != old["voice_id"] or merged["speed"] != old["speed"]:
                    # 换音色/语速后已生成片段作废，必须重新生成，不能拿旧音色拼接
                    c.execute("UPDATE words SET status='pending' WHERE task_id=?", (tid,))
                selected_words = [dict(r) for r in c.execute(
                    "SELECT text,repeat_override,pause_override FROM words"
                    " WHERE task_id=? AND selected=1", (tid,))]
                if _settings_audio_changed(old, merged, selected_words):
                    mark_draft(c, tid)
                # 任何设置变更都同事务重排顺序/分段（不只带 shuffle 字段时），
                # 避免部分更新分段后 segment_no 与设置脱节。
                apply_order(tid, merged,
                            reshuffle=bool(merged.get("shuffle")) and not old.get("shuffle"),
                            conn=c)
            if body.visibility is not None:
                if body.visibility not in ("private", "specified", "all"):
                    raise HTTPException(400, "可见范围不对")
                c.execute("UPDATE tasks SET visibility=? WHERE id=?", (body.visibility, tid))
            if (body.shared_with is not None or body.shared_add is not None
                    or body.shared_remove is not None):
                for lst in (body.shared_with, body.shared_add, body.shared_remove):
                    if lst is not None and len(lst) > 500:
                        raise HTTPException(400, "共享名单太长了")
                def _clean_ids(lst):
                    # 超长数字字符串限长（审查修复第4轮）：几千位数字
                    # int() 转换本身会抛 ValueError 变 500；只认
                    # int64 范围内的 id，其余直接丢弃不进库
                    out = set()
                    for x in (lst or []):
                        if isinstance(x, bool):
                            continue
                        if isinstance(x, int) and 0 < x <= _MAX_SQLITE_ID:
                            out.add(x)
                        elif isinstance(x, str) and x.isdigit() \
                                and len(x) <= 19 and int(x) <= _MAX_SQLITE_ID:
                            out.add(int(x))
                    return out
                if body.shared_with is not None:
                    want = _clean_ids(body.shared_with)
                else:
                    # 增量以锁内最新名单为基：另一台设备刚勾的老师不被覆盖
                    try:
                        want = set(json.loads(task["shared_with"] or "[]"))
                    except (json.JSONDecodeError, TypeError):
                        want = set()
                want |= _clean_ids(body.shared_add)
                want -= _clean_ids(body.shared_remove)
                # 只留真实启用的其他账号：不存在/已停用/本人/重复 id 不进库，
                # 避免将来 id 被新账号占用时旧共享名单悄悄指向别人
                ids = sorted(r["id"] for r in c.execute(
                    "SELECT id FROM users WHERE active=1") if r["id"] in want
                    and r["id"] != task["owner_id"])
                c.execute("UPDATE tasks SET shared_with=? WHERE id=?",
                          (json.dumps(ids), tid))
            c.execute("UPDATE tasks SET updated_at=? WHERE id=?", (now(), tid))
            touch_expire(c, tid)
    return read_task(tid, authorization)


@app.delete("/api/tasks/{tid}")
def delete_task(tid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    with op_guard(f"task-heavy:{tid}", "这个听写的生成/识别"):
        return _delete_task(tid, user)


def _unlink_best_effort(path):
    """删文件失败只记日志：DB 已提交时不能让接口报失败误导用户，
    残留孤儿文件由启动时 sweep_orphans 清理。"""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.exception("文件删除失败（留待启动清理）%s", _log_safe(path.name))


def _delete_task(tid, user):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        _task_or_404(c, tid)  # 双端重复删除：第二次明确 404，不假装成功
        files = [(PHOTO_DIR / r["filename"]) for r in
                 c.execute("SELECT filename FROM photos WHERE task_id=?", (tid,))]
        files += [(EXPORT_DIR / r["filename"]) for r in
                  c.execute("SELECT filename FROM exports WHERE task_id=?", (tid,))]
        c.execute("DELETE FROM words WHERE task_id=?", (tid,))
        c.execute("DELETE FROM photos WHERE task_id=?", (tid,))
        c.execute("DELETE FROM exports WHERE task_id=?", (tid,))
        c.execute("DELETE FROM tasks WHERE id=?", (tid,))
    # 先提交 DB 再删文件：DB 失败时文件还在、任务完好，不会出现有行无文件
    for p in files:
        _unlink_best_effort(p)
    log_event("task_deleted", user, task_id=tid)
    return {"ok": True}


@app.post("/api/tasks/{tid}/copy")
def copy_task(tid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid)
    expire = (datetime.now(timezone.utc) + timedelta(days=RETENTION_DAYS)).isoformat()
    # 同一人对同一听写并发复制只复制一份（审查第3轮）：mutation_guard
    # 只串行不去重，双标签/双设备连点会排队复制出一串副本；
    # 不同老师复制同一共享听写互不影响，顺序再复制也不受影响。
    with op_guard(f"copy-task:{tid}:{user['id']}", "复制听写"), mutation_guard(tid):
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            task = _task_or_404(c, tid)
            # 等锁期间主人可能已取消共享：锁内复验可见性，不能复制已收回的听写
            if not task_visible(user, task):
                raise HTTPException(404, "听写不存在")
            if c.execute("SELECT COUNT(*) n FROM tasks WHERE owner_id=?",
                         (user["id"],)).fetchone()["n"] >= MAX_TASKS_PER_USER:
                raise HTTPException(400, "听写数量太多了，请先删除一些旧听写")
            cur = c.execute(
                "INSERT INTO tasks(owner_id,title,settings,created_at,updated_at,files_expire_at)"
                " VALUES(?,?,?,?,?,?)",
                (user["id"], _clean_text(task["title"] or "", 96) + "（副本）",
                 task["settings"], now(), now(), expire))
            new_id = cur.lastrowid
            for w in c.execute("SELECT * FROM words WHERE task_id=? ORDER BY sort_orig", (tid,)):
                # 副本保留自动纠正标记与已生成片段（设置相同，缓存可直接复用）；
                # 导出不复制，副本从草稿开始。
                c.execute(
                    "INSERT INTO words(task_id,photo_id,text,pinyin,polyphone,selected,repeat_override,"
                    "pause_override,status,clip_key,modified,suspect,auto_corrected,original_text,"
                    "sort_orig,sort_dict,segment_no) VALUES(?,NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (new_id, w["text"], w["pinyin"], w["polyphone"], w["selected"],
                     w["repeat_override"], w["pause_override"], w["status"], w["clip_key"],
                     w["modified"], w["suspect"], w["auto_corrected"], w["original_text"],
                     w["sort_orig"], w["sort_dict"], w["segment_no"]))
    return task_dict(get_task(user, new_id), user)


# ---------- 词语 ----------
def word_dict(r):
    d = dict(r)
    d["pinyin"] = json.loads(d["pinyin"] or "[]")
    d["polyphone"] = json.loads(d["polyphone"] or "{}")
    return d


def duplicate_info(words):
    seen, dups = {}, []
    for w in words:
        if w["selected"]:
            seen.setdefault(w["text"], []).append(w["id"])
    for text, ids in seen.items():
        if len(ids) > 1:
            dups.append({"text": text, "count": len(ids), "ids": ids})
    total = sum(1 for w in words if w["selected"])
    dup_extra = sum(d["count"] - 1 for d in dups)
    return {"items": dups, "dup_extra": dup_extra,
            "overlap_warning": bool(total and dup_extra / total > 0.3)}


def _book_row(c, user_id, kind, wrong):
    """个人库优先于共享库，只取最高优先级一条。"""
    return c.execute(
        "SELECT * FROM wordbook WHERE wrong=? AND kind=?"
        " AND (scope='shared' OR owner_id=?)"
        " ORDER BY CASE scope WHEN 'personal' THEN 0 ELSE 1 END LIMIT 1",
        (wrong, kind, user_id)).fetchone()


def wordbook_lookup(user_id, text, conn=None, apply_word=True):
    if conn is not None:
        return _wordbook_lookup(conn, user_id, text, apply_word)
    with db() as c:  # 自有连接：退出 commit hits 并关闭，异常 rollback+关闭
        return _wordbook_lookup(c, user_id, text, apply_word)


def _wordbook_lookup(c, user_id, text, apply_word=True):
    """返回 (correct_text, reading, auto_flag)。个人库优先于共享库。

    - 改词沿链跟随（甲->乙、乙->丙 则甲纠正为丙），环路截断；
    - correct==wrong 的个人词条是「不自动纠正」标记（撤销自动纠正时写入），
      阻断改词与旧读音；此后手动改的读音（updated_at 更新）仍生效；
    - apply_word=False 时只查本词读音，不跟随改词（手动加词/改词/拆分/合并，
      老师写什么就是什么，但读音纠正要生效，且不能把纠正后词的读音串过来）；
    - 读音长度与词长不符或格式损坏时视为无读音，不标自动纠正。"""
    hit_ids = []
    correct, blocked_marker = text, None
    if apply_word:
        visited = set()
        while correct not in visited:
            visited.add(correct)
            row = _book_row(c, user_id, "word", correct)
            if not row:
                break
            hit_ids.append(row["id"])
            if row["correct"] == correct:
                blocked_marker = row
                break
            correct = row["correct"]
    else:
        row = _book_row(c, user_id, "word", text)
        if row and row["correct"] == text:
            blocked_marker = row
    reading = None
    rrow = _book_row(c, user_id, "reading", correct)
    if rrow and rrow["reading"]:
        # 被「不自动纠正」标记阻断的旧读音不生效；标记之后手动改的读音生效
        if not blocked_marker or (rrow["scope"] == "personal"
                                  and (rrow["updated_at"] or "") > (blocked_marker["updated_at"] or "")):
            try:
                parsed = json.loads(rrow["reading"])
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if (isinstance(parsed, list) and len(parsed) == len(correct)
                    and all(isinstance(x, str) and x for x in parsed)):
                reading = parsed
                hit_ids.append(rrow["id"])
    if hit_ids:
        c.execute("UPDATE wordbook SET hits=hits+1 WHERE id IN (%s)"
                  % ",".join(str(i) for i in dict.fromkeys(hit_ids)))
    return correct, reading, bool(correct != text or reading)


def insert_word(c, tid, photo_id, raw_text, sort_orig, user_id, apply_book=True):
    raw_text = _clean_text(str(raw_text).strip(), 30)  # 入库词语一律净化
    # apply_book: True=改词+读音（识别）；"reading"=只读音（手动）；False=不用库
    if apply_book:
        text, reading, auto = wordbook_lookup(
            user_id, raw_text, conn=c, apply_word=(apply_book is True))
    else:
        text, reading, auto = raw_text, None, False
    py = reading if reading and len(reading) == len(text) else auto_pinyin(text)
    cur = c.execute(
        "INSERT INTO words(task_id,photo_id,text,pinyin,polyphone,suspect,auto_corrected,"
        "original_text,sort_orig,sort_dict) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (tid, photo_id, text, json.dumps(py, ensure_ascii=False),
         json.dumps(polyphone_info(text), ensure_ascii=False), int(is_suspect(text)),
         int(auto), raw_text if auto else None, sort_orig, sort_orig))
    return cur.lastrowid


def renumber(c, tid):
    rows = c.execute("SELECT id FROM words WHERE task_id=? ORDER BY sort_orig", (tid,)).fetchall()
    c.executemany("UPDATE words SET sort_orig=? WHERE id=?",
                  [(i, r["id"]) for i, r in enumerate(rows)])


def apply_order(tid, settings, reshuffle=True, conn=None):
    """确定听写顺序：分段（按原顺序切段）后段内打乱；顺序固定保存。
    conn 传入时在调用方事务内执行，与内容变更原子提交。"""
    if conn is not None:
        _apply_order(conn, tid, settings, reshuffle)
        return
    with db() as c:
        _apply_order(c, tid, settings, reshuffle)


def _apply_order(c, tid, settings, reshuffle):
    words = [dict(r) for r in c.execute(
        "SELECT * FROM words WHERE task_id=? AND selected=1 ORDER BY sort_orig", (tid,))]
    seg_size = int(settings.get("segment_size") or 40) if settings.get("segment_on") else 10 ** 9
    segments = {}
    for i, w in enumerate(words):
        seg = i // seg_size + 1
        segments.setdefault(seg, []).append(w)
    order = []
    for seg in sorted(segments):
        group = segments[seg][:]
        if settings.get("shuffle"):
            if reshuffle:
                random.shuffle(group)
            else:
                # 已定顺序保持；新勾选/新加的词（sort_dict 为空）按原顺序追加段末，
                # 不能因为一个新词把整段重新打乱（音频与已发清单会对不上）
                group.sort(key=lambda w: (w["sort_dict"] is None,
                                          w["sort_dict"] if w["sort_dict"] is not None
                                          else w["sort_orig"]))
        for w in group:
            order.append((w["id"], seg))
    c.executemany("UPDATE words SET sort_dict=?, segment_no=? WHERE id=?",
                  [(idx, seg, wid) for idx, (wid, seg) in enumerate(order)])
    # 未勾选词保留旧 sort_dict：重新勾选时回到原来的听写位置，不重洗


def dictation_words(tid, conn=None):
    c = conn or db()
    try:
        return [word_dict(r) for r in c.execute(
            "SELECT * FROM words WHERE task_id=? AND selected=1 ORDER BY sort_dict", (tid,))]
    finally:
        if conn is None:
            c.close()


def estimate(task_d, cache_models=None):
    s = task_d["settings"]
    words = [w for w in task_d["words"] if w["selected"]]
    total = 0.0
    for w in words:
        speak = 0.35 * len(w["text"]) / max(s["speed"], 0.1)
        rep = w["repeat_override"] or s["repeat"]
        pause = w["pause_override"] if w["pause_override"] is not None else s["gap_after"]
        if s.get("long_word_extra") and len(w["text"]) >= 4 and w["pause_override"] is None:
            pause += 3
        total += rep * speak + (rep - 1) * s["gap_between"] + pause
    seg_count = 1
    if s.get("segment_on") and words:
        seg_count = (len(words) + int(s["segment_size"]) - 1) // int(s["segment_size"])
    # 每段都有自己的片头/片尾，时长与合成字符都要乘段数
    if s["intro_on"] and s["intro_text"].strip():
        total += seg_count * (4 + s["intro_gap"])
    if s["outro_on"] and s["outro_text"].strip():
        total += seg_count * (3 + s["outro_gap"])
    def cached(key):
        if cache_models is not None:
            return cache_models.get(key) == TTS_MODEL and _mp3_file_ok(CLIP_DIR / f"{key}.mp3")
        return clip_cache_valid(key)
    chars = 0
    for w in words:
        if w["status"] == "done":
            continue
        # 待生成但片段缓存可用（换回原音色等）时不产生新合成字符
        if cached(clip_key(w["text"], w["pinyin"], s["voice_id"], s["speed"])):
            continue
        chars += len(w["text"]) * 2
    for seg in range(1, seg_count + 1):
        if s["intro_on"] and s["intro_text"].strip():
            intro = s["intro_text"] + (f"，第{seg}段" if seg_count > 1 else "")
            if not cached(clip_key(intro, None, s["voice_id"], s["speed"])):
                chars += len(intro) * 2
        if s["outro_on"] and s["outro_text"].strip():
            if not cached(clip_key(s["outro_text"], None, s["voice_id"], s["speed"])):
                chars += len(s["outro_text"]) * 2
    return {"seconds": round(total), "word_count": len(words),
            "est_chars": chars, "over_50": len(words) > 50,
            "bitrate_kbps": EXPORT_BITRATE_KBPS,
            "est_bytes": round(total * EXPORT_BITRATE_KBPS * 1000 / 8)}


# ---------- 照片与识别 ----------

MAX_PHOTOS_PER_TASK = 60   # 单个听写照片上限，防误传/刷盘
MAX_WORDS_PER_TASK = 2000  # 单个听写词语上限，防脚本刷库
MAX_IMAGE_PIXELS = 40_000_000


def _open_image_checked(data, expect_format=None):
    """真图解码校验：魔数对上不算数（假图/多格式拼接/解压炸弹都在此拦）。
    像素数在真正解码前按文件头尺寸判，超限不分配大内存。

    调用方必须在 _image_decode_sem 内调用、且用完显式 img.close()
    （审查第1轮）：解码后的大图在 convert/编码完成前都占内存，
    信号量要罩到处理结束、不能只罩解码这一瞬。"""
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    img = None
    try:
        img = Image.open(io.BytesIO(data))
        if expect_format and img.format != expect_format:
            raise ValueError("format mismatch")
        if img.size[0] * img.size[1] > MAX_IMAGE_PIXELS:
            raise ValueError("too many pixels")
        transposed = ImageOps.exif_transpose(img)  # 先按 EXIF 方向摆正，再剥元数据
        if transposed is not img:
            img.close()  # 转置是新图，原图句柄/内存立即释放
            img = transposed
        img.load()
    except Exception:
        if img is not None:
            img.close()
        raise HTTPException(400, "这张照片无法解析或尺寸过大，请重新拍照或换一张上传")
    return img


def _save_image(img, fmt, **kw):
    """转码编码为 bytes，转换图与缓冲区用完即关（审查第1轮）。"""
    converted = img.convert("RGBA" if fmt == "PNG" and img.mode in ("RGBA", "LA", "P")
                            else "RGB")
    try:
        buf = io.BytesIO()
        try:
            converted.save(buf, fmt, **kw)
            return buf.getvalue()
        finally:
            buf.close()
    finally:
        if converted is not img:
            converted.close()


def clean_upload_image(data, ext):
    """上传照片重新编码落盘：剥掉 EXIF（GPS/设备/时间）与文本元数据，
    拼接在图片尾部的脚本等异物也随之丢弃。共享只读的老师只能看到
    词语表本身，拿不到拍摄位置等隐私。"""
    fmt = {".jpg": "JPEG", ".png": "PNG", ".webp": "WEBP"}[ext]
    with _image_decode_sem:  # 解码→缩放→转码全程占名额，超限排队
        img = _open_image_checked(data, fmt)
        try:
            if max(img.size) > PHOTO_MAX_EDGE:
                # 落盘就压到识别口径：原图 4000px 存着只费磁盘，
                # 老师回看照片/共享查看时下载也慢（4Mbps）。
                # 先原地缩放再 convert，转码复制的是小图不是原图。
                img.thumbnail((PHOTO_MAX_EDGE, PHOTO_MAX_EDGE))
            return _save_image(img, fmt,
                               **({"quality": 85} if fmt in ("JPEG", "WEBP") else {}))
        finally:
            img.close()

@app.post("/api/tasks/{tid}/photos")
async def upload_photos(tid: int, files: list[UploadFile] = File(...),
                        authorization: str = Header(None)):
    try:
        return await _upload_photos(tid, files, authorization)
    finally:
        # UploadFile 背后是框架落盘的临时文件：成功/校验失败/鉴权失败
        # 任一路径都要显式关闭，不靠框架兜底回收（审查第1轮）
        for f in files or []:
            try:
                await f.close()
            except Exception:
                pass


async def _upload_photos(tid, files, authorization):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    if not files or len(files) > 10:
        raise HTTPException(400, "一次最多上传 10 张照片")
    with db() as c:
        n_photos = c.execute("SELECT COUNT(*) n FROM photos WHERE task_id=?",
                             (tid,)).fetchone()["n"]
    if n_photos + len(files) > MAX_PHOTOS_PER_TASK:
        raise HTTPException(400, f"一个听写最多 {MAX_PHOTOS_PER_TASK} 张照片，"
                                 "请删掉不需要的再上传")
    # 逐张校验+剥元数据+落盘：内存里同时只放一张，不攒 10 张原图；
    # 任一张不合格就删掉本次已落盘的，不留残文件。
    names = []
    try:
        for f in files:
            data = await f.read(20 * 1024 * 1024 + 1)
            if not data:
                raise HTTPException(400, "有照片是空文件，请重新选择")
            if len(data) > 20 * 1024 * 1024:
                raise HTTPException(413, "单张照片不能超过 20MB")
            if data[:3] == b"\xff\xd8\xff":
                ext = ".jpg"
            elif data[:8] == b"\x89PNG\r\n\x1a\n":
                ext = ".png"
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                ext = ".webp"
            else:
                raise HTTPException(400, "只支持 JPG/PNG/WebP 照片；苹果 HEIC 照片请截图后上传，或在相机设置里改成「兼容性最佳」再拍")
            name = f"{tid}-{secrets.token_hex(6)}{ext}"
            def _clean_and_write(data=data, ext=ext, name=name):
                try:
                    (PHOTO_DIR / name).write_bytes(clean_upload_image(data, ext))
                except BaseException:
                    # 写一半失败（磁盘满）不留半成品：此时 name 还没进
                    # names 列表，外层清理删不到它（审查第1轮）
                    _unlink_best_effort(PHOTO_DIR / name)
                    raise
            await run_in_threadpool(_clean_and_write)
            names.append(name)
    except BaseException:
        for name in names:
            _unlink_best_effort(PHOTO_DIR / name)
        raise
    def _save():
        created = []
        try:
            # 短事务插行；插行前锁内复验任务还在、照片数未超限
            # （上传途中任务可能已被删/另一台设备已传满，
            # 不能插出无主照片行+孤儿文件还报成功）。
            with mutation_guard(tid), db() as c:
                c.execute("BEGIN IMMEDIATE")
                _task_or_404(c, tid)
                base = c.execute("SELECT COALESCE(MAX(sort),-1) m FROM photos WHERE task_id=?",
                                 (tid,)).fetchone()["m"] + 1
                n_now = c.execute("SELECT COUNT(*) n FROM photos WHERE task_id=?",
                                  (tid,)).fetchone()["n"]
                if n_now + len(names) > MAX_PHOTOS_PER_TASK:
                    raise HTTPException(400, f"一个听写最多 {MAX_PHOTOS_PER_TASK} 张照片")
                # 仅上传未识别不改变清单/音频，不回草稿；识别落词时再失效。
                touch_expire(c, tid)
                for i, name in enumerate(names):
                    cur = c.execute(
                        "INSERT INTO photos(task_id,filename,sort,created_at) VALUES(?,?,?,?)",
                        (tid, name, base + i, now()))
                    created.append(cur.lastrowid)
        except BaseException:
            for name in names:
                _unlink_best_effort(PHOTO_DIR / name)
            raise
        return created
    created = await run_in_threadpool(_save)
    log_event("photos_uploaded", user, task_id=tid, count=len(created))
    return {"photo_ids": created}


@app.get("/api/photos/{pid}/file")
def photo_file(pid: int, thumb: int = 0, authorization: str = Header(None),
               token: str = None):
    user = current_user(authorization, token)
    with db() as c:
        row = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not row:
        raise HTTPException(404, "照片不存在")
    get_task(user, row["task_id"])  # 缩略图同样先鉴权，不凭 id 就能看
    path = PHOTO_DIR / row["filename"]
    if not path.exists():
        raise HTTPException(410, "照片已过期清理")
    if thumb:
        # 列表只显示小图：现生成 480px 缩略图（约几十 KB），
        # 不让手机为每张照片下载 1600px 原图；点「看大图」才拉原图。
        # 与上传解码共用名额：列表并发拉多张缩略图也不能无上限解码。
        with _image_decode_sem:
            img = _open_image_checked(path.read_bytes())
            try:
                img.thumbnail((480, 480))  # 先缩放再转码，复制的是小图
                return Response(_save_image(img, "JPEG", quality=70),
                                media_type="image/jpeg")
            finally:
                img.close()
    return FileResponse(path)


class PhotoOrder(BaseModel):
    photo_ids: list[int] = []
    # 增量移动（审查第3轮）：两台设备各移一张照片时整表覆盖会丢掉
    # 先移的那次；move_id+dir 在锁内对最新顺序移动一位。
    move_id: int | None = None
    dir: int = 0


@app.post("/api/tasks/{tid}/photos/order")
def photo_order(tid: int, body: PhotoOrder, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    with mutation_guard(tid), db() as c:
        c.execute("BEGIN IMMEDIATE")
        task = _task_or_404(c, tid)
        existing = [r["id"] for r in c.execute(
            "SELECT id FROM photos WHERE task_id=? ORDER BY sort", (tid,))]
        if body.move_id is not None:
            if body.move_id not in existing or body.dir not in (-1, 1):
                raise HTTPException(400, "照片顺序不对，请刷新后重试")
            i = existing.index(body.move_id)
            j = i + body.dir
            body.photo_ids = list(existing)
            if 0 <= j < len(existing):
                body.photo_ids[i], body.photo_ids[j] = body.photo_ids[j], body.photo_ids[i]
        elif sorted(body.photo_ids) != sorted(existing) or len(set(body.photo_ids)) != len(body.photo_ids):
            raise HTTPException(400, "照片顺序不对，请刷新后重试")
        if body.photo_ids == existing:
            return {"ok": True}  # 无变化不回草稿
        for i, pid in enumerate(body.photo_ids):
            c.execute("UPDATE photos SET sort=? WHERE id=? AND task_id=?", (i, pid, tid))
        # 照片词按新照片顺序重排（组内保持），但只占原来照片词的位置槽位，
        # 手动加的词留在原地，不被甩到清单末尾。
        words = [dict(r) for r in c.execute(
            "SELECT w.id,w.photo_id,w.selected,p.sort AS psort FROM words w"
            " LEFT JOIN photos p ON p.id=w.photo_id"
            " WHERE w.task_id=? ORDER BY w.sort_orig", (tid,))]
        photo_words = sorted([w for w in words if w["photo_id"] is not None],
                             key=lambda w: (w["psort"] if w["psort"] is not None else 999))
        # 组内保持原相对顺序：上面 sort 稳定，psort 相同者维持 sort_orig 序
        it = iter(photo_words)
        ordered = [next(it)["id"] if w["photo_id"] is not None else w["id"] for w in words]
        for i, wid in enumerate(ordered):
            c.execute("UPDATE words SET sort_orig=? WHERE id=?", (i, wid))
        # 照片词全未勾选时听写顺序/分段不变，不让旧导出无故失效。
        if any(w["selected"] and w["photo_id"] is not None for w in words):
            mark_draft(c, tid)
        else:
            touch_expire(c, tid)
        apply_order(tid, task_settings(task), reshuffle=False, conn=c)
    return {"ok": True}


@app.delete("/api/photos/{pid}")
def delete_photo(pid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    with db() as c:
        row = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not row:
        raise HTTPException(404, "照片不存在")
    get_task(user, row["task_id"], write=True)
    with op_guard(f"task-heavy:{row['task_id']}", "这个听写的生成/识别"):
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            # 锁内复验：双端重复删除第二次明确 404，不能拿旧快照
            # 对已导出任务再 mark_draft/重排（状态无故回退）
            fresh = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
            if not fresh or fresh["task_id"] != row["task_id"]:
                raise HTTPException(404, "照片不存在（可能已被删除，请刷新）")
            task = _task_or_404(c, row["task_id"])
            had_selected = c.execute(
                "SELECT 1 FROM words WHERE photo_id=? AND selected=1",
                (pid,)).fetchone()
            c.execute("DELETE FROM words WHERE photo_id=?", (pid,))
            c.execute("DELETE FROM photos WHERE id=?", (pid,))
            renumber(c, row["task_id"])
            if had_selected:
                mark_draft(c, row["task_id"])
            else:
                touch_expire(c, row["task_id"])
            apply_order(row["task_id"], task_settings(task), reshuffle=False, conn=c)
        _unlink_best_effort(PHOTO_DIR / row["filename"])
    return {"ok": True}


def compress_image(data):
    """发 MiniMax 的识别图：长边 1600、JPEG q80，与前端压缩同口径。
    落盘照片已在上传时剥元数据/摆正方向/压到 1600，JPEG 直接原样发，
    不二次编码掉清晰度；存量大图/PNG/WebP 在此压一遍兜底。"""
    with _image_decode_sem:
        img = _open_image_checked(data)
        try:
            # exif_transpose 后 img.format 会丢，用魔数判 JPEG
            if data[:3] == b"\xff\xd8\xff" and max(img.size) <= PHOTO_MAX_EDGE:
                return data, "image/jpeg"
            if max(img.size) > PHOTO_MAX_EDGE:
                img.thumbnail((PHOTO_MAX_EDGE, PHOTO_MAX_EDGE))
            return _save_image(img, "JPEG", quality=80), "image/jpeg"
        finally:
            img.close()


@app.post("/api/photos/{pid}/recognize")
def recognize_photo(pid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    with db() as c:
        row = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not row:
        raise HTTPException(404, "照片不存在")
    get_task(user, row["task_id"], write=True)
    # 同一听写并发识别只跑一份（审查第3轮）：先拿识别守卫再读图压缩，
    # 连点/双设备重复识别立即 409，不重复耗识别额度；
    # 全局识别名额排队期间不占任务锁，其他设备的短编辑不用等。
    with op_guard(f"recognize:{row['task_id']}", "这个听写的识别"):
        # 读图+压缩（CPU/IO）不占任务锁：期间其他设备的短编辑不用等/被 409；
        # 进锁后再复验照片与任务还在。
        path = PHOTO_DIR / row["filename"]
        if not path.exists():
            raise HTTPException(410, "照片已过期清理，请重新上传")
        data, mime = compress_image(path.read_bytes())
        with _recognize_sem:
            # 与生成/拼接/删除同一把任务锁，避免识别途中清单被生成或任务被删
            with op_guard(f"task-heavy:{row['task_id']}", "这个听写的识别/生成"):
                return _recognize_photo(pid, authorization, data, mime, row["task_id"])


def _recognize_photo(pid, authorization, data, mime, expected_task_id):
    user = current_user(authorization)
    with db() as c:
        row = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
        if not row or row["task_id"] != expected_task_id:
            raise HTTPException(404, "照片不存在（可能已被删除，请刷新）")
        task = _task_or_404(c, row["task_id"])
        if task["owner_id"] != user["id"] and user["role"] != "admin":
            raise HTTPException(403, "共享的听写只读，请复制一份再修改")
        # 识别中状态对外可见：另一台设备刷新能看到正在识别，
        # 不会以为没识别又点一次（进程被杀由 init_db 复位）
        c.execute("UPDATE photos SET status='recognizing',error=NULL WHERE id=?", (pid,))
    started = time.time()
    log_event("recognize_start", user, task_id=task["id"], photo_id=pid)
    last_err, attempts, words = None, 0, None
    for attempt in range(2):  # 可重试错误自动重试一次；额度/鉴权/参数不重试
        attempts += 1
        try:
            words = recognize_image(user["id"], data, mime)
            break
        except QuotaError as e:
            log_event("recognize_quota", user, level=logging.WARNING,
                      task_id=task["id"], photo_id=pid,
                      elapsed_s=round(time.time() - started, 1))
            with db() as c:
                c.execute("UPDATE photos SET status='quota',error=? WHERE id=?",
                          ("模型额度已用完或接口限流，请稍后再试", pid))
            raise HTTPException(429, "模型额度已用完或接口限流，照片和草稿已保留，额度恢复后点重新识别即可")
        except Exception as e:
            last_err = e
            if not _retryable(e):
                break
            if attempt == 0:
                time.sleep(RETRY_DELAY)
    if words is None:
        log_event("recognize_failed", user, level=logging.ERROR,
                  task_id=task["id"], photo_id=pid,
                  elapsed_s=round(time.time() - started, 1),
                  error_type=type(last_err).__name__)
        with db() as c:
            c.execute("UPDATE photos SET status='failed',error=? WHERE id=?",
                      (_err_text(last_err)[:300], pid))
        retry_note = "（已自动重试一次）" if attempts > 1 else ""
        raise HTTPException(502, f"识别失败{retry_note}：{_err_text(last_err)}")
    try:
        return _recognize_commit(pid, user, task, row, words, started)
    except BaseException:
        # 落库等未预期失败不能把照片永久留在 recognizing
        try:
            with db() as c:
                c.execute("UPDATE photos SET status='failed',error=? WHERE id=?"
                          " AND status='recognizing'",
                          ("识别结果保存失败，请重试", pid))
        except Exception:
            log.exception("识别失败状态复位失败 photo=%s", pid)
        raise


def _recognize_commit(pid, user, task, row, words, started):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")  # 读旧槽位与写新词同一事务
        task = _task_or_404(c, task["id"])  # 设置取最新一份
        if not c.execute("SELECT id FROM photos WHERE id=?", (pid,)).fetchone():
            raise HTTPException(404, "照片不存在（可能已被删除，请刷新）")
        # 重新识别时这组词回到原来的位置槽位（手动词不被挤走），
        # 打乱顺序也继承旧词的 sort_dict 槽位，不整组跑到段末。
        old = [dict(r) for r in c.execute(
            "SELECT sort_orig,sort_dict FROM words WHERE photo_id=? ORDER BY sort_orig", (pid,))]
        total = c.execute("SELECT COUNT(*) n FROM words WHERE task_id=?",
                          (task["id"],)).fetchone()["n"]
        if total - len(old) + len(words) > MAX_WORDS_PER_TASK:
            raise HTTPException(400, f"词语太多了（一个听写最多 {MAX_WORDS_PER_TASK} 个），"
                                     "请拆成两个听写")
        old_slots = sorted(r["sort_dict"] for r in old if r["sort_dict"] is not None)
        c.execute("DELETE FROM words WHERE photo_id=?", (pid,))
        new_ids = [insert_word(c, task["id"], pid, w, 10 ** 9 + i, user["id"])
                   for i, w in enumerate(words)]
        for i, wid in enumerate(new_ids):
            if i < len(old_slots):
                c.execute("UPDATE words SET sort_dict=? WHERE id=?", (old_slots[i], wid))
        rest = [dict(r) for r in c.execute(
            "SELECT w.id,w.sort_orig,p.sort AS psort FROM words w"
            " LEFT JOIN photos p ON p.id=w.photo_id"
            " WHERE w.task_id=? AND w.id NOT IN (%s) ORDER BY w.sort_orig"
            % ",".join(str(i) for i in new_ids), (task["id"],))]
        if old:
            pos = sum(1 for r in rest if r["sort_orig"] < old[0]["sort_orig"])
        else:
            # 首次识别：插到排在它前面的照片的词之后（手动词位置保持）
            earlier = [i for i, r in enumerate(rest)
                       if r["psort"] is not None and r["psort"] < row["sort"]]
            pos = earlier[-1] + 1 if earlier else 0
        ordered = [r["id"] for r in rest[:pos]] + new_ids + [r["id"] for r in rest[pos:]]
        for i, wid in enumerate(ordered):
            c.execute("UPDATE words SET sort_orig=? WHERE id=?", (i, wid))
        c.execute("UPDATE photos SET status='done',error=NULL,word_count=? WHERE id=?",
                  (len(words), pid))
        mark_draft(c, task["id"])
        touch_expire(c, task["id"])
        settings = clean_settings(json.loads(task["settings"] or "{}"))
        apply_order(task["id"], settings, reshuffle=False, conn=c)
    log_event("recognize_done", user, task_id=task["id"], photo_id=pid,
              word_count=len(words), elapsed_s=round(time.time() - started, 1))
    return {"word_count": len(words)}


# ---------- 清单编辑 ----------
def get_word(user, wid):
    with db() as c:
        row = c.execute("SELECT * FROM words WHERE id=?", (wid,)).fetchone()
    if not row:
        raise HTTPException(404, "词语不存在")
    get_task(user, row["task_id"], write=True)
    return dict(row)


def _word_or_404(c, wid, task_id):
    """锁内重读词语并核对归属：等待锁期间词可能已被删，
    迟到请求必须 404，不能崩 500 或改到别的任务的词。"""
    row = c.execute("SELECT * FROM words WHERE id=?", (wid,)).fetchone()
    if not row or row["task_id"] != task_id:
        raise HTTPException(404, "词语不存在（可能已被删除，请刷新）")
    return dict(row)


def record_wordbook(user_id, kind, wrong, correct, reading=None, conn=None):
    wrong, correct = _clean_text(wrong, 30), _clean_text(correct, 30)
    if conn is None:
        with db() as c:  # 自有连接退出即 commit+close，不泄漏
            _record_wordbook(c, user_id, kind, wrong, correct, reading)
        return
    _record_wordbook(conn, user_id, kind, wrong, correct, reading)


def _record_wordbook(c, user_id, kind, wrong, correct, reading):
    c.execute(
        "INSERT INTO wordbook(scope,owner_id,kind,wrong,correct,reading,created_by,created_at,updated_at)"
        " VALUES('personal',?,?,?,?,?,?,?,?)"
        " ON CONFLICT(scope,owner_id,kind,wrong) DO UPDATE SET correct=excluded.correct,"
        " reading=excluded.reading, updated_at=excluded.updated_at",
        (user_id, kind, wrong, correct,
         json.dumps(reading, ensure_ascii=False) if reading else None,
         user_id, now(), now()))


class WordPatch(BaseModel):
    text: str | None = None
    pinyin: list | None = None
    selected: int | None = None
    repeat_override: int | None = None
    pause_override: float | None = None
    clear_overrides: bool = False
    undo_auto_correct: bool = False
    skip_wordbook: bool = False  # 前端撤销恢复时用：恢复旧值不能反向记纠正链


@app.patch("/api/words/{wid}")
def patch_word(wid: int, body: WordPatch, authorization: str = Header(None)):
    user = current_user(authorization)
    w0 = get_word(user, wid)
    with mutation_guard(w0["task_id"]), db() as c:
        c.execute("BEGIN IMMEDIATE")  # 锁内重读，并发改同一词不互相覆盖
        w = _word_or_404(c, wid, w0["task_id"])
        before = dict(w)
        if body.undo_auto_correct and _clean_text(w["original_text"] or "", 30):
            text = _clean_text(w["original_text"], 30)
            py = auto_pinyin(text)
            c.execute("UPDATE words SET text=?,pinyin=?,polyphone=?,auto_corrected=0,"
                      "original_text=NULL,status='pending',suspect=? WHERE id=?",
                      (text, json.dumps(py, ensure_ascii=False),
                       json.dumps(polyphone_info(text), ensure_ascii=False),
                       int(is_suspect(text)), wid))
            # 记「不自动纠正」标记，重新识别时不再重犯（个人库，不影响其他老师）
            if not body.skip_wordbook:
                record_wordbook(user["id"], "word", text, text, conn=c)
            w = dict(c.execute("SELECT * FROM words WHERE id=?", (wid,)).fetchone())
        if body.text is not None and body.text.strip() \
                and _clean_text(body.text.strip(), 100) != w["text"]:
            # 词语去控制字符/双向覆盖符再入库：换行能伪造清单行（第4轮复查）
            text = _clean_text(body.text.strip(), 100)
            if not text:
                raise HTTPException(400, "词语不能为空")
            if len(text) > 20:
                raise HTTPException(400, "词语太长了（最多 20 个字）")
            # 只查新词自身读音，不能把改词链下游词的读音串到新词上
            _, reading, _ = wordbook_lookup(user["id"], text, conn=c, apply_word=False)
            py = reading if reading and len(reading) == len(text) else auto_pinyin(text)
            c.execute("UPDATE words SET text=?,pinyin=?,polyphone=?,modified=1,status='pending',"
                      "suspect=?,auto_corrected=0,original_text=NULL WHERE id=?",
                      (text, json.dumps(py, ensure_ascii=False),
                       json.dumps(polyphone_info(text), ensure_ascii=False),
                       int(is_suspect(text)), wid))
            if not body.skip_wordbook:
                record_wordbook(user["id"], "word", w["text"], text, conn=c)
            w = dict(c.execute("SELECT * FROM words WHERE id=?", (wid,)).fetchone())
        if body.pinyin is not None:
            cur = c.execute("SELECT text,pinyin FROM words WHERE id=?", (wid,)).fetchone()
            cur_text = cur["text"]
            if not _valid_pinyin(body.pinyin, cur_text):
                raise HTTPException(400, "拼音与词语字数对不上，请重新选择读音")
            # 读音没变（点中当前读音/重复提交）不能把已生成词打回待生成，
            # 更不能刷新词语库 updated_at 让旧读音盖过撤销标记。
            if json.loads(cur["pinyin"] or "[]") != body.pinyin:
                c.execute("UPDATE words SET pinyin=?,modified=1,status='pending' WHERE id=?",
                          (json.dumps(body.pinyin, ensure_ascii=False), wid))
                if not body.skip_wordbook:
                    record_wordbook(user["id"], "reading", cur_text, cur_text,
                                    body.pinyin, conn=c)
        if body.selected is not None:
            c.execute("UPDATE words SET selected=? WHERE id=?",
                      (1 if body.selected else 0, wid))
        if body.clear_overrides:
            c.execute("UPDATE words SET repeat_override=NULL,pause_override=NULL WHERE id=?", (wid,))
        else:
            if body.repeat_override is not None:
                c.execute("UPDATE words SET repeat_override=? WHERE id=?",
                          (max(1, min(5, body.repeat_override)) if body.repeat_override > 0 else None, wid))
            if body.pause_override is not None:
                c.execute("UPDATE words SET pause_override=? WHERE id=?",
                          (_clean_pause(body.pause_override), wid))
        after = dict(c.execute("SELECT * FROM words WHERE id=?", (wid,)).fetchone())
        # 只有实际变化才让旧导出失效，无变化的勾选/重复提交不回草稿；
        # 改未勾选词不影响已拼接音频（与单个重新生成未勾选词同口径），
        # 只顺延过期。勾选状态本身变化时 before/after 必有一边选中。
        changed = any(before[k] != after[k] for k in
                      ("text", "pinyin", "selected", "repeat_override", "pause_override",
                       "auto_corrected", "original_text"))
        if changed and (before["selected"] or after["selected"]):
            mark_draft(c, w["task_id"])
        elif changed:
            touch_expire(c, w["task_id"])
        task = _task_or_404(c, w["task_id"])
        settings = task_settings(task)
        apply_order(w["task_id"], settings, reshuffle=False, conn=c)
        out = word_dict(c.execute("SELECT * FROM words WHERE id=?", (wid,)).fetchone())
        # 响应也要过有效状态对账：库里 done 但片段已换代/丢失时，
        # 不能把旧 done+旧 clip_key 回给前端，试听会播错读音旧片段。
        _reconcile_word_status([out], settings, _cache_models(c, [out], settings))
        # 附带任务有效状态：勾选/改读音让旧导出失效时前端立即置
        # 待重新拼接，不等防抖估算（审查修复第2轮）
        out.update(_task_state_fields(c, _task_or_404(c, w["task_id"]), user))
        return out


class WordAdd(BaseModel):
    text: str
    after_id: int | None = None
    selected: int | None = None       # 撤销恢复被删词时用
    pinyin: list | None = None        # 撤销恢复被删词时用（不记词语库）
    repeat_override: int | None = None   # 以下均为撤销恢复完整性
    pause_override: float | None = None
    sort_dict: int | None = None         # 恢复打乱后的听写位置
    photo_id: int | None = None          # 照片还在时恢复归属
    auto_corrected: bool = False
    original_text: str | None = None
    clip_key: str | None = None          # 与当前设置算出的一致且缓存有效才恢复 done


@app.post("/api/tasks/{tid}/words")
def add_word(tid: int, body: WordAdd, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    text = _clean_text(body.text.strip(), 100)
    if not text:
        raise HTTPException(400, "词语不能为空")
    if len(text) > 20:
        raise HTTPException(400, "词语太长了（最多 20 个字）")
    if body.pinyin is not None and not _valid_pinyin(body.pinyin, text):
        raise HTTPException(400, "拼音与词语字数对不上")
    # body 里 id 越界钳制（审查修复第4轮）：超 int64 绑 SQLite 变 500
    for v in (body.after_id, body.photo_id):
        if v is not None and not (0 <= v <= _MAX_SQLITE_ID):
            raise HTTPException(400, "请求参数不对，请刷新后重试")
    with mutation_guard(tid), db() as c:
        c.execute("BEGIN IMMEDIATE")
        task = _task_or_404(c, tid)
        if c.execute("SELECT COUNT(*) n FROM words WHERE task_id=?",
                     (tid,)).fetchone()["n"] >= MAX_WORDS_PER_TASK:
            raise HTTPException(400, f"一个听写最多 {MAX_WORDS_PER_TASK} 个词")
        if body.after_id is not None:
            if body.after_id == 0:
                pos = 0
            else:
                after = c.execute("SELECT sort_orig FROM words WHERE id=? AND task_id=?",
                                  (body.after_id, tid)).fetchone()
                if not after:
                    raise HTTPException(400, "插入位置不对，请刷新后重试")
                pos = after["sort_orig"] + 1
            c.execute("UPDATE words SET sort_orig=sort_orig+1 WHERE task_id=? AND sort_orig>=?",
                      (tid, pos))
        else:
            pos = c.execute("SELECT COALESCE(MAX(sort_orig),-1)+1 m FROM words WHERE task_id=?",
                            (tid,)).fetchone()["m"]
        # 手动加词不改词，但读音纠正（个人/共享）要生效；撤销恢复带
        # 明确读音时不查库，否则会标上假的 auto_corrected/original。
        wid = insert_word(c, tid, None, text, pos, user["id"],
                          apply_book="reading" if body.pinyin is None else False)
        settings = task_settings(task)
        inserted = c.execute("SELECT pinyin,auto_corrected,original_text"
                             " FROM words WHERE id=?", (wid,)).fetchone()
        final_py = body.pinyin if body.pinyin is not None else json.loads(
            inserted["pinyin"] or "[]")
        # 普通手动加词保留读音库命中的 auto 标记；撤销恢复用快照值。
        auto_flag = (1 if body.auto_corrected else 0) if body.pinyin is not None \
            else inserted["auto_corrected"]
        original = (_clean_text(body.original_text, 20)
                    if body.original_text else None) if body.pinyin is not None \
            else inserted["original_text"]
        photo_id = None
        if body.photo_id is not None and c.execute(
                "SELECT id FROM photos WHERE id=? AND task_id=?",
                (body.photo_id, tid)).fetchone():
            photo_id = body.photo_id
        # 恢复已生成状态必须验片段：key 与当前文本/读音/音色/语速算出
        # 的一致且缓存文件/模型有效，旧换代片段不能借撤销复活。
        status, restored_key = "pending", None
        if body.clip_key:
            expected = clip_key(text, final_py, settings["voice_id"], settings["speed"])
            row = c.execute("SELECT model FROM clip_cache WHERE cache_key=?",
                            (expected,)).fetchone()
            if (body.clip_key == expected and row and row["model"] == TTS_MODEL
                    and _mp3_file_ok(CLIP_DIR / f"{expected}.mp3")):
                status, restored_key = "done", expected
        selected = 1 if body.selected is None or body.selected else 0
        c.execute(
            "UPDATE words SET modified=1,selected=?,pinyin=?,repeat_override=?,"
            "pause_override=?,photo_id=?,auto_corrected=?,original_text=?,"
            "status=?,clip_key=? WHERE id=?",
            (selected, json.dumps(final_py, ensure_ascii=False),
             max(1, min(5, body.repeat_override))
             if body.repeat_override and body.repeat_override > 0 else None,
             _clean_pause(body.pause_override),
             photo_id, auto_flag, original, status, restored_key, wid))
        if body.sort_dict is not None and body.sort_dict >= 0:
            # apply_order 打乱时按 sort_dict 排：恢复原听写位置，
            # 不能把撤销回来的词甩到段末与已发清单对不上。超大值
            # 钳到词数上限量级（审查修复第4轮）：原值超 int64 入库
            # 会 OverflowError 变 500，钳制后仍排在段末语义不变。
            c.execute("UPDATE words SET sort_dict=? WHERE id=?",
                      (min(body.sort_dict, MAX_WORDS_PER_TASK), wid))
        if selected:
            mark_draft(c, tid)
        else:
            touch_expire(c, tid)
        apply_order(tid, settings, reshuffle=False, conn=c)
    return {"id": wid}


@app.delete("/api/words/{wid}")
def delete_word(wid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    w = get_word(user, wid)
    with mutation_guard(w["task_id"]), db() as c:
        c.execute("BEGIN IMMEDIATE")
        fresh = _word_or_404(c, wid, w["task_id"])
        c.execute("DELETE FROM words WHERE id=?", (wid,))
        renumber(c, w["task_id"])
        if fresh["selected"]:
            mark_draft(c, w["task_id"])
        else:
            touch_expire(c, w["task_id"])
        task = _task_or_404(c, w["task_id"])
        apply_order(w["task_id"], task_settings(task), reshuffle=False, conn=c)
    return {"ok": True}


@app.post("/api/words/{wid}/merge-next")
def merge_next(wid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    w0 = get_word(user, wid)
    with mutation_guard(w0["task_id"]), db() as c:
        c.execute("BEGIN IMMEDIATE")
        w = _word_or_404(c, wid, w0["task_id"])
        nxt = c.execute("SELECT * FROM words WHERE task_id=? AND sort_orig>? ORDER BY sort_orig LIMIT 1",
                        (w["task_id"], w["sort_orig"])).fetchone()
        if not nxt:
            raise HTTPException(400, "后面没有词语可合并")
        text = w["text"] + nxt["text"]
        if len(text) > 20:
            raise HTTPException(400, "合并后词语太长了")
        _, reading, _ = wordbook_lookup(user["id"], text, conn=c, apply_word=False)
        py = reading if reading and len(reading) == len(text) else auto_pinyin(text)
        # 任一半未勾选，合并词就不勾选，不能把老师排除的词悄悄读进去；
        # 单独设置两半一致才保留；自动纠正标记随旧词作废。
        selected = 1 if (w["selected"] and nxt["selected"]) else 0
        rep = w["repeat_override"] if w["repeat_override"] == nxt["repeat_override"] else None
        pause = w["pause_override"] if w["pause_override"] == nxt["pause_override"] else None
        c.execute("UPDATE words SET text=?,pinyin=?,polyphone=?,modified=1,status='pending',suspect=?,"
                  "selected=?,repeat_override=?,pause_override=?,auto_corrected=0,original_text=NULL"
                  " WHERE id=?", (text, json.dumps(py, ensure_ascii=False),
                   json.dumps(polyphone_info(text), ensure_ascii=False), int(is_suspect(text)),
                   selected, rep, pause, wid))
        c.execute("DELETE FROM words WHERE id=?", (nxt["id"],))
        renumber(c, w["task_id"])
        if w["selected"] or nxt["selected"]:
            mark_draft(c, w["task_id"])
        else:
            touch_expire(c, w["task_id"])
        task = _task_or_404(c, w["task_id"])
        apply_order(w["task_id"], task_settings(task), reshuffle=False, conn=c)
    return {"ok": True}


class SplitIn(BaseModel):
    at: int  # 在第 at 个字后拆分


@app.post("/api/words/{wid}/split")
def split_word(wid: int, body: SplitIn, authorization: str = Header(None)):
    user = current_user(authorization)
    w0 = get_word(user, wid)
    with mutation_guard(w0["task_id"]), db() as c:
        c.execute("BEGIN IMMEDIATE")
        w = _word_or_404(c, wid, w0["task_id"])
        if not (1 <= body.at < len(w["text"])):
            raise HTTPException(400, "拆分位置不对")
        a, b = w["text"][:body.at], w["text"][body.at:]
        c.execute("UPDATE words SET sort_orig=sort_orig+1 WHERE task_id=? AND sort_orig>?",
                  (w["task_id"], w["sort_orig"]))
        for text, pos in ((a, w["sort_orig"]), (b, w["sort_orig"] + 1)):
            _, reading, _ = wordbook_lookup(user["id"], text, conn=c, apply_word=False)
            py = reading if reading and len(reading) == len(text) else auto_pinyin(text)
            if pos == w["sort_orig"]:
                c.execute("UPDATE words SET text=?,pinyin=?,polyphone=?,modified=1,status='pending',"
                          "suspect=?,auto_corrected=0,original_text=NULL WHERE id=?",
                          (text, json.dumps(py, ensure_ascii=False),
                           json.dumps(polyphone_info(text), ensure_ascii=False),
                           int(is_suspect(text)), wid))
            else:
                # 第二半继承勾选/单独设置/照片归属，不能凭空被勾选进听写
                nid = insert_word(c, w["task_id"], w["photo_id"], text, pos, user["id"],
                                  apply_book="reading")
                c.execute("UPDATE words SET pinyin=?,modified=1,selected=?,repeat_override=?,"
                          "pause_override=?,auto_corrected=0,original_text=NULL WHERE id=?",
                          (json.dumps(py, ensure_ascii=False), w["selected"],
                           w["repeat_override"], w["pause_override"], nid))
        renumber(c, w["task_id"])
        if w["selected"]:
            mark_draft(c, w["task_id"])
        else:
            touch_expire(c, w["task_id"])
        task = _task_or_404(c, w["task_id"])
        apply_order(w["task_id"], task_settings(task), reshuffle=False, conn=c)
    return {"ok": True}


class WordOrder(BaseModel):
    word_ids: list[int] = []
    move_id: int | None = None  # 增量移动，理由同 PhotoOrder
    dir: int = 0


@app.post("/api/tasks/{tid}/words/order")
def word_order(tid: int, body: WordOrder, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    with mutation_guard(tid), db() as c:
        c.execute("BEGIN IMMEDIATE")
        task = _task_or_404(c, tid)
        rows = c.execute("SELECT id,selected FROM words WHERE task_id=?"
                         " ORDER BY sort_orig", (tid,)).fetchall()
        existing = [r["id"] for r in rows]
        if body.move_id is not None:
            if body.move_id not in existing or body.dir not in (-1, 1):
                raise HTTPException(400, "词语顺序不对，请刷新后重试")
            i = existing.index(body.move_id)
            j = i + body.dir
            body.word_ids = list(existing)
            if 0 <= j < len(existing):
                body.word_ids[i], body.word_ids[j] = body.word_ids[j], body.word_ids[i]
        elif sorted(body.word_ids) != sorted(existing) or len(set(body.word_ids)) != len(body.word_ids):
            raise HTTPException(400, "词语顺序不对，请刷新后重试")
        if body.word_ids != existing:
            for i, wid in enumerate(body.word_ids):
                c.execute("UPDATE words SET sort_orig=? WHERE id=? AND task_id=?", (i, wid, tid))
            # 只挪未勾选词、选中词相对顺序没变时，听写顺序/分段不变，
            # 旧导出仍代表当前清单，不回草稿。
            selected_ids = {r["id"] for r in rows if r["selected"]}
            if ([i for i in existing if i in selected_ids]
                    != [i for i in body.word_ids if i in selected_ids]):
                mark_draft(c, tid)
            else:
                touch_expire(c, tid)
            apply_order(tid, task_settings(task), reshuffle=False, conn=c)
    return {"ok": True}


@app.post("/api/tasks/{tid}/dedupe")
def dedupe(tid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    with mutation_guard(tid), db() as c:
        c.execute("BEGIN IMMEDIATE")
        task = _task_or_404(c, tid)
        words = c.execute("SELECT id,text FROM words WHERE task_id=? AND selected=1"
                          " ORDER BY sort_orig", (tid,)).fetchall()
        seen, removed = set(), 0
        for w in words:
            if w["text"] in seen:
                c.execute("UPDATE words SET selected=0 WHERE id=?", (w["id"],))
                removed += 1
            seen.add(w["text"])
        if removed:
            mark_draft(c, tid)
            apply_order(tid, task_settings(task), reshuffle=False, conn=c)
    return {"removed": removed}


@app.post("/api/tasks/{tid}/reshuffle")
def reshuffle(tid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    with mutation_guard(tid), db() as c:
        c.execute("BEGIN IMMEDIATE")
        task = _task_or_404(c, tid)
        settings = task_settings(task)
        settings["shuffle"] = True
        c.execute("UPDATE tasks SET settings=? WHERE id=?",
                  (json.dumps(settings, ensure_ascii=False), tid))
        mark_draft(c, tid)
        if task["owner_id"] == user["id"]:
            remember_settings_diff(c, user["id"], {"shuffle": True})
        apply_order(tid, settings, reshuffle=True, conn=c)
    return {"ok": True}


class SelectAllIn(BaseModel):
    selected: bool = True


@app.post("/api/tasks/{tid}/select-all")
def select_all(tid: int, body: SelectAllIn, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    with mutation_guard(tid), db() as c:
        c.execute("BEGIN IMMEDIATE")
        task = _task_or_404(c, tid)
        cur = c.execute("UPDATE words SET selected=? WHERE task_id=? AND selected<>?",
                        (1 if body.selected else 0, tid, 1 if body.selected else 0))
        if cur.rowcount:
            mark_draft(c, tid)
            apply_order(tid, task_settings(task), reshuffle=False, conn=c)
    return {"ok": True}


# ---------- 词语库 ----------
@app.get("/api/wordbook")
def list_wordbook(authorization: str = Header(None)):
    user = current_user(authorization)
    with db() as c:
        rows = c.execute(
            "SELECT wb.*, u.username FROM wordbook wb LEFT JOIN users u ON u.id=wb.owner_id"
            " WHERE wb.scope='shared' OR wb.owner_id=? OR ?='admin' ORDER BY wb.updated_at DESC",
            (user["id"], user["role"])).fetchall()
    return [dict(r) for r in rows]


@app.delete("/api/wordbook/{bid}")
def delete_wordbook(bid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    with db() as c:
        # 与升共享/改词记库串行：检查与删除同一事务，
        # 不能删掉刚被升为共享的词条后又被迟到升共享复活
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM wordbook WHERE id=?", (bid,)).fetchone()
        if not row:
            raise HTTPException(404, "词条不存在")
        if row["scope"] == "shared" and user["role"] != "admin":
            raise HTTPException(403, "共享词条只有管理员能删")
        if row["scope"] == "personal" and row["owner_id"] != user["id"] and user["role"] != "admin":
            raise HTTPException(403, "只能删自己的词条")
        c.execute("DELETE FROM wordbook WHERE id=?", (bid,))
    return {"ok": True}


@app.post("/api/wordbook/{bid}/promote")
def promote_wordbook(bid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    require_admin(user)
    with db() as c:
        # 串行化删旧共享+插新共享：并发升同一词不能留下两条共享词条，
        # 读到的个人词条内容也不能是删除/改动前的旧快照
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM wordbook WHERE id=?", (bid,)).fetchone()
        if not row:
            raise HTTPException(404, "词条不存在")
        c.execute("DELETE FROM wordbook WHERE scope='shared' AND kind=? AND wrong=?",
                  (row["kind"], row["wrong"]))
        c.execute("INSERT INTO wordbook(scope,owner_id,kind,wrong,correct,reading,created_by,created_at,updated_at)"
                  " VALUES('shared',NULL,?,?,?,?,?,?,?)",
                  (row["kind"], row["wrong"], row["correct"], row["reading"], user["id"], now(), now()))
    return {"ok": True}


# ---------- 音色 ----------
@app.get("/api/voices")
def voices(authorization: str = Header(None)):
    current_user(authorization)
    return VOICE_CANDIDATES


VOICES_CACHE_KEY = "voices_cache"
VOICES_CACHE_TTL = timedelta(days=7)


def _voices_cache():
    with db() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?",
                        (VOICES_CACHE_KEY,)).fetchone()
    if not row or not row["value"]:
        return None
    try:
        cache = json.loads(row["value"])
    except Exception:
        return None
    if not isinstance(cache, dict) or not isinstance(cache.get("voices"), list) \
            or not cache["voices"]:
        return None  # 坏缓存/空缓存当无缓存，不让老师没音色可用一周
    return cache


def _save_voices_cache(voices):
    payload = json.dumps({"updated_at": now(), "voices": voices}, ensure_ascii=False)
    with db() as c:
        c.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?)"
                  " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                  " updated_at=excluded.updated_at",
                  (VOICES_CACHE_KEY, payload, now()))


def _voices_fresh(cache):
    if not cache or not cache.get("updated_at"):
        return False
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(
            cache["updated_at"]) < VOICES_CACHE_TTL
    except Exception:
        return False


@app.get("/api/voices/all")
def voices_all(force: int = 0, authorization: str = Header(None)):
    """全部系统音色：优先读服务器缓存（7 天内），过期/无缓存才请求 MiniMax；
    刷新失败有旧缓存就返回旧的并标注 stale。force=1 手动刷新，仅管理员。"""
    user = current_user(authorization)
    if force and user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以手动刷新音色列表")
    cache = _voices_cache()
    if cache and _voices_fresh(cache) and not force:
        return {"voices": cache["voices"], "cached": True, "stale": False,
                "updated_at": cache["updated_at"]}
    # 刷新串行化：缓存过期时多端同时打开不能惊群打 MiniMax，
    # 慢的旧响应也不能后到覆盖新缓存。等锁后双检，别人刚刷完直接用。
    lock = _acquire_keyed("voices-refresh", timeout=75)
    if lock is None:
        if cache:
            return {"voices": cache["voices"], "cached": True, "stale": True,
                    "updated_at": cache.get("updated_at"),
                    "message": "音色列表正在刷新，正在使用旧缓存"}
        raise HTTPException(503, "音色列表正在刷新，请稍等几秒再试")
    try:
        return _voices_refresh(user, force)
    finally:
        _release_keyed("voices-refresh", lock)


def _voices_refresh(user, force):
    cache = _voices_cache()
    if cache and _voices_fresh(cache) and not force:
        return {"voices": cache["voices"], "cached": True, "stale": False,
                "updated_at": cache["updated_at"]}
    try:
        resp = _minimax_call("/v1/get_voice", {"voice_type": "system"}, timeout=60)
    except Exception as e:
        if cache:  # 刷新失败返回旧缓存，不让老师没音色可用
            return {"voices": cache["voices"], "cached": True, "stale": True,
                    "updated_at": cache.get("updated_at"),
                    "message": f"音色列表刷新失败，正在使用旧缓存：{e}"}
        if isinstance(e, QuotaError):
            raise HTTPException(429, "模型额度已用完，请稍后再试")
        raise HTTPException(502, f"获取音色列表失败：{e}")
    raw = resp.get("system_voice") if isinstance(resp.get("system_voice"), list) else []
    voices = [{"voice_id": v["voice_id"],
               "voice_name": v.get("voice_name") or v["voice_id"]}
              for v in raw if isinstance(v, dict)
              and isinstance(v.get("voice_id"), str) and v["voice_id"].strip()]
    if not voices:
        # 半成品响应（空列表）绝不能覆盖好缓存并新鲜一周
        if cache:
            return {"voices": cache["voices"], "cached": True, "stale": True,
                    "updated_at": cache.get("updated_at"),
                    "message": "音色列表刷新返回为空，正在使用旧缓存"}
        raise HTTPException(502, "获取音色列表失败：接口返回为空，请稍后重试")
    _save_voices_cache(voices)
    log_usage(user["id"], "voices", chars=0)
    return {"voices": voices, "cached": False, "stale": False, "updated_at": now()}


class VoicePreview(BaseModel):
    voice_id: str
    speed: float = 0.9


# 试听限速（审查修复第4轮）：每用户 30 次/5 分钟。老师逐个点选
# 音色试听远到不了这个量；脚本轮换音色/语速刷合成额度与片段磁盘
# 被封顶。缓存命中的试听也计数（口径简单可预期）。
_preview_hits = {}  # user_id -> [时间戳]
_preview_hits_lock = threading.Lock()
_PREVIEW_LIMIT, _PREVIEW_WINDOW = 30, 300


def _voice_whitelist():
    """可试听音色白名单：精选音色 + 已缓存的系统音色列表
    （审查修复第4轮）。任意编造 voice_id 原先可逐个合成刷额度/
    堆片段文件；不在名单直接 400 不调 MiniMax。系统列表还没缓存
    时只认精选（前端打开全部音色时会先拉 /api/voices/all 建缓存，
    之后全部系统音色可试听）；缓存过期但存在时仍认旧名单，
    不让老师因缓存过期试听不了已选音色。"""
    ids = {v["voice_id"] for v in VOICE_CANDIDATES}
    cache = _voices_cache()
    if cache:
        for v in cache["voices"]:
            if isinstance(v, dict) and isinstance(v.get("voice_id"), str):
                ids.add(v["voice_id"])
    return ids


@app.post("/api/voices/preview")
def voice_preview(body: VoicePreview, authorization: str = Header(None)):
    user = current_user(authorization)
    body.voice_id = body.voice_id.strip()
    if not body.voice_id or len(body.voice_id) > 100 \
            or _clean_text(body.voice_id, 100) != body.voice_id:
        raise HTTPException(400, "音色不对")
    if body.voice_id not in _voice_whitelist():
        raise HTTPException(400, "这个音色不在可选列表里，请刷新音色列表后重试")
    speed = _finite_float(body.speed)
    if speed is None:
        raise HTTPException(400, "语速不对")
    # 语速归一到 2 位小数：微抖动不能绕过缓存逐次重新合成烧额度
    body.speed = round(max(0.5, min(2.0, speed)), 2)
    now_ts = time.time()
    with _preview_hits_lock:
        hits = [t for t in _preview_hits.get(user["id"], [])
                if now_ts - t < _PREVIEW_WINDOW]
        if len(hits) >= _PREVIEW_LIMIT:
            _preview_hits[user["id"]] = hits
            raise HTTPException(429, "试听太频繁了，请等几分钟再试")
        hits.append(now_ts)
        _preview_hits[user["id"]] = hits
        if len(_preview_hits) > 1000:  # 表封顶，清过期用户条目
            for k in [k for k, v in _preview_hits.items()
                      if not any(now_ts - t < _PREVIEW_WINDOW for t in v)]:
                _preview_hits.pop(k, None)
    with op_guard(f"voice-preview:{user['id']}:{body.voice_id}:{body.speed}", "音色试听"):
        return _voice_preview(user, body)


def _voice_preview(user, body):
    last, attempts = None, 0
    for attempt in range(2):  # 可重试错误重试一次；额度/鉴权/参数不重试
        attempts += 1
        try:
            key, path, _ = get_or_make_clip(
                user["id"], PREVIEW_TEXT, None,
                body.voice_id, body.speed)
            return {"clip": f"/api/clips/{key}"}
        except QuotaError:
            raise HTTPException(429, "模型额度已用完或接口限流，请稍后再试")
        except Exception as e:
            last = e
            if not _retryable(e):
                break
            if attempt == 0:
                time.sleep(RETRY_DELAY)
    note = "（已自动重试一次）" if attempts > 1 else ""
    raise HTTPException(502, f"音色试听失败{note}：{_err_text(last)}")




def _clip_visible(user, key):
    """片段 key 是内容哈希、可计算：不能凭猜到词语+音色就取走
    别的老师私密听写的音频。只放行与本人可见听写有关的片段：
    词片段、该听写的片头/片尾、以及同音色语速的试听句。

    查询走索引（审查修复第4轮）：词片段按 words.clip_key 索引查
    并在 SQL 里判可见；片头/片尾/试听句的 key 由设置现算无法
    反查，只拉本人可见任务的 settings 列逐个算，不再整表拉
    全部任务（含不可见的）进内存。"""
    cond, args = _visible_tasks_sql(user, alias="t")
    with db() as c:
        if c.execute(
                "SELECT 1 FROM words w JOIN tasks t ON t.id=w.task_id"
                f" WHERE w.clip_key=? AND {cond} LIMIT 1",
                [key] + args).fetchone():
            return True
        cond2, args2 = _visible_tasks_sql(user)
        settings_rows = [r["settings"] for r in c.execute(
            f"SELECT settings FROM tasks WHERE {cond2}", args2)]
    for raw in settings_rows:
        try:
            st = clean_settings(json.loads(raw or "{}"))
        except (json.JSONDecodeError, TypeError):
            st = dict(DEFAULT_SETTINGS)
        for text in (st["intro_text"], st["outro_text"], PREVIEW_TEXT):
            if text and clip_key(text, None, st["voice_id"], st["speed"]) == key:
                return True
    return False


@app.get("/api/clips/{key}")
def clip_file(key: str, authorization: str = Header(None), token: str = None):
    user = current_user(authorization, token)
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        raise HTTPException(404, "片段不存在")
    path = CLIP_DIR / f"{key}.mp3"
    if not path.exists() or (user["role"] != "admin"
                             and not _clip_visible(user, key)):
        raise HTTPException(404, "片段不存在")
    return FileResponse(path, media_type="audio/mpeg")


# ---------- 生成 ----------
def _mark_word(word, status, clip_key_value=None):
    """只在词文本/读音未被改动时落状态，旧快照结果不能覆盖新编辑。"""
    py = word["pinyin"] if isinstance(word["pinyin"], list) else json.loads(word["pinyin"] or "[]")
    with db() as c:
        if clip_key_value is not None:
            cur = c.execute(
                "UPDATE words SET status=?,clip_key=? WHERE id=? AND text=? AND pinyin=?",
                (status, clip_key_value, word["id"], word["text"],
                 json.dumps(py, ensure_ascii=False)))
        else:
            cur = c.execute(
                "UPDATE words SET status=? WHERE id=? AND text=? AND pinyin=?",
                (status, word["id"], word["text"], json.dumps(py, ensure_ascii=False)))
        return cur.rowcount > 0


class _Fuse:
    """批量生成熔断：额度/鉴权/断网整批都会失败，确认后剩余词不再逐词打接口。"""
    def __init__(self):
        self._event = threading.Event()
        self._lock = threading.Lock()
        self.kind, self.message = "quota", None

    def is_set(self):
        return self._event.is_set()

    def trip(self, e):
        with self._lock:  # 并发熔断只认第一个，kind/message 不串话
            if not self._event.is_set():
                self.kind = getattr(e, "kind", "") or "quota"
                self.message = _err_text(e)
                self._event.set()


def _mark_word_safe(word, status, clip_key_value=None):
    """落状态失败（磁盘满/DB忙）只记日志不抛：一个词落不了状态
    不能拖垮整批生成、丢掉其余词的成败汇报。"""
    try:
        return _mark_word(word, status, clip_key_value)
    except Exception:
        log.exception("词状态落库失败 word_id=%s status=%s", word.get("id"), status)
        return False


def synth_one(user_id, word, settings, force=False, quota_event=None):
    """永不抛异常：任何单点失败都收敛为该词的 failed/quota 结果。"""
    try:
        return _synth_one(user_id, word, settings, force, quota_event)
    except Exception as e:
        log.exception("synth_one 未预期失败 word_id=%s", word.get("id"))
        _mark_word_safe(word, "failed")
        return {"id": word["id"], "status": "failed", "error": _err_text(e)[:200]}


def _synth_one(user_id, word, settings, force=False, quota_event=None):
    py = word["pinyin"] if isinstance(word["pinyin"], list) else json.loads(word["pinyin"] or "[]")
    key = clip_key(word["text"], py, settings["voice_id"], settings["speed"])
    try:
        cached = clip_cache_valid(key)
    except Exception:
        cached = False
    # 缓存可用先落 done：额度熔断不能把已生成/已缓存的词降级成 quota
    if not force and cached:
        _mark_word_safe(word, "done", key)
        return {"id": word["id"], "status": "done", "chars": 0}
    if quota_event is not None and quota_event.is_set():
        # 本批已熔断，剩余词直接标待续/失败，不再逐词打接口
        kind = getattr(quota_event, "kind", "quota")
        status = "quota" if kind == "quota" else "failed"
        _mark_word_safe(word, status)
        return {"id": word["id"], "status": status,
                "error": getattr(quota_event, "message", None)}
    last, attempts = None, 0
    for attempt in range(2):  # 可重试错误重试一次；额度/鉴权/参数/本地错误不重试
        attempts += 1
        try:
            key, path, chars = get_or_make_clip(
                user_id, word["text"], py, settings["voice_id"], settings["speed"],
                force=force and attempt == 0, quota_event=quota_event)
            if not _mark_word_safe(word, "done", key):
                # 落状态失败或词已被改：片段已在缓存，下次生成零额度恢复 done
                return {"id": word["id"], "status": "pending", "chars": chars,
                        "error": "片段已生成但状态保存失败，点继续生成即可恢复"}
            return {"id": word["id"], "status": "done", "chars": chars}
        except QuotaError as e:
            if quota_event is not None:
                quota_event.trip(e) if hasattr(quota_event, "trip") else quota_event.set()
            if force and cached:
                # 强制重新生成失败但旧片段完好：保留 done，不堵导出
                _mark_word_safe(word, "done", key)
                return {"id": word["id"], "status": "done", "kept_old": True,
                        "error": "额度已用完或接口限流，已保留旧音频，可正常导出"}
            _mark_word_safe(word, "quota")
            return {"id": word["id"], "status": "quota", "error": _err_text(e)}
        except Exception as e:
            last = e
            if not _retryable(e):
                break
            if attempt == 0:
                time.sleep(RETRY_DELAY)
    if isinstance(last, MiniMaxError) and last.fatal and quota_event is not None:
        quota_event.trip(last) if hasattr(quota_event, "trip") else quota_event.set()
    if force and cached:
        _mark_word_safe(word, "done", key)
        return {"id": word["id"], "status": "done", "kept_old": True,
                "error": f"重新生成失败，已保留旧音频，可正常导出：{_err_text(last)}"}
    _mark_word_safe(word, "failed")
    return {"id": word["id"], "status": "failed", "error": _err_text(last)[:200]}


@app.post("/api/tasks/{tid}/generate")
def generate(tid: int, body: dict = None, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)  # 先鉴权再占守卫：他人任务生成中也只回 404，不泄露状态
    with op_guard(f"task-heavy:{tid}", "批量生成"):
        return _generate(tid, body, authorization)


def _generate(tid: int, body: dict = None, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    with db() as c:
        # 设置/顺序/目标词同一事务快照，合成在事务外进行不占写锁
        c.execute("BEGIN IMMEDIATE")
        task = _task_or_404(c, tid)
        settings = task_settings(task)
        apply_order(tid, settings, reshuffle=False, conn=c)
        words = dictation_words(tid, conn=c)
        touch_expire(c, tid)
    if not words:
        raise HTTPException(400, "没有勾选词语，先勾选本次听写的词")
    only = (body or {}).get("word_ids")
    if only is not None and (not isinstance(only, list) or len(only) > 1000
                             or any(not isinstance(x, int) for x in only)):
        raise HTTPException(400, "word_ids 不对")
    targets = [w for w in words if not only or w["id"] in only]
    # 生成前额度预估提示
    est_chars = sum(len(w["text"]) * 2 for w in targets
                    if not clip_cache_valid(clip_key(w["text"], w["pinyin"],
                                                     settings["voice_id"], settings["speed"])))
    summary = usage_summary()
    warn = None
    if DAILY_CHAR_LIMIT and summary["today"].get("tts", {}).get("chars", 0) + est_chars > DAILY_CHAR_LIMIT:
        warn = "预计超过今日额度上限，可能生成到一半额度用完；已生成的会保留，可断点续生成"
    if WEEKLY_CHAR_LIMIT and summary["week"].get("tts", {}).get("chars", 0) + est_chars > WEEKLY_CHAR_LIMIT:
        warn = "预计超过本周额度上限，可能生成到一半额度用完；已生成的会保留，可断点续生成"
    started = time.time()
    log_event("generate_start", user, task_id=tid, target_count=len(targets))
    fuse = _Fuse()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(
            lambda w: synth_one(user["id"], w, settings, quota_event=fuse), targets))
    quota = [r for r in results if r["status"] == "quota"]
    # pending=片段已生成但状态落库失败，对老师同样算未完成、需继续生成
    failed = [r for r in results if r["status"] in ("failed", "pending")]
    log_event("generate_done", user, task_id=tid,
              done=sum(1 for r in results if r["status"] == "done"),
              failed=len(failed), quota=len(quota),
              fuse_kind=fuse.kind if fuse.is_set() else "",
              elapsed_s=round(time.time() - started, 1),
              level=logging.WARNING if (failed or quota) else logging.INFO)
    if quota:
        message = "模型额度已用完或接口限流，已生成的词保留，额度恢复后点「继续生成」即可（已完成的不重复合成）"
    elif fuse.is_set():
        message = (f"{fuse.message}。已生成的词保留，问题解决后点「继续生成」即可"
                   "（已完成的不重复合成）")
    else:
        message = None
    return {"done": sum(1 for r in results if r["status"] == "done"),
            "failed": failed, "quota": len(quota), "warn": warn,
            "message": message}


@app.post("/api/words/{wid}/regenerate")
def regenerate_word(wid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    w = get_word(user, wid)
    with op_guard(f"task-heavy:{w['task_id']}", "这个词的重新生成"):
        return _regenerate_word(wid, authorization, w["task_id"])


def _regenerate_word(wid, authorization, expected_task_id):
    user = current_user(authorization)
    w = get_word(user, wid)
    if w["task_id"] != expected_task_id:
        raise HTTPException(404, "词语不存在（可能已被删除，请刷新）")
    with db() as c:
        task = _task_or_404(c, w["task_id"])
    settings = task_settings(task)
    result = synth_one(user["id"], word_dict(w), settings, force=True)
    if result["status"] == "quota":
        raise HTTPException(429, "模型额度已用完或接口限流，请稍后再试")
    if result["status"] == "failed":
        raise HTTPException(502, f"重新生成失败：{result.get('error')}")
    with db() as c:
        # 真换了新片段才回草稿；失败保留旧音频时旧导出仍有效，不回草稿
        if w["selected"] and not result.get("kept_old"):
            mark_draft(c, w["task_id"])
        out = word_dict(c.execute("SELECT * FROM words WHERE id=?", (wid,)).fetchone())
        _reconcile_word_status([out], settings, _cache_models(c, [out], settings))
        # 附带任务有效状态：单字重新生成已把任务打回草稿时，前端必须
        # 立即显示待重新拼接，不能继续显示已生成（审查修复第2轮）
        out.update(_task_state_fields(c, _task_or_404(c, w["task_id"]), user))
    if result["status"] == "pending":
        # 片段已合成但状态没落库：不能回旧 done/旧 clip_key 让前端播旧音，
        # 明确报错，点继续生成零额度恢复。
        raise HTTPException(502, result.get("error")
                            or "片段已生成但状态保存失败，点继续生成即可恢复")
    if result.get("kept_old"):
        out["warn"] = result.get("error")
    return out


def _run_ffmpeg(args, tmp, timeout):
    """ffmpeg 统一入口：超时封顶防挂死占锁，失败清 tmp，输出必须是完整 MP3。"""
    try:
        # -nostats/-loglevel error：capture_output 全量缓冲 stderr，
        # 长拼接的进度日志能涨到 MB 级白占内存；只留错误供定位。
        # subprocess.run 超时时杀子进程并等待回收，不留僵尸。
        subprocess.run(["ffmpeg", "-y", "-nostats", "-loglevel", "error",
                        *args, str(tmp)],
                       check=True, capture_output=True, timeout=timeout)
        # 输出逐帧完整才算成功：只查头会把截断的拼接结果当成品
        try:
            out_ok = _mp3_frames_ok(tmp.read_bytes())
        except OSError:
            out_ok = False
        if not out_ok:
            raise subprocess.CalledProcessError(1, "ffmpeg", stderr=b"output invalid")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _touch_file_if_stale(path):
    """静音/trim 文件命中时刷新 mtime（片段淘汰的「最近使用」依据）。

    超过 1 天未刷新才 utime，避免每次拼接都写元数据；best effort。
    只用于静音/trim——片段本体 mtime 是 trim 版本号，绝不能动。"""
    try:
        if time.time() - path.stat().st_mtime > 86400:
            os.utime(path)
    except OSError:
        pass


def _replace_tmp(tmp, path):
    try:
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)  # 替换失败不留 tmp 孤儿（审查第1轮）
        raise


def silence_mp3(seconds):
    key = f"silence-{seconds:.2f}"
    path = CLIP_DIR / f"{hashlib.sha256(key.encode()).hexdigest()[:32]}.mp3"
    if not _mp3_file_ok(path):  # 零字节/损坏静音不能永久毒化拼接
        with _keyed_lock(f"ffmpeg:{path.name}"):  # 跨任务并发只生成一份
            if not _mp3_file_ok(path):
                tmp = path.with_suffix(f".{threading.get_ident()}.tmp.mp3")
                _run_ffmpeg(["-f", "lavfi", "-i", "anullsrc=r=32000:cl=mono",
                             "-t", str(seconds), "-codec:a", "libmp3lame",
                             "-b:a", "64k"], tmp, timeout=60)
                _replace_tmp(tmp, path)
    _touch_file_if_stale(path)
    return path


def _trim_path(path):
    """trim 文件名带片段版本（mtime 纳秒+大小）：片段被重新合成替换后
    自动换新 trim 名，旧 trim 不删除——另一任务的导出拼接可能正引用它，
    删了拼接报缺文件；留着则拼接用导出开始时的音频快照，不失败。
    旧 trim 由启动清扫/片段淘汰回收。"""
    st = path.stat()
    return path.with_name(f"{path.stem}-trim-{st.st_mtime_ns}-{st.st_size}.mp3")


def trim_clip(path):
    """去掉合成片段头尾静音，使插入间隔精确。"""
    out = _trim_path(path)
    if not _mp3_file_ok(out):
        with _keyed_lock(f"ffmpeg:{out.name}"):
            if not _mp3_file_ok(out):
                tmp = out.with_suffix(f".{threading.get_ident()}.tmp.mp3")
                _run_ffmpeg(["-i", str(path), "-af",
                             "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,"
                             "areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,areverse",
                             "-codec:a", "libmp3lame", "-b:a", "64k"], tmp, timeout=60)
                _replace_tmp(tmp, out)
    _touch_file_if_stale(out)
    return out


def splice(segment_words, settings, intro_text, outro_text, user_id, out_path):
    parts = []  # (path, repeats handled by listing)
    def add_clip(text, py=None):
        key, path, _ = get_or_make_clip(user_id, text, py, settings["voice_id"], settings["speed"])
        return trim_clip(path)
    seq = []

    def add_silence(seconds):
        if seconds and seconds > 0:
            seq.append(silence_mp3(seconds))

    if settings["intro_on"] and intro_text and intro_text.strip():
        seq.append(add_clip(intro_text))
        add_silence(settings["intro_gap"])
    for w in segment_words:
        clip = trim_clip(CLIP_DIR / f"{w['clip_key']}.mp3")
        rep = w["repeat_override"] or settings["repeat"]
        pause = w["pause_override"] if w["pause_override"] is not None else settings["gap_after"]
        if settings.get("long_word_extra") and len(w["text"]) >= 4 and w["pause_override"] is None:
            pause += 3
        for i in range(rep):
            seq.append(clip)
            if i < rep - 1:
                add_silence(settings["gap_between"])
        add_silence(pause)
    if settings["outro_on"] and outro_text and outro_text.strip():
        add_silence(settings["outro_gap"])
        seq.append(add_clip(outro_text))
    list_file = out_path.with_suffix(f".{threading.get_ident()}.txt")
    tmp_out = out_path.with_suffix(f".{threading.get_ident()}.tmp.mp3")
    try:
        # 列表文件写也要在 try 内：写一半失败（磁盘满）原先在 try 外
        # 留孤儿 .txt，finally 的清理够不着它（审查第1轮）
        list_file.write_text("".join(f"file '{p}'\n" for p in seq))
        # 先拼到 tmp 成功才原子替换：中途失败/进程被杀不留半成品导出文件
        _run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(list_file),
                     "-af", "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=32000",
                     "-ac", "1", "-codec:a", "libmp3lame",
                     "-b:a", f"{EXPORT_BITRATE_KBPS}k"],
                    tmp_out, timeout=max(120, min(600, 30 + len(seq) * 2)))
        tmp_out.replace(out_path)
    finally:
        list_file.unlink(missing_ok=True)
        tmp_out.unlink(missing_ok=True)


@app.post("/api/tasks/{tid}/export")
def export_task(tid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)  # 先鉴权再占守卫/名额，不泄露他人任务状态
    # 同一听写并发拼接只跑一份；全局拼接名额排队期间不占任务锁，
    # 其他设备的短编辑/改名不用等拼接队列（审查第3轮）。
    with op_guard(f"export:{tid}", "拼接导出"), _splice_sem, \
            op_guard(f"task-heavy:{tid}", "拼接导出"):
        return _export_task(tid, authorization)


def _export_task(tid: int, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid, write=True)
    with db() as c:
        # 设置/顺序/目标词/旧导出同一事务快照，拼接在事务外进行
        c.execute("BEGIN IMMEDIATE")
        task = _task_or_404(c, tid)
        settings = task_settings(task)
        apply_order(tid, settings, reshuffle=False, conn=c)
        words = dictation_words(tid, conn=c)
        old_exports = [dict(r) for r in c.execute(
            "SELECT id,filename FROM exports WHERE task_id=?", (tid,))]
    if not words:
        raise HTTPException(400, "没有勾选词语")
    not_done = [w["text"] for w in words if w["status"] != "done"
                or w["clip_key"] != clip_key(w["text"], w["pinyin"],
                                              settings["voice_id"], settings["speed"])
                or not clip_cache_valid(w["clip_key"])]
    if not_done:
        raise HTTPException(400, f"还有 {len(not_done)} 个词未生成成功（如「{not_done[0]}」），"
                                 "先点生成/继续生成，失败的词改好后单个重新生成")
    started = time.time()
    log_event("export_start", user, task_id=tid, word_count=len(words))
    segments = {}
    for w in words:
        segments.setdefault(w["segment_no"], []).append(w)
    date_str = f"{_today_cn().month}月{_today_cn().day}日"
    safe_title = _clean_text(re.sub(r"[\\/:*?\"<>|]", "", task["title"]), 100)
    exports = []
    new_files = []
    try:
        # 先把各段全部拼完，再一个事务落库：拼接期间其他设备只能看到
        # 旧导出，不能看到新旧混合的半成品导出列表。
        staged = []
        for seg in sorted(segments):
            suffix = f"-第{seg}段" if len(segments) > 1 else ""
            intro = (settings["intro_text"] + (f"，第{seg}段" if len(segments) > 1 else "")
                     if settings["intro_text"].strip() else "")
            fname = f"{tid}-{secrets.token_hex(4)}.mp3"
            new_files.append(EXPORT_DIR / fname)  # 拼接/落库任一步失败都要回滚此文件
            splice(segments[seg], settings, intro, settings["outro_text"],
                   user["id"], EXPORT_DIR / fname)
            # 落库前 ffprobe+帧扫描验成品（审查修复第5轮）：验不过
            # 按拼接失败处理，旧导出保留，不把坏文件标成已生成
            if not _probe_export_ok(EXPORT_DIR / fname):
                raise subprocess.CalledProcessError(
                    1, "ffprobe", stderr=b"export verify failed")
            staged.append((seg, fname, f"{date_str}-{safe_title}{suffix}.mp3"))
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            _task_or_404(c, tid)
            for seg, fname, display in staged:
                cur = c.execute("INSERT INTO exports(task_id,filename,segment_no,created_at,word_count)"
                                " VALUES(?,?,?,?,?)", (tid, fname, seg, now(), len(segments[seg])))
                fpath = EXPORT_DIR / fname
                exports.append({"id": cur.lastrowid, "segment_no": seg,
                                "display_name": display, "missing": False,
                                "corrupt": False,
                                "size_bytes": fpath.stat().st_size
                                if fpath.exists() else 0,
                                "word_count": len(segments[seg])})
            for old_e in old_exports:
                c.execute("DELETE FROM exports WHERE id=?", (old_e["id"],))
            c.execute("UPDATE tasks SET status='exported',updated_at=? WHERE id=?",
                      (now(), tid))
            touch_expire(c, tid)
    except Exception as e:
        # 中途失败只回滚本次新文件，旧导出记录/文件保持可用
        for p in new_files:
            _unlink_best_effort(p)
        if isinstance(e, QuotaError):
            log_event("export_quota", user, level=logging.WARNING, task_id=tid,
                      elapsed_s=round(time.time() - started, 1))
            raise HTTPException(429, "片头片尾合成时额度已用完或接口限流，已保留旧导出，请稍后再导出")
        if isinstance(e, MiniMaxError):
            log_event("export_failed", user, level=logging.ERROR, task_id=tid,
                      elapsed_s=round(time.time() - started, 1),
                      error_type=type(e).__name__)
            raise HTTPException(502, f"片头片尾合成失败，已保留旧导出：{_err_text(e)}")
        if isinstance(e, (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError)):
            stderr = getattr(e, "stderr", None) or b""
            if isinstance(stderr, str):
                stderr = stderr.encode(errors="replace")
            log.error("export ffmpeg failed task=%s err=%s stderr=%s", tid,
                      type(e).__name__, stderr.decode(errors="replace")[-500:])
            log_event("export_failed", user, level=logging.ERROR, task_id=tid,
                      elapsed_s=round(time.time() - started, 1))
            raise HTTPException(500, "音频拼接失败，已保留旧导出，请重试；如反复出现请告诉管理员")
        raise
    for old_e in old_exports:  # DB 提交后再删旧文件，删失败留孤儿待启动清理
        _unlink_best_effort(EXPORT_DIR / old_e["filename"])
    log_event("export_done", user, task_id=tid, segments=len(exports),
              elapsed_s=round(time.time() - started, 1))
    return {"exports": exports}


@app.get("/api/exports/{eid}/file")
def export_file(eid: int, name: str = "", inline: int = 0,
                authorization: str = Header(None), token: str = None):
    # 鉴权在返回文件之前完成：带 Range 头也必须先过 current_user +
    # get_task 可见性，Range 只是让 FileResponse 回 206 分段字节，
    # 拖进度不整文件重下（4Mbps 下整段播放/拖动都靠它）。
    user = current_user(authorization, token)
    with db() as c:
        row = c.execute("SELECT * FROM exports WHERE id=?", (eid,)).fetchone()
    if not row:
        raise HTTPException(404, "音频不存在")
    get_task(user, row["task_id"])
    path = EXPORT_DIR / row["filename"]
    if not path.exists():
        raise HTTPException(410, "音频已过期清理，可按原清单重新生成导出")
    if not _export_file_ok(path):
        raise HTTPException(410, "音频文件已损坏，请打开听写到第 5 步重新拼接后再播放下载")
    safe_name = _clean_text(
        re.sub(r"[\\/:*?\"<>|]", "", pathlib.Path(name).name), 116)
    if not safe_name.lower().endswith(".mp3"):
        safe_name = (safe_name or "听写音频") + ".mp3"
    if inline:
        # 页内整段播放：inline 让浏览器直接播（iOS 对 attachment 更容易
        # 拦截/下载），下载按钮不带 inline 仍是 attachment 保存文件
        return FileResponse(path, media_type="audio/mpeg", headers={
            "Content-Disposition":
                f"inline; filename*=utf-8''{_url_quote(safe_name)}"})
    return FileResponse(path, media_type="audio/mpeg", filename=safe_name)


@app.get("/api/tasks/{tid}/wordlist.txt")
def wordlist_text(tid: int, with_pinyin: int = 1, authorization: str = Header(None)):
    user = current_user(authorization)
    get_task(user, tid)  # 只读查看者也能导出清单，绝不能顺手改库里顺序/分段
    with db() as c:
        c.execute("BEGIN")  # 设置与词语同一快照，清单分段不能与设置脱节
        task = _task_or_404(c, tid)
        settings = task_settings(task)
        words = dictation_words(tid, conn=c)
    # 分段号按原顺序排名现算，与导出拼接（apply_order 后）口径一致
    seg_of = {}
    seg_size = int(settings.get("segment_size") or 40) if settings.get("segment_on") else 10 ** 9
    for i, w in enumerate(sorted(words, key=lambda x: x["sort_orig"])):
        seg_of[w["id"]] = i // seg_size + 1
    lines = [f"{_clean_text(task['title'], 100)} 词语清单（共{len(words)}词，与听写音频同序）", ""]
    seg = None
    for i, w in enumerate(words, 1):
        if settings.get("segment_on") and seg_of[w["id"]] != seg:
            seg = seg_of[w["id"]]
            lines.append(f"—— 第{seg}段 ——")
        py = " ".join(w["pinyin"]) if with_pinyin else ""
        lines.append(f"{i}. {w['text']}" + (f"（{py}）" if py else ""))
    # UTF-8 BOM + charset：手机浏览器/微信打开 txt 时不再按 GBK 猜编码乱码
    return PlainTextResponse("\ufeff" + "\n".join(lines),
                             media_type="text/plain; charset=utf-8")


# ---------- 清理与静态托管 ----------
_cleanup_lock = threading.Lock()


def _referenced_clip_keys(c):
    """仍被任务引用的片段 key 全集（淘汰时绝不能删，删了要重新合成耗额度）。

    包括：词行存的 clip_key、按任务当前音色/语速现算的词期望 key
    （词待生成但缓存可复用、换回原音色等情形）、片头/片尾（含分段
    「第N段」变体）与同音色语速的试听句。只算文件未过期的任务：
    任务过期清理后 files_expire_at 置空、词 clip_key 置空，片段引用
    随之解除、按年龄淘汰（与照片/导出同为 30 天保留口径）；老师
    复活旧任务编辑会顺延过期时间，引用自动恢复，片段若已被淘汰
    重新生成即可。"""
    tasks = {}
    for t in c.execute("SELECT id,settings FROM tasks"
                       " WHERE files_expire_at IS NOT NULL AND files_expire_at>=?",
                       (now(),)):
        try:
            tasks[t["id"]] = clean_settings(json.loads(t["settings"] or "{}"))
        except (json.JSONDecodeError, TypeError):
            tasks[t["id"]] = dict(DEFAULT_SETTINGS)
    keys, selected = set(), {}
    for w in c.execute(
            "SELECT task_id,text,pinyin,clip_key,selected FROM words"
            " WHERE task_id IN (SELECT id FROM tasks"
            "  WHERE files_expire_at IS NOT NULL AND files_expire_at>=?)",
            (now(),)):
        if w["clip_key"] and w["task_id"] in tasks:
            keys.add(w["clip_key"])
        if w["selected"]:
            selected[w["task_id"]] = selected.get(w["task_id"], 0) + 1
        st = tasks.get(w["task_id"])
        if st:
            try:
                py = json.loads(w["pinyin"] or "[]")
            except (json.JSONDecodeError, TypeError):
                py = None
            keys.add(clip_key(w["text"], py, st["voice_id"], st["speed"]))
    for tid, st in tasks.items():
        seg_count = 1
        if st.get("segment_on") and selected.get(tid):
            seg_count = -(-selected[tid] // int(st["segment_size"]))
        for text in (st["intro_text"], st["outro_text"], PREVIEW_TEXT):
            if text and text.strip():
                keys.add(clip_key(text, None, st["voice_id"], st["speed"]))
        if st["intro_text"].strip():
            for seg in range(1, seg_count + 1):
                keys.add(clip_key(f"{st['intro_text']}，第{seg}段", None,
                                  st["voice_id"], st["speed"]))
    return keys


def _evict_stale_clips(limit=500):
    """片段缓存定期淘汰（审查第1轮）：原先 clip 文件与 clip_cache 行
    永不淘汰，换音色/改词/试听各种音色留下的片段无限堆积。

    口径与音频保留一致（RETENTION_DAYS，默认 30 天）：
    - 被任务引用的片段（见 _referenced_clip_keys）永不删；
    - 无引用且「最近使用」超过保留期的才删：clip_cache.created_at
      在合成与缓存命中时刷新（_touch_clip_cache），近期试听的音色
      片段不会被删、不用重新合成；
    - 无 DB 行的孤儿片段（读音换代旧 key、静音文件）按文件 mtime
      判年龄，静音/trim 命中时刷新 mtime，正在用的不会被删；
    - trim 文件按自身 mtime 淘汰（删了下次拼接 ffmpeg 重生成，
      不耗合成额度），与片段本体是否保留无关；
    - 正在合成的片段（clip 锁被占）本轮跳过；单轮最多删 limit 个，
      存量积压分多轮排空，不长时间占清理锁。
    挂在 cleanup_expired 时机：启动时 + 列表触发的 6 小时机会性清理。"""
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    cutoff_iso, cutoff_ts = cutoff_dt.isoformat(), cutoff_dt.timestamp()
    removed = 0
    with db() as c:
        referenced = _referenced_clip_keys(c)
        stale = [r["cache_key"] for r in c.execute(
            "SELECT cache_key FROM clip_cache"
            " WHERE created_at IS NULL OR created_at<?"
            " ORDER BY COALESCE(created_at,'')", (cutoff_iso,))]
    for key in stale:
        if removed >= limit:
            break
        if key in referenced or not re.fullmatch(r"[0-9a-f]{32}", key or ""):
            continue
        path = CLIP_DIR / f"{key}.mp3"
        try:
            if path.exists() and path.stat().st_mtime >= cutoff_ts:
                continue  # 文件刚被重写（行时间旧但文件新），下轮再判
        except OSError:
            continue
        lock = _acquire_keyed(f"clip:{key}", timeout=0)
        if lock is None:
            continue  # 正在合成/重新生成，本轮跳过
        try:
            with db() as c:
                # 锁内复验：列出后可能刚被命中刷新或被词引用上
                row = c.execute("SELECT created_at FROM clip_cache"
                                " WHERE cache_key=?", (key,)).fetchone()
                if row and row["created_at"] and row["created_at"] >= cutoff_iso:
                    continue
                if c.execute("SELECT 1 FROM words WHERE clip_key=? LIMIT 1",
                             (key,)).fetchone():
                    continue
                c.execute("DELETE FROM clip_cache WHERE cache_key=?", (key,))
            _unlink_best_effort(path)
            for trim in CLIP_DIR.glob(f"{key}-trim*.mp3"):
                _unlink_best_effort(trim)
            removed += 1
        finally:
            _release_keyed(f"clip:{key}", lock)
    # 无 DB 行的孤儿片段/静音/trim：只认 mtime 年龄，近期文件一律不动
    with db() as c:
        known = {r["cache_key"] for r in c.execute("SELECT cache_key FROM clip_cache")}
    for p in CLIP_DIR.iterdir():
        if removed >= limit:
            break
        if not p.is_file() or p.suffix != ".mp3" or ".tmp" in p.name:
            continue  # tmp 是进行中合成/拼接的半成品，只归启动清扫
        stem = p.name[:-4]
        is_trim = "-trim" in stem
        if not is_trim and (stem in known or stem in referenced
                            or not re.fullmatch(r"[0-9a-f]{32}", stem)):
            continue
        try:
            if p.stat().st_mtime >= cutoff_ts:
                continue
        except OSError:
            continue
        _unlink_best_effort(p)
        removed += 1
    if removed:
        log_event("clips_evicted", count=removed)
    return removed


def _archive_old_usage():
    """用量明细归档（审查修复第4轮）：界面只看近 30 天，明细无限
    堆积让用量查询与备份越来越大。超过 400 天的按月/用户/种类
    汇总进 usage_log_archive 后删明细，同一事务内完成不丢数；
    归档表保留长期总量可查。挂 cleanup_expired 时机。"""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        cur = c.execute(
            "INSERT INTO usage_log_archive(month,user_id,kind,chars,calls)"
            " SELECT substr(created_at,1,7), COALESCE(user_id,0), kind,"
            " COALESCE(SUM(chars),0), COALESCE(SUM(calls),0) FROM usage_log"
            " WHERE created_at<? GROUP BY 1,2,3"
            " ON CONFLICT(month,user_id,kind) DO UPDATE SET"
            " chars=chars+excluded.chars, calls=calls+excluded.calls",
            (cutoff,))
        n = c.execute("DELETE FROM usage_log WHERE created_at<?",
                      (cutoff,)).rowcount
    if n:
        log_event("usage_archived", count=n)
    return n


def cleanup_expired():
    # 多端同时打开历史列表不能并发重复清理同一批任务
    if not _cleanup_lock.acquire(blocking=False):
        return
    try:
        with db() as c:
            task_ids = [t["id"] for t in c.execute(
                "SELECT id FROM tasks WHERE files_expire_at<?", (now(),))]
        for tid in task_ids:
            # 逐任务隔离：一个文件删不掉/一个任务出错，不能阻断其余清理与启动
            try:
                # 与生成/导出/识别/删除/短编辑同一把任务锁：正在操作的
                # 任务本轮跳过（过期时间保留，下轮再清），绝不能在导出
                # 拼接途中删旧导出、把词打回待生成。
                with op_guard(f"task-heavy:{tid}", "过期清理"):
                    with db() as c:
                        c.execute("BEGIN IMMEDIATE")
                        row = c.execute(
                            "SELECT files_expire_at FROM tasks WHERE id=?",
                            (tid,)).fetchone()
                        # 锁内复验：列出后老师可能已生成/编辑顺延了过期时间
                        if not row or not row["files_expire_at"] \
                                or row["files_expire_at"] >= now():
                            continue
                        files = [(PHOTO_DIR / r["filename"]) for r in c.execute(
                            "SELECT filename FROM photos WHERE task_id=?", (tid,))]
                        files += [(EXPORT_DIR / r["filename"]) for r in c.execute(
                            "SELECT filename FROM exports WHERE task_id=?", (tid,))]
                        c.execute("DELETE FROM exports WHERE task_id=?", (tid,))
                        c.execute("UPDATE photos SET status='expired' WHERE task_id=?", (tid,))
                        c.execute("UPDATE words SET status='pending',clip_key=NULL WHERE task_id=?", (tid,))
                        # 导出文件已删，任务不能再显示「已导出」
                        c.execute("UPDATE tasks SET files_expire_at=NULL,status='draft' WHERE id=?", (tid,))
                    for p in files:
                        _unlink_best_effort(p)
            except HTTPException:
                continue  # 任务正被操作，本轮跳过
            except Exception:
                log.exception("过期清理失败 task=%s（下次继续）", tid)
        # 片段缓存淘汰挂同一清理时机（启动+6 小时机会性），
        # 失败只记日志、下轮再清，不能阻断任务过期清理的结果
        try:
            _evict_stale_clips()
        except Exception:
            log.exception("片段缓存淘汰失败（下次继续）")
        try:
            _archive_old_usage()
        except Exception:
            log.exception("用量归档失败（下次继续）")
    finally:
        _cleanup_lock.release()


def sweep_orphans():
    """启动时清扫进程被杀/磁盘满留下的半成品：片段 tmp、无 DB 记录的照片/导出。
    单进程部署且在对外服务前执行，不会误删进行中的操作。"""
    removed = 0
    for p in CLIP_DIR.glob("*.tmp*"):
        _unlink_best_effort(p)
        removed += 1
    # 旧版本 trim（片段已重新合成/旧命名）回收；当前版本 trim 保留
    for p in CLIP_DIR.glob("*-trim*.mp3"):
        base = p.name.split("-trim")[0]
        clip = CLIP_DIR / f"{base}.mp3"
        try:
            current = clip.exists() and p.name == _trim_path(clip).name
        except OSError:
            current = False
        if not current:
            _unlink_best_effort(p)
            removed += 1
    with db() as c:
        photo_names = {r["filename"] for r in c.execute("SELECT filename FROM photos")}
        export_names = {r["filename"] for r in c.execute("SELECT filename FROM exports")}
    for d, keep in ((PHOTO_DIR, photo_names), (EXPORT_DIR, export_names)):
        for p in d.iterdir():
            if p.is_file() and p.name not in keep:
                _unlink_best_effort(p)
                removed += 1
    if removed:
        log_event("orphans_swept", count=removed)
    return removed


# XMP 标记（审查修复第4轮）：JPEG 的 XMP 在 APP1 段里，Pillow 的
# info/getexif 都看不见，原先只查 EXIF/ICC/comment/text 会漏剥，
# XMP 里同样能带 GPS/设备/拍摄时间。按原始字节标记检测，
# JPEG/PNG/WebP 通用；重编码（clean_upload_image）不带任何
# 元数据参数，XMP 随之丢弃。误报只是多重编码一次，无害。
_XMP_MARKERS = (b"http://ns.adobe.com/xap/1.0/", b"<x:xmpmeta",
                b"XML:com.adobe.xmp")


def _photo_has_metadata(path):
    """存量照片元数据探查：EXIF/ICC/comment/文本/XMP 任一命中。
    探查占解码名额（getexif 可能触发解码），调用后名额已释放，
    重编码时 clean_upload_image 自己再占，不嵌套持有防自死锁。"""
    from PIL import Image
    with _image_decode_sem, Image.open(path) as img:
        if bool(img.getexif()) or bool(getattr(img, "text", None)):
            return True
        info_keys = {str(k).lower() for k in img.info}
        if info_keys & {"exif", "icc_profile", "comment", "xmp", "iptc"}:
            return True
        if any(img.info.get(k) for k in ("exif", "icc_profile", "comment")):
            return True
    raw = path.read_bytes()
    return any(m in raw for m in _XMP_MARKERS)


def strip_photo_metadata():
    """存量照片（剥元数据修复前上传）启动时一次性清理
    EXIF/ICC/文本/XMP 元数据。只重写确实带元数据的，正常照片
    不动、不反复降质；清理失败保留原图并记日志，下次启动再试，
    绝不因剥元数据丢照片。"""
    cleaned = 0
    for path in PHOTO_DIR.iterdir():
        ext = path.suffix.lower()
        if not path.is_file() or ext not in (".jpg", ".png", ".webp"):
            continue
        try:
            if not _photo_has_metadata(path):
                continue
            data = clean_upload_image(path.read_bytes(), ext)
            tmp = path.with_suffix(".strip.tmp" + ext)
            try:
                tmp.write_bytes(data)
                tmp.replace(path)  # 原子替换，失败原图完好
            except BaseException:
                tmp.unlink(missing_ok=True)  # 写/替换失败不留 tmp 孤儿
                raise
            cleaned += 1
        except Exception:
            log.exception("存量照片元数据清理失败（原图保留）%s",
                          _log_safe(path.name))
    if cleaned:
        log_event("photo_metadata_stripped", count=cleaned)
    return cleaned


@app.on_event("startup")
def startup():
    init_db()
    # 数据目录含照片/DB/主密钥：收紧到仅服务账号可读（best effort）
    for d in (DATA, LOG_DIR, PHOTO_DIR, CLIP_DIR, EXPORT_DIR):
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    for f in (DB_PATH, LOG_FILE):
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
    # 清理失败不能让服务起不来：记日志，下次启动/列表时再清
    for fn in (cleanup_expired, sweep_orphans, strip_photo_metadata):
        try:
            fn()
        except Exception:
            log.exception("startup %s failed", fn.__name__)


@app.get("/api/health")
def health():
    return {"ok": True}


FRONTEND_DIST = ROOT / "frontend" / "dist"
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "接口不存在"})
        return FileResponse(FRONTEND_DIST / "index.html")
else:
    @app.get("/")
    def root():
        return {"message": "前端未构建：cd frontend && npm install && npm run build"}
