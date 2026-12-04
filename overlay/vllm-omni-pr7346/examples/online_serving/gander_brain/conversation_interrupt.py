"""Recover explicit overlapping requests when native Gander keeps its old turn."""
import asyncio
import base64
import logging
import re
import time

LOGGER = logging.getLogger("uvicorn.error")

# Restrict fallback to directed requests and explicit stop commands. Ordinary
# backchannels, speech activity, and incidental conversation remain native.
_FILLERS = re.compile(r"^[\s，。！？、,.!?]*(?:(?:嗯|呃|额|啊|哦|那个|好的)[\s，。！？、,.!?]*)*")
_REQUEST = re.compile(
    r"^(?:(?:请(?:你)?|麻烦(?:你)?|能不能|可不可以|你能|你可以|"
    r"给我|帮我|跟我|和我|告诉我|回答我|我想(?:知道|了解|听)|"
    r"换个|换一个|再(?:给我|帮我|讲|说)|说说|讲讲|示范一下|随便讲|随便说|讲点|说点|讲个|介绍一下|讲一下|说一下)"
    r".{2,}|(?:can you|could you|please|tell me|explain|list|read|create|show me)\b.{2,})",
    re.IGNORECASE,
)
_STOP = re.compile(r"^(?:停(?:一)?下|停一下|别说了|先别说|不要说了|等一下|打住|停止|stop\b|wait\b)", re.I)


def directed_intent(text):
    text = _FILLERS.sub("", text.strip())
    text = re.sub(r"^(?:gander|模型|元宝|助手)[，,：:\s]+", "", text, flags=re.I)
    if _STOP.match(text):
        # A stop followed by a directed question still deserves a new reply.
        rest = re.sub(r"^[\s，。！？、,.!?]+", "", _STOP.sub("", text, count=1))
        if (re.search(r"(?:给我|帮我|告诉我|回答我|请你|我想知道|我想了解).{2,}", rest)
                or (_REQUEST.match(rest) and not re.fullmatch(r"(?:换个|换一个)问题[。！？.!?]*", rest))):
            return "request"
        return "stop"
    if _REQUEST.match(text) or re.search(r"(?:只要|直接)?(?:告诉我|回答我).{1,}", text):
        return "request"
    return None


class ConversationInterruptRecovery:
    """One session's response fence, actual playback and latest speech turn."""

    def __init__(self, send, emit, can_recover=None):
        self.send = send
        self.emit = emit
        self.can_recover = can_recover or (lambda: True)
        self.lock = asyncio.Lock()
        self.response_id = None
        self.response_started_ms = 0
        self.active = self.playback_pending = self.cancelled = False
        self.turn_id = self.overlapping_response_id = None
        self.recovered_turn = None

    def observe(self, event):
        kind = event.get("type")
        response_id = event.get("response_id") or (event.get("response") or {}).get("id")
        if kind == "response.created" and response_id and response_id != self.response_id:
            self.response_id = response_id
            self.response_started_ms = time.time_ns() // 1_000_000
            self.active, self.playback_pending, self.cancelled = True, False, False
        elif kind == "response.output_audio.delta" and response_id == self.response_id:
            if not self.cancelled:
                self.playback_pending = True
        elif kind == "response.done" and response_id == self.response_id:
            self.active = False
            if (event.get("response") or {}).get("status") == "cancelled":
                self.cancelled, self.playback_pending = True, False
        elif kind == "output_audio_buffer.cleared" and self.response_id and response_id in (None, self.response_id):
            self.active, self.playback_pending, self.cancelled = False, False, True

    def speech_started(self, turn_id, started_ms):
        self.turn_id = turn_id
        self.overlapping_response_id = (
            self.response_id if not self.cancelled and (self.active or self.playback_pending)
            and self.response_started_ms <= started_ms else None
        )

    async def forward(self, event):
        async with self.lock:
            if (event.get("type") == "playback.ack"
                    and event.get("response_id") == self.response_id):
                self.playback_pending = False
            await self.send(event)

    async def recover(self, turn_id, pcm, text):
        intent = directed_intent(text)
        if intent is None or len(pcm) < 3200:
            return
        async with self.lock:
            old = self.overlapping_response_id
            if (not self.can_recover() or turn_id != self.turn_id or self.recovered_turn == turn_id
                    or not old or old != self.response_id or self.cancelled):
                return
            self.recovered_turn = turn_id
            was_active = self.active
            LOGGER.info("Directed overlap recovery turn=%s response=%s intent=%s active=%s audio_ms=%s",
                        turn_id, old, intent, was_active, len(pcm) // 32)
            # Target the old response only. The frontend will reject its late
            # audio even when model generation has completed but playback hasn't.
            await self.emit("reply_interrupted", response_id=old, turn_id=turn_id,
                            reason="asr_directed_request", intent=intent)
            if not self.can_recover() or old != self.response_id or self.turn_id != turn_id or self.cancelled:
                return
            if was_active and self.active:
                await self.send({"type": "response.cancel", "response_id": old})
            if intent == "stop":
                return
            # Original audio, not the ASR guess, goes through Gander again.
            # A response.cancel is ordered before these appends by WebSocket.
            # A completed old generation may only need this one replay.
            audio = pcm + bytes(32000)
            for offset in range(0, len(audio), 32000):
                if self.response_id != old or self.turn_id != turn_id:
                    break
                await self.send({
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(audio[offset:offset + 32000]).decode("ascii"),
                    "format": "pcm16", "sample_rate_hz": 16000,
                })
