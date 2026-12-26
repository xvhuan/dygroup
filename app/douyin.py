import asyncio
import fcntl
import json
import os
import threading
import time
from pathlib import Path

import qrcode
import requests
from dy_apis import login_api
from google.protobuf.message import DecodeError
from google.protobuf.unknown_fields import UnknownFieldSet
from loguru import logger
from onebot_bridge import cq, dyim
from onebot_bridge.dyim import CONV_GROUP, DouyinIM, im_message_to_dict
from utils.common_util import load_env
from app.errors import ChannelError, channel_code


def check_send(response, **kwargs):
    if not response.url.partition("?")[0].endswith("/message/send"):
        return
    if any(response.headers.get(name) for name in (
            "X-Tt-Verify-Passport-Decision", "X-Vc-Bdturing-Parameters")):
        raise ChannelError("verification_required")
    try:
        body = dyim.ImResponse.FromString(response.content).body.send_message_body
    except DecodeError:
        raise ChannelError("send_unconfirmed") from None
    if body.server_message_id:
        return
    for field in UnknownFieldSet(body):
        if field.field_number != 6 or field.wire_type != 2:
            continue
        try:
            result = json.loads(field.data)
        except (ValueError, UnicodeError):
            raise ChannelError("send_unconfirmed") from None
        code = result.get("status_code") if isinstance(result, dict) else None
        if type(code) is int and 0 < code < 10**9:
            raise ChannelError(f"im_rejected_{code}")


def show_qr(url):
    code = qrcode.QRCode(border=2)
    code.add_data(url)
    code.print_ascii(invert=True)


def retain_session(auth):
    request = auth.request

    def tracked(method, url, **kwargs):
        response = request(method, url, **kwargs)
        if response.status_code == 200 and response.url.startswith("https://www.douyin.com/"):
            token = response.headers.get("x-ms-token")
            if token:
                auth.msToken = token
        return response

    auth.request = tracked


def identify(rows, owner):
    matches = set()
    for row in rows:
        if row["sender"] != owner or not row["content"].get("text", "").startswith("@群聊小助手 "):
            continue
        target = row["ext"].get("s:mentioned_users", "")
        if target.isdecimal() and target not in ("0", owner) and match(
                rows, row["server_message_id"], owner, target):
            matches.add(target)
    if len(matches) != 1:
        raise ValueError("无法确认助手身份")
    return matches.pop()


def match(rows, sent_id, owner, assistant):
    anchor = next((row for row in rows if row["server_message_id"] == sent_id
                   and row["sender"] == owner), None)
    if not anchor or not anchor["index"]:
        return None
    replies = {row["server_message_id"]: row for row in rows
               if row["index"] > anchor["index"] and row["message_type"] == cq.DY_TEXT
               and row["sender"] == assistant and row["server_message_id"]
               and row["ext"].get("a:is_from_robot") == "1"
               and row["ext"].get("a:bot_resp_msg_id") == str(sent_id)}
    parts = [row["content"].get("text", "").strip()
             for row in sorted(replies.values(), key=lambda row: row["index"])]
    return "\n".join(filter(None, parts)) or None


class Group:
    def __init__(self, client, group):
        self.client = client
        self.group_id = group["conversation_id"]
        self.short_id = group["conversation_short_id"]
        self.assistant = None
        self.needs_check = False
        self.io_lock = threading.Lock()

    def perform(self, stage, operation, *args, **kwargs):
        if not self.io_lock.acquire(blocking=False):
            raise ChannelError("im_busy")
        try:
            return operation(*args, **kwargs)
        except Exception as error:
            raise ChannelError(channel_code(error, stage)) from None
        finally:
            self.io_lock.release()

    def warm(self):
        self.perform("im_refresh_failed", self.refresh)

    def refresh(self):
        if time.time() - getattr(self.client.auth, "identity_security_token_ts", 0) >= 180:
            dyim.DouyinAPI.get_identity_security_token(self.client.auth, force=True)
        if not self.client.auth._ms_cache:
            raise RuntimeError("会话预热未完成")
        self.client.get_ticket(self.group_id, CONV_GROUP, short_id=self.short_id, force=True)
        if self.needs_check:
            if identify(self.history(), self.client.self_uid) != self.assistant:
                raise ChannelError("assistant_unconfirmed")
            self.needs_check = False

    def history(self):
        messages, _, _ = self.client.history(self.group_id, CONV_GROUP,
                                             short_id=self.short_id, limit=20)
        rows = [im_message_to_dict(message) for message in messages]
        return [row for row in rows if isinstance(row["content"], dict)
                and row["conversation_id"] == self.group_id
                and row["conversation_type"] == CONV_GROUP]

    async def ask(self, prompt, emit=None, sent=None):
        if not self.assistant:
            raise ChannelError("assistant_unconfirmed")
        if self.needs_check:
            await asyncio.to_thread(self.warm)
        self.needs_check = True
        kind, content, mentions, _ = cq.segments_to_dy([
            {"type": "at", "data": {"qq": self.assistant, "name": "群聊小助手"}},
            {"type": "text", "data": {"text": " " + prompt}},
        ])
        if mentions != [int(self.assistant)]:
            raise ValueError("无效的助手 ID")
        content["richTextInfos"] = [
            {"infoType": 1, "location": 0, "length": 7,
             "info": {"uid": self.assistant, "con_id": self.group_id}},
            {"infoType": 2, "location": 0, "length": 7, "info": {"font_weight": "2"}},
        ]
        ok, sent_id, detail = await asyncio.to_thread(
            self.perform, "send_unconfirmed", self.client.send, self.group_id, CONV_GROUP, kind, content,
            mentioned_users=mentions, short_id=self.short_id, _retry_ticket=False)
        if not ok or not sent_id:
            raise ChannelError(channel_code(detail, "send_unconfirmed"))
        if sent:
            sent()
        previous = ""
        last_change = 0
        while True:
            await asyncio.sleep(0.65 if not previous else 1.2)
            rows = await asyncio.to_thread(self.perform, "history_failed", self.history)
            answer = match(rows, sent_id, self.client.self_uid, self.assistant)
            if not answer:
                continue
            if answer != previous:
                if emit:
                    if not answer.startswith(previous):
                        raise ChannelError("reply_changed")
                    emit(answer[len(previous):])
                previous = answer
                last_change = time.monotonic()
            elif time.monotonic() - last_change >= 1.2:
                self.needs_check = False
                return answer


def connect():
    logger.remove()
    state = Path(".state").resolve()
    state.mkdir(mode=0o700, exist_ok=True)
    session_lock = (state / "session.lock").open("a")
    fcntl.flock(session_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    login_api.ENV_FILE = str(state / ".env")
    if Path(login_api.ENV_FILE).exists():
        auth = load_env(env_path=login_api.ENV_FILE)
    else:
        login = login_api.DYLoginApi()
        auth = login.qrcode_login(show_qr=False, on_qrcode=show_qr)
        login.save_credential(auth)
    retain_session(auth)
    dyim.requests = requests.Session()
    dyim.requests.hooks["response"].append(check_send)
    client = DouyinIM(auth=auth)
    groups = []
    while True:
        page, more, _ = client.conversation_list(CONV_GROUP, cursor=len(groups))
        groups.extend(page)
        if not more or not page:
            break
    if not groups:
        raise SystemExit("未找到群聊")
    group_id = os.getenv("GROUP_ID")
    if group_id:
        selected, = [group for group in groups if group["conversation_id"] == group_id]
    else:
        for number, group in enumerate(groups, 1):
            print(number, repr(group["name"]), group["conversation_id"])
        choice = int(input("选择测试群序号："))
        if not 1 <= choice <= len(groups):
            raise SystemExit("无效的群序号")
        selected = groups[choice - 1]
    channel = Group(client, selected)
    channel.session_lock = session_lock
    channel.assistant = identify(channel.history(), client.self_uid)
    return channel.ask
