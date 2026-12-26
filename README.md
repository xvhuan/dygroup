<div align="center">
  <img src="assets/logo.png" width="112" height="112" alt="抖音群聊小助手">
  <h1>DyGroup · 抖音群聊小助手反代</h1>
  <p>All You Need Is a Douyin Group.</p>
  <p>
    <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square">
    <img alt="OpenAI Chat Completions" src="https://img.shields.io/badge/OpenAI-Chat%20Completions-146B60?style=flat-square">
    <img alt="SSE" src="https://img.shields.io/badge/Stream-SSE-6554C0?style=flat-square">
    <img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose-1867C0?style=flat-square">
  </p>
  <p>
    <a href="#quickstart">快速开始</a> · <a href="#douyin">扫码登录</a> ·
    <a href="#curl">cURL</a> · <a href="#tui">终端聊天</a> ·
    <a href="#deploy">Docker 部署</a> · <a href="#faq">常见问题</a>
  </p>
</div>

DyGroup 把抖音群聊里的 `@群聊小助手` 接到本地 OpenAI 兼容接口。**使用前必须登录抖音并选择测试群。** 你在终端或客户端输入的问题会以登录账号的身份发到群里，再由 DyGroup 按消息 ID 取回小助手的回复。

> [!IMPORTANT]
> **非官方项目，仅供娱乐和技术交流。** 未实现风控绕过、验证码代解或平台限额规避。平台可能要求验证、拒绝发送或使登录失效，请在官方客户端处理。项目不承诺免费额度、响应速度或持续可用性。

<p align="center">
  <img src="assets/terminal.svg" width="880" alt="DyGroup 终端聊天示意图：我和小助手的对话">
  <br><sub>终端界面示意 · 示例对话为虚构内容</sub>
</p>

## 它能做什么

| 入口 | 能力 |
| :--- | :--- |
| **Chat Completions** | 使用 Bearer 密钥，在支持自定义 Base URL 的客户端发送单条文本。 |
| **SSE 流式响应** | 收到群消息即分块推送，多条回复按顺序追加。不是模型原生 token 流。 |
| **终端聊天** | 全屏输入、历史翻页、发送确认与首段耗时。 |
| **群聊适配** | 单群串行排队，核对助手身份与回复 ID，去重并隔离迟到消息。 |

<a id="quickstart"></a>
## 01 · 快速开始

准备 Docker Compose v2 或更高版本、Git、cURL、tar 和 OpenSSL。以下命令适用于 Bash、WSL 或 macOS 终端。

**下载项目和固定版本的 IM 依赖**。构建镜像时需要本地 `.vendor/dyonebot`，无需手动配置上游机器人服务。

```bash
git clone https://github.com/xvhuan/dygroup.git
cd dygroup
mkdir -p .vendor/dyonebot
curl -fsSL https://codeload.github.com/junjunya2020/dyonebot/tar.gz/28538897a3dac630203fc30c02a7beeae06504ed \
  | tar -xz --strip-components=1 -C .vendor/dyonebot
```

**生成本地 API 密钥并构建镜像**。已有 `.env` 不会被覆盖。密钥只用于访问本地接口，不能代替抖音登录。

```bash
if [ ! -e .env ]; then
  (umask 077; printf 'API_KEY=%s\n' "$(openssl rand -hex 32)" > .env)
fi
docker compose build
```

<a id="douyin"></a>
## 02 · 扫码登录与选群

> [!WARNING]
> 仅使用自有或获授权的测试群。**群内所有人都能看到提问和回复**，不要输入密码、密钥或私人信息。

先在抖音测试群里通过成员选择器 `@群聊小助手` 提问，等它回复。启动时需要从最近 20 条群消息中识别本人提问和对应的助手回复。

```bash
docker compose run --rm --service-ports api
```

1. 首次启动，用抖音扫描终端二维码并确认登录。后续启动会复用已保存的登录态。
2. 输入测试群序号。如需后台常驻，请记下对应群 ID。
3. 等待服务启动完成，保留当前终端，另开终端运行 cURL 或 TUI。

| 客户端设置 | 填写内容 |
| :--- | :--- |
| Base URL | `http://127.0.0.1:6767/v1` |
| API Key | 项目根目录 `.env` 中的 `API_KEY` 值，不含 `Bearer ` 前缀 |
| Model | `douyin-group-assistant` |
| 接口类型 | Chat Completions，关闭自动重试 |

<a id="curl"></a>
## 03 · cURL 调用

在项目目录执行。新开终端时先重新加载下面两个变量。示例不需要把密钥写进命令历史。

```bash
API_KEY="$(grep '^API_KEY=' .env | cut -d= -f2-)"
BASE_URL="http://127.0.0.1:6767/v1"
```

### 查看模型

```bash
curl -sS "$BASE_URL/models" \
  -H "Authorization: Bearer $API_KEY"
```

### 普通对话

```bash
curl -sS --max-time 120 "$BASE_URL/chat/completions" \
  -H "Authorization: Bearer $API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "douyin-group-assistant",
    "messages": [{"role": "user", "content": "给月亮写一句下班提醒。"}],
    "stream": false
  }'
```

从 `choices[0].message.content` 读取小助手的回复。

### 流式对话

```bash
curl -N -sS --max-time 120 "$BASE_URL/chat/completions" \
  -H "Authorization: Bearer $API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "douyin-group-assistant",
    "messages": [{"role": "user", "content": "用三句话描述清晨的海边。"}],
    "stream": true
  }'
```

`-N` 关闭 cURL 输出缓冲。按顺序拼接 `choices[0].delta.content`，正常结束时收到 `data: [DONE]`。如果中途出现 `error`，已显示的内容可能不完整。

> 仅支持一条 `role: user` 的文本消息。客户端请关闭系统提示、附带历史消息和工具调用，不要额外传入 `temperature`、`max_tokens` 等参数。接口不提供视觉输入或 token 计费。

<a id="tui"></a>
## 04 · 终端聊天

保持网关运行，在项目目录另开终端。安装了 [uv](https://github.com/astral-sh/uv) 可直接运行：

```bash
uv run --no-project --with openai==2.54.0 --with httpx==0.28.1 --with python-dotenv --with prompt-toolkit python tui.py
```

<details>
<summary>改用 Python 虚拟环境</summary>

```bash
python3 -m venv .venv
.venv/bin/python -m pip install openai==2.54.0 httpx==0.28.1 python-dotenv prompt-toolkit
.venv/bin/python tui.py
```

</details>

| 按键 | 操作 |
| :--- | :--- |
| <kbd>Enter</kbd> | 发送当前输入，收到回复后继续提问 |
| <kbd>PgUp</kbd> / <kbd>PgDn</kbd> | 翻阅本次终端会话 |
| <kbd>Ctrl</kbd> + <kbd>C</kbd> | 退出 TUI，不关闭独立运行的反代 |

**发送**从获得发送权计到抖音确认；**首段**从按下回车计到收到第一段正文。终端保留的聊天记录不会作为多轮上下文提交。

服务只接受已确认助手发出的、关联到本次提问 ID 的文本。多段回复按群内顺序拼接，间隔过长的后续消息可能不会包含在同一次响应里。

<a id="deploy"></a>
## 05 · Docker 常驻部署

先完成上面的扫码与选群，在前台按 `Ctrl+C` 退出。保留 `.env` 里的 `API_KEY`，在同一文件中增加以下设置，替换群 ID：

```dotenv
GROUP_ID=替换为测试群ID
TIMEOUT=90
QUEUE_SIZE=4
PORT=6767
```

```bash
docker compose up -d --build
docker compose ps
```

| 配置 | 默认值 | 用途 |
| :--- | :--- | :--- |
| `API_KEY` | 必填 | 两个 API 共用的本地访问密钥 |
| `GROUP_ID` | 空 | 前台可交互选群，后台运行时必填 |
| `TIMEOUT` | `60` | 获得发送权后的超时秒数，不含排队时间 |
| `QUEUE_SIZE` | `4` | 等待名额，另有一个在途请求 |
| `PORT` | `6767` | 仅映射到本机 `127.0.0.1`；改端口后同步修改 cURL 的 Base URL |

服务启动时预热会话，空闲时每 45 秒检查连接，不发保活消息。只启动一个实例。登录态保存在 Compose 的 `session` 卷里，普通 `docker compose down` 会保留它；**不要使用 `down -v`，否则会删除登录态**。

<a id="faq"></a>
## 06 · 常见问题

**为什么有时发不出去？** 登录态、群聊权限和平台风控都会影响真实通道。若官方客户端要求验证，请在客户端完成。不要反复重发同一条消息。

| 状态 | 处理方式 |
| :--- | :--- |
| `400` / `404` | 检查单条文本格式、额外参数和模型名 |
| `401` | 核对 `.env` 与 Bearer 密钥 |
| `429` | 队列已满，等待前面的请求结束 |
| `502` | 查看 `error.code`。例如 `im_rejected_8610` 表示抖音返回发送业务码 8610，不能仅凭该码判断具体原因 |
| `504` | 等待超时，先去群内确认是否已发送或收到迟到回复 |

**如何排查？** 服务记录有限的错误码，不记录对话正文。发送失败时不自动重发，下一次保活或新请求会先复核通道。不要公开 `.env`、登录卷、二维码或含群号的终端截图。

```bash
docker compose exec api tail -n 20 .state/channel.log
```

<details>
<summary>开发与离线测试</summary>

完成快速开始中的依赖下载后，在项目目录执行：

```bash
export PYTHONPATH=.vendor/dyonebot/dy-bot:.vendor/dyonebot/dy-bot/proto:.vendor/dyonebot/douyin-spider
uv run --no-project --with-requirements requirements.txt --with pytest --with httpx python -m pytest -q
```

</details>

---

感谢 [dyonebot](https://github.com/junjunya2020/dyonebot/tree/28538897a3dac630203fc30c02a7beeae06504ed)（Apache-2.0）提供扫码登录与群聊 IM 能力。项目使用抖音群聊小助手头像作为标识，与抖音、字节跳动及 OpenAI 无官方关联。

<div align="center">
  <strong>GPU：0　·　SLA：随缘　·　MoE：Mixture of 群友</strong><br>
  <sub>以上为玩梗，不是性能指标。</sub>
</div>
