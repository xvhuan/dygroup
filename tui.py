import asyncio
import time
from pathlib import Path

from httpx import TransportError
from dotenv import dotenv_values
from openai import APIError, APIStatusError, AsyncOpenAI, DefaultAsyncHttpxClient
from prompt_toolkit import Application
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import TextArea


STYLE = Style.from_dict({
    "": "bg:#10131c #e4e8f1",
    "bar": "bg:#1b2030 #e4e8f1 bold",
    "cyan": "#37e4df bold",
    "pink": "#ff5279 bold",
    "muted": "#96a2bc",
    "input": "bg:#20283a #ffffff",
    "error": "#ff9e91",
})


def line(content, style=""):
    return Window(FormattedTextControl(content), height=1, style=style)


async def chat(client):
    keys = KeyBindings()
    messages = []
    busy = False
    started = 0
    scroll = 0
    editor = TextArea(multiline=False, style="class:input",
                      read_only=Condition(lambda: busy))

    def transcript():
        nonlocal scroll
        fragments = []
        for turn in messages:
            fragments.extend([
                ("class:cyan", "我  "), ("", turn["question"] + "\n\n"),
                ("class:pink", "小助手  "), ("class:muted", turn["elapsed"] + "\n"),
                ("", turn["answer"]), ("class:error", turn["error"]), ("", "\n\n"),
            ])
        if not fragments:
            return [("class:muted", "输入第一条消息")]
        size = app.output.get_size()
        width = max(2, size.columns - 4)
        height = max(1, size.rows - 5)
        lines = [[]]
        used = 0
        for style, text in fragments:
            for char in text:
                cells = get_cwidth(char)
                if char == "\n" or used + cells > width:
                    lines.append([])
                    used = 0
                if char != "\n":
                    lines[-1].append((style, char))
                    used += cells
        scroll = min(scroll, max(0, len(lines) - height))
        visible = lines[len(lines) - scroll - min(height, len(lines)):len(lines) - scroll]
        return [part for row in visible for part in [*row, ("", "\n")]][:-1]

    def footer():
        if busy:
            seconds = time.monotonic() - started
            spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[int(seconds * 10) % 10]
            state = "接收中" if messages[-1]["answer"] else "等待回复"
            return [("class:cyan", f"  {spinner} {state}  {seconds:.1f}s")]
        return "  Enter 发送    PgUp/PgDn 翻页    Ctrl+C 退出"

    history = Window(FormattedTextControl(transcript), always_hide_cursor=True)
    body = HSplit([
        line([("class:cyan", "  ♫"), ("class:pink", "♪"), ("", "  抖音群聊小助手反代")], "class:bar"),
        Window(height=1),
        VSplit([Window(width=2), history, Window(width=2)]),
        Window(height=1, char="─", style="class:cyan"),
        VSplit([Window(FormattedTextControl([("class:cyan", "  我：")]), width=6),
                editor], height=1, style="class:input"),
        line(footer, "class:muted"),
    ])
    app = Application(layout=Layout(body, focused_element=editor), style=STYLE,
                      key_bindings=keys, full_screen=True, refresh_interval=0.1)

    async def receive(turn):
        nonlocal busy
        try:
            stream = await client.chat.completions.create(
                model="douyin-group-assistant", stream=True,
                messages=[{"role": "user", "content": turn["question"]}])
            timing = stream.response.headers.get("server-timing", "")
            send_ms = timing.removeprefix("send;dur=")
            finished = False
            async with stream:
                async for chunk in stream:
                    choice = chunk.choices[0]
                    if choice.finish_reason == "stop":
                        finished = True
                    text = choice.delta.content or ""
                    if text and not turn["elapsed"]:
                        turn["elapsed"] = f"首段 {time.monotonic() - started:.1f}s"
                        if send_ms.replace(".", "", 1).isdigit():
                            turn["elapsed"] = f"发送 {float(send_ms) / 1000:.2f}s  ·  " + turn["elapsed"]
                    step = 2 if len(turn["answer"]) < 80 else 8
                    for offset in range(0, len(text), step):
                        turn["answer"] += text[offset:offset + step]
                        app.invalidate()
                        if step == 2:
                            await asyncio.sleep(0.025)
            if not finished:
                turn["error"] = "\n回复中断"
        except APIError as error:
            reasons = {
                "verification_required": "请在抖音完成验证",
                "im_session_invalid": "群聊登录已失效，请重新扫码",
                "identity_refresh_failed": "抖音身份刷新失败",
                "im_busy": "上一条请求仍在处理",
                "assistant_unconfirmed": "无法确认小助手身份",
                "send_unconfirmed": "发送未确认，请查看群聊",
                "history_failed": "已发送，读取回复失败",
                "reply_changed": "回复发生变化，请查看群聊",
                "im_refresh_failed": "群聊连接恢复失败",
                "assistant_timeout": "小助手回复超时",
            }
            status = error.status_code if isinstance(error, APIStatusError) else None
            fallback = {401: "密钥无效", 429: "队列已满", 502: "群聊通道异常",
                        504: "小助手回复超时"}.get(status, "请求失败，请检查反代服务")
            turn["error"] = ("\n" if turn["answer"] else "") + reasons.get(error.code, fallback)
            if isinstance(error.code, str) and error.code.startswith("im_rejected_"):
                turn["error"] = f"抖音拒绝发送（{error.code.removeprefix('im_rejected_')}）"
        except TransportError:
            turn["error"] = "\n连接中断，请检查反代服务"
        finally:
            busy = False
            app.invalidate()

    @keys.add("enter", eager=True)
    def submit(event):
        nonlocal busy, started, scroll
        question = editor.text.strip()
        if busy or not question:
            return
        editor.text = ""
        scroll = 0
        busy = True
        started = time.monotonic()
        turn = dict(question=question, answer="", elapsed="", error="")
        messages.append(turn)
        app.create_background_task(receive(turn))

    @keys.add("pageup", eager=True)
    @keys.add("pagedown", eager=True)
    def page(event):
        nonlocal scroll
        step = max(1, app.output.get_size().rows - 6)
        scroll = max(0, scroll + (step if event.key_sequence[0].key == "pageup" else -step))

    @keys.add("c-c", eager=True)
    def exit_chat(event):
        app.exit()

    await app.run_async()


async def main():
    config = dotenv_values(Path(__file__).with_name(".env"))
    if not config.get("API_KEY"):
        raise SystemExit("请在 .env 中设置 API_KEY")
    async with AsyncOpenAI(base_url=f"http://127.0.0.1:{config.get('PORT', '6767')}/v1",
                           api_key=config["API_KEY"], max_retries=0, timeout=110,
                           http_client=DefaultAsyncHttpxClient(trust_env=False)) as client:
        await chat(client)


if __name__ == "__main__":
    asyncio.run(main())
