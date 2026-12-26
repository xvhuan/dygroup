import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from app.main import MODEL, gateway
from app.douyin import Group, check_send, dyim, identify, match
from app.errors import ChannelError


def test_send_business_error():
    reply = dyim.ImResponse(cmd=100, message="OK", status_code=0)
    payload = b'{"status_code":8610,"tips":""}'
    reply.body.send_message_body.ParseFromString(bytes([50, len(payload)]) + payload)
    response = SimpleNamespace(url="https://example.test/v1/message/send", headers={},
                               content=reply.SerializeToString())
    with pytest.raises(ChannelError, match="im_rejected_8610"):
        check_send(response)
    response.headers["X-Tt-Verify-Passport-Decision"] = "present"
    with pytest.raises(ChannelError, match="verification_required"):
        check_send(response)
    response.headers.clear()
    reply.body.send_message_body.server_message_id = 111
    response.content = reply.SerializeToString()
    check_send(response)


def test_stream():
    async def ask(prompt, emit, sent):
        sent()
        emit("第一条较长的消息。")
        emit("\n第二条")

    async def run():
        app = gateway(ask, "test")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                base_url="http://test", headers={"Authorization": "Bearer test"}) as client:
            response = await client.post("/v1/chat/completions", json={"model": MODEL,
                "stream": True, "messages": [{"role": "user", "content": "问题"}]})
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["server-timing"].startswith("send;dur=")
            events = [line[6:] for line in response.text.splitlines() if line]
            assert events.pop() == "[DONE]"
            parts = [json.loads(event)["choices"][0] for event in events]
            assert parts[0]["delta"]["role"] == "assistant"
            assert parts[-1]["finish_reason"] == "stop"
            assert "".join(part["delta"].get("content", "") for part in parts) == "第一条较长的消息。\n第二条"

    asyncio.run(run())


def row(number, sender, text):
    return dict(index=number, server_message_id=100 + number, sender=sender,
                message_type=7, content={"text": text},
                ext={"a:is_from_robot": "1", "a:bot_resp_msg_id": "102"})


def test_identity_and_order():
    question = row(2, "11", "@群聊小助手 1234")
    question["ext"] = {"s:mentioned_users": "22"}
    answer = row(3, "22", "1234")
    rows = [answer, question, row(1, "22", "旧回复"), answer]
    assert identify(rows, "11") == "22"
    assert match(rows, 102, "11", "22") == "1234"
    assert match(rows, 104, "11", "22") is None
    with pytest.raises(ValueError):
        identify([question, row(3, "33", "1234")], "11")
    late = row(5, "22", "迟到消息")
    late["ext"]["a:bot_resp_msg_id"] = "101"
    assert match([late, row(4, "22", "正文"), *rows], 102, "11", "22") == "1234\n正文"


def test_queue():
    async def run():
        started = asyncio.Event()
        release = asyncio.Event()
        sent = []

        async def ask(prompt):
            sent.append(prompt)
            started.set()
            await release.wait()
            return prompt

        app = gateway(ask, "test", queue_size=1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                base_url="http://test", headers={"Authorization": "Bearer test"}) as client:
            def submit(text):
                return client.post("/v1/chat/completions", json={"model": MODEL,
                    "messages": [{"role": "user", "content": text}]})

            first = asyncio.create_task(submit("first"))
            await asyncio.wait_for(started.wait(), 1)
            second = asyncio.create_task(submit("second"))
            await asyncio.sleep(0)
            assert (await submit("third")).status_code == 429
            assert sent == ["first"]
            release.set()
            assert [result.status_code for result in await asyncio.gather(first, second)] == [200, 200]
            assert sent == ["first", "second"]

    asyncio.run(run())


def test_timeout_does_not_resend_when_recheck_fails():
    calls = []

    class Client:
        auth = SimpleNamespace(identity_security_token_ts=time.time(), _ms_cache=True)

        def get_ticket(self, *args, **kwargs):
            raise RuntimeError("需要二次身份验证")

        def send(self, *args, **kwargs):
            calls.append((args, kwargs))
            return True, 102, ""

    async def run():
        group = Group(Client(), dict(conversation_id="1", conversation_short_id="2"))
        group.assistant = "22"
        app = gateway(group.ask, "test", timeout=0.1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                base_url="http://test", headers={"Authorization": "Bearer test"}) as client:
            for status in (504, 502):
                result = await client.post("/v1/chat/completions", json={"model": MODEL,
                    "messages": [{"role": "user", "content": "test"}]})
                assert result.status_code == status
                if status == 502:
                    assert result.json()["error"]["code"] == "verification_required"
        assert len(calls) == 1
        assert calls[0][1]["mentioned_users"] == [22]
        assert calls[0][1]["_retry_ticket"] is False

    asyncio.run(run())


def test_recover_after_timeout():
    class Client:
        auth = SimpleNamespace(identity_security_token_ts=time.time(), _ms_cache=True)
        self_uid = "11"
        prompts = []

        def get_ticket(self, *args, **kwargs):
            assert kwargs["force"]

        def send(self, group_id, kind, message_type, content, **kwargs):
            self.prompts.append(content["text"])
            return True, 102 if len(self.prompts) == 1 else 104, ""

    client = Client()
    group = Group(client, dict(conversation_id="1", conversation_short_id="2"))
    group.assistant = "22"
    old = row(2, "11", "@群聊小助手 旧问题")
    old["ext"] = {"s:mentioned_users": "22"}
    fresh = row(6, "22", "新答案")
    fresh["ext"]["a:bot_resp_msg_id"] = "104"
    previous = [old, row(3, "22", "旧答案")]
    group.history = lambda: previous if len(client.prompts) == 1 else [
        *previous, row(4, "11", "新问题"), row(5, "22", "迟到回复"), fresh]

    async def run():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(group.ask("旧问题"), 0.1)
        assert group.needs_check
        assert await group.ask("新问题") == "新答案"
        assert not group.needs_check
        assert client.prompts == ["@群聊小助手 旧问题", "@群聊小助手 新问题"]

    asyncio.run(run())
