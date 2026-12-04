# Qwen3-ASR-0.6B 与 Gander 共用第二张 Ascend NPU

Gander 仍由 vLLM-Omni 运行。独立 Qwen sidecar 使用 Transformers 和 torch_npu 运行 BF16 推理，提供现有 16 kHz PCM16 `/transcribe` 接口。Silero 断句和前端协议保持兼容。ASR 串行处理已断句的请求，可服务多个浏览器会话。

## 1. 环境与依赖

先根据 [Ascend 控制台部署说明](ASCEND_CONSOLE.md) 准备原有 Gander 环境。此方案需要兼容的 CANN 和 torch_npu、两颗可见 NPU，以及已经下载到 `/workspace/models/Qwen3-ASR-0.6B` 的本地权重。Qwen 使用独立依赖目录，避免更换 Gander 主进程使用的 Transformers 版本。

```bash
cd /workspace/work/gander/code/vllm-omni-pr7346
export PATH=/usr/local/python3.12.13/bin:$PATH
npu-smi info
test -s /workspace/models/Qwen3-ASR-0.6B/model.safetensors
python -m pip install --no-deps --target ../../.gander-qwen-asr-deps \
  -r examples/online_serving/gander_brain/requirements-qwen-cpu.txt
python -m pip install --no-deps --target ../../.gander-asr-deps \
  faster-whisper==1.2.1 ctranslate2==4.9.1
```

第二条 pip 命令提供 Silero VAD 依赖。如果现有目录已装好这些版本，可以跳过。Qwen 权重目录可用 `GANDER_QWEN_ASR_MODEL` 覆盖。launcher 使用进程可见的逻辑索引 `1`，当前机器映射到物理 ID `3`。若设置了设备过滤变量，按过滤后的进程内索引设置 `GANDER_ASR_NPU_INDEX`。

## 2. 启动

在三个终端进入上面的工作目录。模型已运行时可跳过第一个命令。若 8995 上还有 CPU ASR，应先停止它。隔离验证也可给 NPU sidecar 加 `--port 8997`，然后将前端的 `--asr-url` 改指 8997。

```bash
# 终端 1
./serve-gander-npu.sh 2>&1 | tee /tmp/gander-model.log

# 终端 2
./serve-gander-qwen-asr-npu.sh 2>&1 | tee /tmp/gander-qwen-npu.log

# 终端 3
curl -fsS http://127.0.0.1:8091/health
curl -fsS http://127.0.0.1:8995/health
./serve-gander-web.sh --asr-url http://127.0.0.1:8995 2>&1 | tee /tmp/gander-web.log
```

ASR 健康检查应返回 `device: npu:1` 和 Qwen 模型路径。sidecar 启动时会检查模型参数实际所在的设备。浏览器打开 `http://127.0.0.1:7862/`。远程访问使用已有的 SSH 端口转发。

## 3. 验收和回退

1. 两个标签页同时开始会话，分别说一句完整的中文。两边应各自收到用户字幕和模型语音。
2. 在 **Events** 对比两个会话 ID。长回复中插话，确认旧回复停止并听到新的回答。
3. 用同一批输入比较字幕延迟和语音分片间隔。该方案使用按句转写，字幕时延包含说话与断句，推理耗时可在 ASR 日志查看。
4. 如需回退，停止 NPU sidecar 后，在原端口运行 `./serve-gander-qwen-asr.sh` 或 `./serve-gander-asr.sh`。Gander 和前端可继续连接同一地址。

## 本机对照结果

同一段录音、两个 Chromium 会话的单轮对照中，CPU ASR 推理为 7.91 和 8.46 秒，
NPU 为 1.34 和 0.64 秒。从检测到开始说话到收到最终字幕，CPU 为 14.07 至 21.95 秒，
NPU 为 6.95 至 7.76 秒。Gander 在同一回复内的最大音频分片间隔分别约为 678 ms 和
602 ms。两路都收到了播放确认。该结果是一次共卡烟测，尚无长时间负载的统计数据。
