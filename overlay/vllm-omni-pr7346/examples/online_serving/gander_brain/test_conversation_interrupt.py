import asyncio
import base64
import unittest
from unittest.mock import AsyncMock

from conversation_interrupt import ConversationInterruptRecovery, directed_intent


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.send = AsyncMock()
        self.emit = AsyncMock()
        self.recovery = ConversationInterruptRecovery(self.send, self.emit)
        self.recovery.observe({"type": "response.created", "response": {"id": "old"}})
        self.recovery.observe({"type": "response.output_audio.delta", "response_id": "old"})
        self.recovery.speech_started("turn", self.recovery.response_started_ms + 1)
        self.pcm = b"\x10\x02" * 32000

    async def test_explicit_followup_cuts_old_and_replays_original_audio_once(self):
        await self.recovery.recover("turn", self.pcm, "呃，给我讲一下鸦片战争啊。")
        self.emit.assert_awaited_once_with("reply_interrupted", response_id="old",
                                            turn_id="turn", reason="asr_directed_request", intent="request")
        messages = [call.args[0] for call in self.send.await_args_list]
        self.assertEqual(messages[0], {"type": "response.cancel", "response_id": "old"})
        self.assertEqual(b"".join(base64.b64decode(m["audio"]) for m in messages[1:]),
                         self.pcm + bytes(32000))
        await self.recovery.recover("turn", self.pcm, "给我讲一下鸦片战争啊。")
        self.emit.assert_awaited_once()

    async def test_background_voice_and_backchannel_never_cancel_or_replay(self):
        for text in ["嗯，对。", "他们正在聊天。", "今天下雨了。"]:
            await self.recovery.recover("turn", self.pcm, text)
        self.send.assert_not_awaited()
        self.emit.assert_not_awaited()

    async def test_native_new_response_is_not_cancelled(self):
        self.recovery.observe({"type": "response.created", "response": {"id": "new"}})
        await self.recovery.recover("turn", self.pcm, "给我讲一下鸦片战争啊")
        self.send.assert_not_awaited()

    async def test_native_cancel_is_not_repeated(self):
        self.recovery.observe({"type": "output_audio_buffer.cleared", "response_id": "old"})
        await self.recovery.recover("turn", self.pcm, "给我讲一下鸦片战争啊")
        self.send.assert_not_awaited()

    async def test_old_generation_completed_can_still_be_interrupted(self):
        self.recovery.observe({"type": "response.done", "response": {"id": "old", "status": "completed"}})
        await self.recovery.recover("turn", self.pcm, "请介绍一下商朝")
        self.emit.assert_awaited_once()
        self.assertTrue(all(c.args[0]["type"] == "input_audio_buffer.append" for c in self.send.await_args_list))

    async def test_explicit_stop_without_new_request_does_not_replay(self):
        await self.recovery.recover("turn", self.pcm, "停一下，别说了。")
        self.send.assert_awaited_once_with({"type": "response.cancel", "response_id": "old"})

    async def test_async_transcript_from_preceding_turn_cannot_cancel_new_turn(self):
        self.recovery.speech_started("new-turn", self.recovery.response_started_ms + 2)
        await self.recovery.recover("turn", self.pcm, "给我讲一个故事")
        self.send.assert_not_awaited()

    def test_directed_intent(self):
        self.assertEqual(directed_intent("呃，给我讲一下鸦片战争啊。"), "request")
        self.assertEqual(directed_intent("停一下，给我讲一下鸦片战争。"), "request")
        self.assertEqual(directed_intent("停一下，别说了，我改个问题。"), "stop")
        self.assertEqual(directed_intent("停一下，别说了，我改个问题，一加一等于几，只要告诉我答案。"), "request")
        self.assertIsNone(directed_intent("嗯，对。"))


    async def test_new_response_during_frontend_notification_does_not_cancel_it(self):
        async def change_response(*args, **kwargs):
            self.recovery.observe({"type": "response.created", "response": {"id": "new"}})
        self.emit.side_effect = change_response
        await self.recovery.recover("turn", self.pcm, "给我讲一下鸦片战争")
        self.send.assert_not_awaited()
