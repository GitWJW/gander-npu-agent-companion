# SPDX-License-Identifier: Apache-2.0
"""Qwen3-ASR CPU and Ascend adapter for the Gander PCM API."""

import argparse
import asyncio
import logging
import time
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import numpy as np
import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from mcpmft.infer.asr import AsrSettings, analyze_audio, filter_transcription, _empty_result
from asr_context import is_context_echo

LANGUAGE_NAMES = {"zh": "Chinese", "en": "English", "yue": "Cantonese"}
LANGUAGE_CODES = {name: code for code, name in LANGUAGE_NAMES.items()}


class QwenTranscriber:
    def __init__(self, settings, dtype):
        import torch
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        from qwen_asr import Qwen3ASRModel

        torch.set_num_threads(settings.cpu_threads)
        torch.set_num_interop_threads(1)
        self.npu = None
        self.device = settings.device
        if self.device != "cpu":
            import torch_npu

            self.npu = torch_npu.npu
            self.npu.set_device(self.device)
        self.sample_rate = settings.sample_rate
        self.vad = get_speech_timestamps
        self.vad_options = VadOptions(
            threshold=settings.vad_threshold,
            min_speech_duration_ms=settings.min_active_speech_ms,
            min_silence_duration_ms=500,
            speech_pad_ms=320,
        )
        self.model = Qwen3ASRModel.from_pretrained(
            settings.model_path,
            dtype=getattr(torch, dtype),
            device_map=self.device,
            local_files_only=True,
            attn_implementation="sdpa",
            max_inference_batch_size=1,
            max_new_tokens=512,
        )
        actual_device = str(next(self.model.model.parameters()).device)
        if actual_device != self.device:
            raise RuntimeError(f"Expected Qwen weights on {self.device}, found {actual_device}")
        logging.info("Qwen3-ASR weights loaded on %s (%s)", actual_device, dtype)

    def transcribe(self, pcm, *, start_ms, language, context="", recovery=False):
        started = time.perf_counter()
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        result = {
            "text": "",
            "language": language,
            "duration": len(audio) / self.sample_rate,
            "segments": [],
            "words": [],
        }
        vad_options = replace(self.vad_options, threshold=.30) if recovery else self.vad_options
        speech = self.vad(audio, vad_options)
        if not speech:
            return {**result, "discarded_reason": "no-speech"}
        # Trim only outer silence. Pauses within the utterance carry context.
        start = speech[0]["start"]
        end = speech[-1]["end"]
        original_samples = len(audio)
        audio = audio[start:end]
        requested_language = LANGUAGE_NAMES.get(language)
        with self.npu.device(self.device) if self.npu is not None else nullcontext():
            decoded = self.model.transcribe(
                audio=(audio, self.sample_rate), language=requested_language, context=context
            )[0]
            if self.npu is not None:
                self.npu.synchronize()
        return {
            **result,
            "text": decoded.text.strip(),
            "language": LANGUAGE_CODES.get(decoded.language, decoded.language) or language,
            "timing": {"inference_ms": round((time.perf_counter() - started) * 1000)},
            "trim": {
                "leading_ms": round(start * 1000 / self.sample_rate),
                "trailing_ms": round((original_samples - end) * 1000 / self.sample_rate),
                "input_ms": round(len(audio) * 1000 / self.sample_rate),
            },
        }


def create_app(settings, transcriber, *, enable_context=False):
    """Keep the native PCM API and add optional Qwen vocabulary context."""
    app = FastAPI(title="Gander Qwen3-ASR")
    slots = asyncio.Semaphore(settings.workers)

    @app.get("/health")
    async def health():
        return {
            "status": "ok", "model": settings.model_path, "device": settings.device,
            "sample_rate": settings.sample_rate, "vad_threshold": settings.vad_threshold,
            "min_active_speech_ms": settings.min_active_speech_ms, "context_supported": enable_context,
            "subtitle_recovery_supported": True,
        }

    @app.post("/transcribe")
    async def transcribe(request: Request, start_ms: int = Query(0, ge=0),
                         sample_rate: int = 16000, language: str = "",
                         context: str = Query("", max_length=300), recovery: bool = False):
        if sample_rate != settings.sample_rate:
            return JSONResponse({"type": "error", "message": f"sample_rate must be {settings.sample_rate}"}, 400)
        pcm = await request.body()
        if not pcm or len(pcm) % 2:
            return JSONResponse({"type": "error", "message": "input must be non-empty PCM16"}, 400)
        if len(pcm) > settings.sample_rate * 2 * 120:
            return JSONResponse({"type": "error", "message": "input exceeds 120 seconds"}, 413)
        if recovery:
            if len(pcm)>settings.sample_rate*2*12:
                return JSONResponse({"type":"error","message":"subtitle recovery exceeds 12 seconds"},413)
            # Quiet microphone audio may be below the RMS gate even if it
            # contains speech. Apply bounded gain, preserving the real signal;
            # silence and stationary noise must still pass the offline VAD.
            samples=np.frombuffer(pcm,dtype='<i2').astype(np.float32)
            peak=float(np.max(np.abs(samples)))
            if 0<peak<.08*32768:
                pcm=np.clip(samples*min(4.0,.08*32768/peak),-32768,32767).astype('<i2').tobytes()
        metrics = analyze_audio(pcm, settings)
        if not metrics["has_speech"]:
            return _empty_result(audio=metrics, language=language or None, reason="silence-or-background-noise")
        queued = time.monotonic()
        async with slots:
            queue_ms = round((time.monotonic() - queued) * 1000)
            vocabulary = context.strip() if enable_context and not recovery else ""
            result = await asyncio.to_thread(
                transcriber.transcribe, pcm, start_ms=start_ms, language=language or None,
                context=vocabulary, **({"recovery":True} if recovery else {}),
            )
            if vocabulary and is_context_echo(str(result.get("text") or ""), vocabulary):
                # Never present a copied hint as microphone speech. Retry the
                # same PCM without bias rather than deleting spoken words.
                result = await asyncio.to_thread(
                    transcriber.transcribe, pcm, start_ms=start_ms,
                    language=language or None, context="",
                )
                if is_context_echo(str(result.get("text") or ""), vocabulary):
                    return _empty_result(audio=metrics, language=language or None,
                                         reason="context-echo")
                result["context_retry"] = True
        result.setdefault("timing", {})["queue_ms"] = queue_ms
        return filter_transcription(result, audio=metrics, requested_language=language or None)

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8995)
    parser.add_argument("--cpu-threads", type=int, default=8)
    parser.add_argument("--device", choices=("cpu", "npu"), default="cpu")
    parser.add_argument("--device-index", type=int, default=1, help="Logical NPU index in this process")
    parser.add_argument("--dtype", choices=("bfloat16", "float32"), default="bfloat16")
    parser.add_argument("--enable-context", action="store_true",
                        help="Experimental ASR vocabulary biasing (off by default)")
    args = parser.parse_args()
    if args.cpu_threads < 1 or args.device_index < 0 or not (args.model / "config.json").is_file():
        parser.error("provide a local model directory and a positive thread count")
    logging.basicConfig(level=logging.INFO)
    settings = AsrSettings(
        model_path=str(args.model.resolve()),
        device=f"npu:{args.device_index}" if args.device == "npu" else "cpu",
        compute_type=args.dtype,
        cpu_threads=args.cpu_threads,
        workers=1,
        vad_threshold=0.45,
        min_active_speech_ms=160,
    )
    transcriber = QwenTranscriber(settings, args.dtype)
    uvicorn.run(create_app(settings, transcriber, enable_context=args.enable_context),
                host=args.host, port=args.port)


if __name__ == "__main__":
    main()
