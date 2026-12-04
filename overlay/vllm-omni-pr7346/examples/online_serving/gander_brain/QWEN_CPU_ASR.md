# Gander 使用 Qwen3-ASR-0.6B CPU 转写

需要使用第二张 Ascend 卡时，参见 [NPU 共卡部署](QWEN_NPU_ASR.md)。

此方式沿用 Gander Ascend 部署，只替换接收单声道 16 kHz PCM16 的 ASR sidecar。它保留浏览器 Silero 分段、用户行原位回填及双工播放。Qwen 使用 PyTorch CPU、BF16、8 线程和单请求推理。两个浏览器会话可以并行对话，转写请求进入同一个 ASR 队列。无需新增 NPU。

## 1. 准备权重和独立依赖

在这台已安装 Gander 的 aarch64 服务器上运行。Qwen 的 Transformers 4.57.6 只加入 ASR 进程的 Python 搜索路径。

```bash
cd /workspace/work/gander/code/vllm-omni-pr7346
export PATH=/usr/local/python3.12.13/bin:$PATH
test -s /workspace/models/Qwen3-ASR-0.6B/model.safetensors
python -m pip install --no-deps --target ../../.gander-qwen-asr-deps \
  -r examples/online_serving/gander_brain/requirements-qwen-cpu.txt
```

现有 Gander 镜像需提供 CPU Torch、NumPy、SciPy、soundfile、Numba、ONNX Runtime、FastAPI、Uvicorn、Accelerate 及基础科学计算依赖。若尚未安装 Silero 运行依赖，可运行：

```bash
python -m pip install --no-deps --target ../../.gander-asr-deps \
  faster-whisper==1.2.1 ctranslate2==4.9.1
```

CPU 不支持 BF16 时可用 `--dtype float32`。自定义权重路径使用 `GANDER_QWEN_ASR_MODEL`。

## 2. 分别启动模型、ASR 和前端

三个终端进入同一个工作树。已运行的 Gander 模型进程可继续使用。若 8995 已被 faster-whisper 占用，先停止它，或为 Qwen 指定另一个端口并更新前端地址。

```bash
# 终端 1
./serve-gander-npu.sh 2>&1 | tee /tmp/gander-model.log

# 终端 2
./serve-gander-qwen-asr.sh 2>&1 | tee /tmp/gander-qwen-asr.log

# 终端 3
curl -fsS http://127.0.0.1:8091/health
curl -fsS http://127.0.0.1:8995/health
./serve-gander-web.sh --asr-url http://127.0.0.1:8995 2>&1 | tee /tmp/gander-web.log
```

ASR 健康接口应显示 `Qwen3-ASR-0.6B` 和 `device=cpu`。前端地址为 `http://127.0.0.1:7862/`，远程连接按 [Ascend 控制台说明](ASCEND_CONSOLE.md) 使用 SSH 转发。刷新页面后开启新会话，再检查用户字幕和事件日志。该实现按句提交 ASR，保留原有断句等待。Qwen 没有加载 ForcedAligner，因此不输出词级时间戳。

## 3. 接口和回退验证

识别接口接收裸 PCM 字节，测试文件可从现成 WAV 提取：

```bash
python - <<'PY'
import wave
from pathlib import Path
with wave.open('tests/assets/minicpmo_4_5/soft_interrupt_16k.wav', 'rb') as audio:
    Path('/tmp/gander-asr-check.pcm').write_bytes(audio.readframes(audio.getnframes()))
PY
curl -fsS -H 'Content-Type: application/octet-stream' \
  --data-binary @/tmp/gander-asr-check.pcm \
  'http://127.0.0.1:8995/transcribe?sample_rate=16000&language=zh'
```

回退时停止 Qwen sidecar，在同一端口运行 `./serve-gander-asr.sh`。前端和 Gander 模型可以继续运行。

## 本机对照

两段已有中文录音的单次 HTTP 请求，faster-whisper 分别为 5.5 和 5.7 秒，
Qwen 分别为 10.0 和 10.3 秒。测试不含浏览器断句等待，也不代表多会话的 P95。
另有背景噪声样本返回 `no-speech`。这组样本不足以量化识别精度变化。
