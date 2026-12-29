# 词语听写音频工具

六年级语文老师拍照识别词语表、校对清单（带拼音声调、多音字改读音、改词），
逐词 AI 合成、程序拼接成听写音频 MP3，转发家长微信群。

- 结构：前端 Vue 3（手机浏览器优先）+ 后端 Python FastAPI + SQLite，
  一个后端服务同时托管前端静态页面与 API
- 当前版本：v1.2.1

## 目录结构

```
backend/    FastAPI 后端（app.py 单文件）+ create_admin.py 备用建号 + test_*.py 回归测试
frontend/   Vue 3 前端（src/App.vue），构建产物由后端托管
deploy/     systemd unit 与 Caddy 反代示例
Dockerfile  Docker 部署
data/       运行时数据（SQLite/照片/音频/主密钥），不入仓库，备份拷整个目录
```

## 本地启动

```bash
# 后端依赖
pip install -r backend/requirements.txt
# 前端构建（只需一次，改前端后重跑）
cd frontend && npm install && npm run build && cd ..
# 启动
uvicorn backend.app:app --host 0.0.0.0 --port 8000 --no-access-log
```

> `--no-access-log` 不要去掉：照片/音频/日志链接的 URL 里带令牌，
> uvicorn 访问日志会把完整 URL（含令牌）写进日志文件。
> 也不要加 `--workers` 多进程：防连点互斥、登录限流、过期清理都是
> 进程内状态，单进程足够支撑几位老师，多开会让互斥失效。

打开 http://127.0.0.1:8000：首次使用（还没有任何账号）页面会显示「首次设置」，
在页面创建第一个管理员账号（密码至少 8 位），自动登录后到「管理」页
填写 MiniMax key、创建老师账号，全程不用命令行。
公网部署建议先设环境变量 `SETUP_TOKEN=<随机长串>`：首次设置页会多出
令牌输入框，没有令牌的人抢先建不了管理员；建完后可去掉该变量
（入口在建号后本就失效）。不设则沿用旧口径，现有部署不受影响。
`backend/create_admin.py` 保留作备用（忘记管理员密码时在服务器上重置/建号），
密码交互输入或用 `CREATE_ADMIN_PASSWORD` 环境变量传入，不要写在命令行里。
本地开发未填 key 时，后端会尝试安全保险库代理注入（custom.minimax，仅限本机开发环境）。

## 环境变量

| 变量 | 说明 | 默认 |
|---|---|---|
| `MINIMAX_API_KEY` | MiniMax 国内站 key（可选；不设则管理员在「管理」页填写，加密存数据库。环境变量优先级更高） | 无 |
| `MINIMAX_HOST` | 接口域名 | `api.minimaxi.com` |
| `MINIMAX_VISION_MODEL` | 视觉识别模型 | `MiniMax-M3.1-Flash` |
| `MINIMAX_TTS_MODEL` | 语音合成模型 | `speech-2.8-turbo` |
| `DATA_DIR` | 数据目录（数据库/照片/音频） | `./data` |
| `RETENTION_DAYS` | 照片与音频保留天数 | `30` |
| `DAILY_CHAR_LIMIT` / `WEEKLY_CHAR_LIMIT` | 合成字符日/周额度预警阈值（0=不预警） | `0` |
| `SETUP_TOKEN` | 首次设置一次性令牌（可选；设了则建第一个管理员必须带对令牌，防公网抢先注册） | 无 |
| `TRUSTED_PROXY_CIDRS` | 可信反代网段，peer 在其中才信任 `X-Forwarded-For` 做登录限流的真实 IP。systemd 同机 Caddy 用默认即可；Docker 部署 peer 是网桥网关，需加上网桥网段（如 `127.0.0.0/8,::1/128,172.16.0.0/12`），且后端端口只能绑 127.0.0.1、对外只经 Caddy | `127.0.0.0/8,::1/128` |

## 账号

无自助注册。首次部署打开页面创建第一个管理员（仅在还没有任何账号时可用，
创建后该入口自动失效；设了 `SETUP_TOKEN` 还需带对令牌）；之后管理员在
网页「管理」页创建老师账号。备用建号/重置：
`python3 backend/create_admin.py <用户名> [显示名] [admin|teacher]`
（密码交互输入不回显；无交互终端用 `CREATE_ADMIN_PASSWORD=...` 环境变量。
旧四参 `用户名 密码 显示名 role` 仍兼容但会警告，密码进命令行会被
ps/历史记录看到，请勿再用）；把账号密码线下告诉老师。每位老师数据隔离；听写可设可见范围
（仅自己/指定老师/全部老师），共享只读、复用走复制一份。

## 部署（Caddy 反代）

方式一 Docker：

```bash
docker build -t dictation-audio .
docker run -d --name dictation-audio -p 127.0.0.1:8000:8000 \
  -e SETUP_TOKEN=<随机长串> \
  -e TRUSTED_PROXY_CIDRS=127.0.0.0/8,::1/128,172.16.0.0/12 \
  -v $PWD/data:/app/data dictation-audio
# Docker 内 peer 是网桥网关，必须把网桥网段设为可信反代，登录限流
# 才能按 Caddy 转发的真实 IP 计数；端口只绑 127.0.0.1 不可改 0.0.0.0
# 启动后打开页面：建管理员 → 登录 →「管理」页填 MiniMax key（不用命令行填 key）
```

方式二 systemd：见 `deploy/dictation-audio.service`（改路径后
`systemctl enable --now dictation-audio`；`/etc/dictation-audio.env` 可选，
不建也能启动，key 在页面填）。

Caddy 配置示例（`deploy/Caddyfile.example`）：

```
tingxie.askzhao.site {
    reverse_proxy 127.0.0.1:8000
}
```

数据备份：拷走整个 `data/` 目录（SQLite + 照片/音频 + 主密钥文件
`data/.master_key`）。页面填写的 MiniMax key 用主密钥加密存在数据库里，
**主密钥必须和数据库一起备份**；主密钥丢失则已保存的 key 无法解密，
需管理员登录页面重新填写（其他数据不受影响）。
照片与音频 30 天自动清理，清单与词语库长期保留。

## 功能要点

多图拍照/上传逐张识别合并、重复词提示、带拼音声调清单校对、多音字点选改读音、
改词/删/加/合并/拆分/排序/撤销、词语库自动纠正（个人/共享）、音色试听、
遍数/双间隔/语速/片头片尾/分段/打乱顺序（音频与清单同序）、逐词批量合成
试听与单个重生成、片段缓存、64kbps 单声道 MP3 导出（约 0.48MB/分钟）+
第 5 步整段直接播放（拖进度/0.75·1·1.25 倍速/分段选择）+ 清单文本、历史记录、
用量统计与额度用完明确提示+断点续生成、微信内导出引导。

带宽优化（服务器 4Mbps）：照片上传前前端压缩到长边 1600px、JPEG 0.8
（EXIF 方向自动摆正、多图逐张上传显进度、压缩失败回退原图），识别用同一
压缩版；照片列表用 480px 缩略图；整段播放走 Range 分段流式（拖进度不整
文件重下，鉴权在分段前完成）；文本类响应（JSON/JS/CSS）gzip，带哈希的
静态资源长期缓存、index.html 不缓存。Caddy 不要再开 `encode`，以免对
音频二次压缩破坏 Range（见 `deploy/Caddyfile.example` 注释）。

## 测试

后端回归测试在 `backend/test_*.py`（18 个文件），逐个直接运行：

```bash
for f in backend/test_*.py; do python3 "$f" || break; done
```

前端构建验证：`cd frontend && npm install && npm run build`。

## 说明

本仓库由自建 Gitea 迁移而来，为代码快照（不含迁移前的提交历史）。
线上部署（tingxie.askzhao.site）的自动发版监测本仓库 main 推送：
服务器防抖 3 分钟后拉取、构建前端、重启后端，不动 data/。
推 main 即发版，推之前先跑后端回归与前端构建。
