# ASR 延迟优化与对照验证

实际日志：2.26 秒音频的桥接转写请求耗时 15.31 秒，桥接排队 7 ms。请求实时因子约 6.77（15.31/2.26）；这不是纯推理时间，因为旧服务没有提供推理分项。现在原生 ASR 响应及日志提供服务 queue_ms、inference_ms、total_ms、rtf，桥接的 turn_final.server_timing 和网页也展示这些数据。

## 修改及兼容性

原生服务文件：Omni-Interaction-Agent/minicpm_ft/mcpmft/infer/asr.py。

- CPU 线程由硬编码 4 改为 --cpu-threads，可比较 4/8；默认仍为 4，更多线程不保证更快。
- --language zh 提供缺省中文语言提示，请求指定语言仍优先，减少未指定语言时的检测工作；原有桥接 --asr-language zh 已传语言提示，不能将此前慢归因于自动语言检测。
- --beam-size 1 使用单束解码；默认保留 3，因此必须在启动命令中显式指定 1。需要同时对照识别文本，不能把识别错误当作提速成功。
- --warmup 在监听 HTTP 前执行短模型推理并实际消费惰性 segments，降低首次请求的冷启动影响。服务启动会较慢，预热完成后才接受任务。
- --initial-prompt 可提供简短词汇提示；默认空，不强制改写实际识别文本。
- --no-vad-filter 是可选对照参数，用来测量服务端神经 VAD 的额外开销；默认保留 VAD 和已有静音/低置信度保护。即使关闭神经 VAD，原生音频能量保护仍执行。仅在分段音频可靠、安静环境下做对照，检查误识别，不能将其作为通用默认配置。
- 请求仍串行推理，不通过增加 HTTP workers 重复加载模型；不在每段语音上做多次推测转写，以免进一步放大 CPU 工作量。

接口参数已核对 [faster-whisper 官方实现](https://github.com/SYSTRAN/faster-whisper/blob/master/faster_whisper/transcribe.py)。本次没有改动模型权重或声称已获得某个实际加速倍率。

## 1. 先记录基准

同步 benchmark_asr.py，准备 2–5 秒的真实中文指令 WAV，单声道 PCM16 16 kHz。不要使用静音文件；建议内容包含工作目录查询。脚本不生成假转写，会返回每轮实际文本，空文本或 --expect 不匹配时退出码为 1。

可将其他采样率的真实录音转换为基准文件（机器需已安装 ffmpeg）：

```bash
ffmpeg -i /absolute/path/to/real-speech.wav -ac 1 -ar 16000 -c:a pcm_s16le /tmp/asr-benchmark-16k.wav
python /nas/disk2/80234707/work/vLLM-Omni-S2S/code/vllm-omni-pr-7346-gander/examples/online_serving/gander_brain/benchmark_asr.py \
  --audio /tmp/asr-benchmark-16k.wav --language zh --runs 5 --warmup-runs 1 \
  > /tmp/asr-before.json
```

先在旧 ASR 配置上执行，后面重复使用同一 WAV。旧服务没有 timing 也可以测试，请求耗时仍会记录。median_request_ms 为排除预热轮次后的请求耗时中位数，median_rtf 为请求耗时/音频时长，不是模型实时吞吐承诺；samples 中保留所有识别文本供核对。

## 2. 同步并重启 ASR，启用低延迟参数

同步原生 asr.py 到 Linux 的原生工程。停止旧 8995 ASR，使用当前 ASR 模型目录替换下面的路径；需要本地 faster-whisper/CTranslate2 权重，不能使用 Gander 权重。

```bash
export PYTHONPATH="/nas/disk2/80234707/work/Gander/code/Omni-Interaction-Agent/minicpm_ft${PYTHONPATH:+:$PYTHONPATH}"
python -m mcpmft.infer.asr \
  --model /absolute/path/to/current-faster-whisper-model \
  --device cpu --compute-type int8 \
  --beam-size 1 --cpu-threads 4 --language zh --warmup \
  --host 127.0.0.1 --port 8995
```

这是 CPU/int8 对照方案。当前部署如果使用 CUDA，保留其已验证的 device/compute-type/device-index 设置，不必改成 CPU。/health 展示实际 beam_size、cpu_threads、compute_type、language、vad_filter，确认参数生效。

```bash
curl --fail http://127.0.0.1:8995/health
python /nas/disk2/80234707/work/vLLM-Omni-S2S/code/vllm-omni-pr-7346-gander/examples/online_serving/gander_brain/benchmark_asr.py \
  --audio /tmp/asr-benchmark-16k.wav --language zh --runs 5 --warmup-runs 1 \
  > /tmp/asr-after-beam1.json
```

再分别以 --cpu-threads 8（重启 ASR）运行同一基准，比较 median_request_ms 和各轮文本。选择在实际 CPU/容器配额、Gander 同时运行的情况下表现更好的参数；线程越多不一定越快。如果单束解码漏词/误识别明显，比较 --beam-size 2，必要时回到 3。预热主要影响首轮，基准脚本排除的 warmup-runs 不会掩盖稳态性能问题。

可选：另做 --no-vad-filter 对照，使用新的结果文件保存并检查误识别；词汇提示、VAD 和线程变化一次只改一项，才知道哪项改善速度或质量。

## 3. 若推理仍接近 9–15 秒

queue_ms 小但 inference_ms 很大时，继续减少桥接停顿无法解决主要瓶颈。先记录 /health 中当前模型、设备和计算类型。若当前是较大 Whisper 模型，可在本地已有的多语言 base/small 模型上跑同一套对照，并检查目录/文件名/故事名称等识别准确率。本示例不会自动下载或替换现有模型。

如有独立可用 GPU，可另外评估 --device cuda --device-index N --compute-type float16；N 必须是实际可用的设备。不要直接将 ASR 放到已被 Gander 占满的 GPU 上。CUDA 路径的运行库兼容性沿用当前 faster-whisper/CTranslate2 安装要求，需要在实际环境确认。

## 4. 接回实时会话

同步 voice.py、live_voice.py、chat.js 等桥接修改，重启 8084，强制刷新网页。桥接继续使用 --asr-url http://127.0.0.1:8995 --asr-language zh。此次 ASR 优化无需重启 8091 Gander 服务。

对话中观察转写状态、turn_final.asr_ms、turn_final.server_timing，并听取/查看真实识别文本。将服务时间与请求时间对照：服务推理低但请求时间高时再检查网络、服务排队或 CPU 调度；服务推理时间本身高时调整推理配置和模型。默认 600 ms 分段停顿维持不变，避免为了表面更快而截断用户指令。

## 本地验证范围

42 项 Python 回归、Node 对话事件流和语法检查通过。测试覆盖 ASR 参数透传、语言缺省/覆盖、预热消费惰性推理、实际 ASR HTTP 处理函数计时、静音不调用模型及原有 Brain 链路。faster-whisper 模型使用测试替身，尚未在你的 Linux CPU/GPU 上测量；实际提速和识别质量以同 WAV 的 before/after 报告为准。
