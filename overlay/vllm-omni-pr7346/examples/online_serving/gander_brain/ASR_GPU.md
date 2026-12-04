# 将现有 ASR 服务迁移到 GPU

当前原生 asr.py 已支持 CUDA，无需修改 Gander 或 Brain 执行代码。使用独立 ASR 虚拟环境，保留 8995 的 HTTP 协议，8084 桥接继续连接同一 ASR URL。

## 1. 选择 GPU

```bash
nvidia-smi
nvidia-smi --query-gpu=index,name,memory.total,memory.used,memory.free --format=csv
```

选择有足够空闲显存的卡，优先独立于 Gander 使用的卡。下面以物理 GPU 1 为例，必须换成服务器实际可用卡号。模型大小决定显存需求，本示例不承诺固定显存占用或加速倍率。nvidia-smi 的 CUDA Version 是驱动支持信息，不表示所需 cuDNN 已安装。

## 2. 建立独立 GPU ASR 环境

```bash
python3.12 -m venv /nas/disk2/80234707/work/Gander/workspace/gander-vllm/.venv-asr-gpu
source /nas/disk2/80234707/work/Gander/workspace/gander-vllm/.venv-asr-gpu/bin/activate
python -m pip install --upgrade pip
python -m pip install -r /nas/disk2/80234707/work/vLLM-Omni-S2S/code/vllm-omni-pr-7346-gander/examples/online_serving/gander_brain/requirements-asr.txt
python -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
```

当前 faster-whisper 官方说明：近期 CTranslate2 GPU 运行需要 CUDA 12 的 cuBLAS 与 cuDNN 9。本指南使用独立环境的 pip NVIDIA 库安装方式；不要在现有 vLLM 环境里随意更换其 CUDA/cuDNN 依赖。驱动仍必须能够支持所装 CUDA 12 运行库。已有系统 CUDA/cuDNN 若确实匹配，也可沿用系统库路径。

来源：[faster-whisper GPU requirements](https://github.com/SYSTRAN/faster-whisper#gpu)、[CTranslate2 installation](https://opennmt.net/CTranslate2/installation.html)。

## 3. 设置库路径与 GPU 可见性

在同一个已激活 ASR 环境的终端执行：

```bash
export LD_LIBRARY_PATH="$(python -c 'import os, nvidia.cublas, nvidia.cudnn; print(os.path.join(nvidia.cublas.__path__[0], "lib") + ":" + os.path.join(nvidia.cudnn.__path__[0], "lib"))')${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CUDA_VISIBLE_DEVICES=1
export PYTHONPATH="/nas/disk2/80234707/work/Gander/code/Omni-Interaction-Agent/minicpm_ft${PYTHONPATH:+:$PYTHONPATH}"
```

物理 GPU 1 经过 CUDA_VISIBLE_DEVICES 映射后，是本进程的逻辑 GPU 0。因此启动时使用 --device-index 0，而不是 1。这些环境变量只作用于此终端启动的 ASR，不会更改已经运行的 Gander 进程。

确认 CTranslate2 可用：

```bash
python -c 'import ctranslate2; print("CTranslate2:", ctranslate2.__version__); print("CUDA devices:", ctranslate2.get_cuda_device_count()); print("Compute types:", ctranslate2.get_supported_compute_types("cuda", 0))'
```

如果此步骤加载库失败，先修复 CUDA/cuDNN/驱动依赖，不要启动服务后才继续排查。该步骤不等同于模型推理成功，后面还要进行真实录音测试。

## 4. 重启 8995 ASR

结束原 CPU ASR，避免端口冲突。将下面 --model 路径替换成当前实际 faster-whisper/CTranslate2 模型目录；CPU 使用的同一 CT2 模型目录可继续用于 GPU，不是 Gander 模型目录。原生服务 local_files_only=True，不会自动下载模型。

```bash
python -m mcpmft.infer.asr \
  --model /absolute/path/to/current-faster-whisper-model \
  --device cuda --device-index 0 --compute-type float16 \
  --beam-size 1 --language zh --warmup \
  --host 127.0.0.1 --port 8995
```

先使用 float16。如果硬件支持、显存比较紧，可在同录音对照中测试 --compute-type int8_float16，支持情况以 get_supported_compute_types 的输出为准。--cpu-threads 主要控制 CPU 推理线程，不是 GPU 提速的主要参数。

另一个终端检查：

```bash
curl --fail http://127.0.0.1:8995/health
nvidia-smi
```

health 应显示 device=cuda、compute_type=float16、beam_size=1、language=zh。nvidia-smi 应看到 ASR 的 Python 进程占用选择的 GPU；启动预热日志完成后再测试。health 不能单独证明准确识别。

## 5. 真实音频与 CPU/GPU 对照

使用之前 CPU 基准的同一份单声道 PCM16 16 kHz WAV：

```bash
python /nas/disk2/80234707/work/vLLM-Omni-S2S/code/vllm-omni-pr-7346-gander/examples/online_serving/gander_brain/benchmark_asr.py \
  --url http://127.0.0.1:8995 \
  --audio /tmp/asr-benchmark-16k.wav \
  --language zh --runs 5 --warmup-runs 1 \
  > /tmp/asr-gpu.json
```

比较 median_request_ms、median_rtf、samples 中实际识别文字及 timing.inference_ms。和之前不同句子的日志直接比较，不能得到可靠加速倍率。

## 6. 接入现有 Gander 页面

8084 仍使用 --asr-url http://127.0.0.1:8995 --asr-language zh。URL 不变，无需因迁移 GPU 而重启 8091；结束旧实时会话，等待 GPU ASR ready 后再开始新会话即可。若 ASR 位于另一台机器，只需调整 8084 的 --asr-url 为可访问地址。

测试“当前工作目录路径是什么”，随后执行期间要求讲故事，检查完整转写、accepted、实际结果和故事后补报。当前新版前端、Runtime/Brain 和任务沙箱配置均保持现状。

## 常见问题

- libcublas.so.12 / libcudnn.so.9 缺失：确认在 ASR 虚拟环境安装库，并在启动 Python 前设置该环境的 LD_LIBRARY_PATH。
- libcudnn.so.8 或版本不兼容：说明当前环境/安装版本与 CUDA 12 + cuDNN 9 路径不匹配；提供完整版本和错误再调整，不在 vLLM 环境中盲目降级。
- CUDA driver insufficient / no CUDA devices：检查驱动与库版本、容器 GPU 可见性和 CUDA_VISIBLE_DEVICES 指定的物理卡号。
- CUDA OOM：选择有更多空闲显存的独立卡，或对照较小多语言模型 / 支持的 int8_float16。不要把已经占满的 Gander GPU 当作默认目标。
- GPU ASR 仍慢：检查 health 是否确为 cuda、ASR 进程是否在所选 GPU、同卡其他任务负载，以及 inference_ms 和 queue_ms；继续使用同一音频测量。

本指南核对了当前源码参数和官方 GPU 要求，未在本机实际部署 NVIDIA ASR。最终以服务器模型加载、真实音频识别和基准结果为准。
