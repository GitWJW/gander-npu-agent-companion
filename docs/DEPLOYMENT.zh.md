# Gander NPU + OpenCode 交付部署（2026-12-04）

本包冻结当前实际工作区的未合入社区变更，保留 Gander 双会话全双工、插话、独立 ASR、Agent Lean/Coordinator、任务确认/取消/执行状态、结果回注与语音播报、附件上传及 Codex/OpenCode 切换。**基线仓库从社区拉取，本包只含补丁、新增源码、配置、脚本及依赖清单，不传权重、原有工作区数据、会话/日志、API Key、容器镜像或 OpenCode 二进制。**

## 1. 服务器与镜像

当前实际环境：Ubuntu 22.04.5 / aarch64 / Python 3.12.13（`/usr/local/python3.12.13/bin/python`）/ CANN 9.3.0 / torch 2.10.0+cpu / torch_npu 2.10.0.post7 / Triton 3.6.0 / triton_ascend 3.6.0.post2。NPU 为两颗 Ascend 910 系列、每颗约 64 GiB HBM。原服务 `npu-smi` 观察约 39.2 GiB 和 16.1 GiB（包含 ASR 和系统占用；实际峰值随负载变化），不应以此作为更小卡的容量保证。

当前容器已安装的发行包是 vllm 0.34.0+empty、vllm_ascend 0.19.1rc2.dev3635+g19c063b54、vllm-omni 0.34.0+npu；运行时通过 PYTHONPATH 覆盖为 0.31.0 的兼容源码。**保留镜像中已编译的 NPU/Torch/底层依赖，不要直接 pip 升降级三套框架。**

### 镜像选择优先级

1. 优先复用原 HiDevLab 相同镜像及 digest（由平台或宿主机导出镜像信息）。容器内无法得知其实际镜像引用，不能把社区推荐镜像说成原容器的确切镜像。在原宿主机：
   ```bash
   docker inspect --format '{{.Config.Image}} {{.Image}}' <原容器名或ID>
   docker image inspect <镜像名或ID> --format '{{json .RepoDigests}}'
   ```
2. 如果没有权限获取原镜像，优先尝试公开 **vLLM-Omni NPU 0.34.0** 镜像（A2/910B Ubuntu，已确认公开 registry 存在活动 manifest、linux/arm64 子 manifest，镜像配置的 CANN_VERSION=9.3.0 和 Python 路径与原环境一致；尚未在新机器实际拉起验证）：
   ```bash
   docker pull --platform linux/arm64 quay.io/ascend/vllm-omni:v0.34.0
   # 对应 2026-12-04 查询的活动 manifest digest；可固定：
   docker pull --platform linux/arm64 quay.io/ascend/vllm-omni@sha256:333cf2cc24da537be6b8bb7f6b740f375dce2efdc78194e900e3ba8b6eeb1fd6
   ```
   它通常比只拉 vLLM-Ascend 更省事，因为已包含 Omni、其运行依赖和 NPU 扩展。硬件若为 A3 或其他产品，需按官方硬件对应 tag 和驱动矩阵选择，不能混用 A2/A3 镜像。
3. 当前容器内原版 Omni Dockerfile 的基础镜像为 `quay.io/atlas-ci/vllm-ascend:v0.34.0`，该 tag 的 manifest 可访问（sha256:4ec880dc132cc9c3993d914039b2879db5db4f432ef36211417fcdcb9249d590）；原版 Ascend Dockerfile 基础为 `swr.cn-north-12.myhuaweicloud.com/atlas_inference/cann:9.3.0_20261113161300-910b-ubuntu22.04-py3.12`。这属于构建配方，不等同于已确认正在运行的容器 image ID。
   若只能拉 Ascend 基础镜像，推荐按原版 Omni Dockerfile 补齐完整 NPU 依赖，而非裸装某个 Omni wheel：
   ```bash
   git clone https://github.com/vllm-project/vllm-omni.git omni-image-build
   cd omni-image-build
   git checkout 06a28821a7f72bdb436c3df656b10f67fded0846
   docker build -f docker/Dockerfile.npu --build-arg VLLM_ASCEND_IMAGE=quay.io/atlas-ci/vllm-ascend --build-arg VLLM_ASCEND_VERSION=v0.34.0 -t gander-omni-base:0.34 .
   ```
   该构建路径未在新服务器执行；以环境预检及最终模型实际加载为准。PR 所在旧版本 Dockerfile 使用 0.31.0 Ascend 构建线，旧 Ascend v0.31.0rc1 的 CANN 基线是 9.2.0，与当前 9.3.0 不同，不作为本次首选。

参考： [Omni NPU Dockerfile](https://github.com/vllm-project/vllm-omni/blob/v0.34.0/docker/Dockerfile.npu) · [Omni 镜像仓库](https://quay.io/repository/ascend/vllm-omni?tab=tags) · [Ascend 官方源码](https://github.com/vllm-project/vllm-ascend) · [PR #7346](https://github.com/vllm-project/vllm-omni/pull/7346)。

### 在宿主机启动容器（示例，先确认设备编号）

确保已正确安装匹配的 NPU 驱动与固件、Docker。检查 `npu-smi info` 与 `ls -l /dev/davinci*`，按实际设备调整下面的 0、1 和驱动挂载路径。以下命令针对 Ubuntu A2 示例，镜像以第 1/2 项实际选择为准。建议新容器专用于验证，确认端口未被占用。

```bash
mkdir -p /opt/gander /data/models
# 将已审核的参考工程 clone 到 /opt/gander；模型可提前下载到 /data/models
cd /opt/gander
git clone https://github.com/GitWJW/gander-npu-agent-companion.git
export IMAGE=quay.io/ascend/vllm-omni:v0.34.0
docker run -dit --name gander-validation --network host --shm-size=16g \
  --device /dev/davinci0 --device /dev/davinci1 \
  --device /dev/davinci_manager --device /dev/devmm_svm --device /dev/hisi_hdc \
  -v /usr/local/dcmi:/usr/local/dcmi:ro \
  -v /usr/local/bin/npu-smi:/usr/local/bin/npu-smi:ro \
  -v /usr/local/Ascend/driver/lib64:/usr/local/Ascend/driver/lib64:ro \
  -v /usr/local/Ascend/driver/version.info:/usr/local/Ascend/driver/version.info:ro \
  -v /etc/ascend_install.info:/etc/ascend_install.info:ro \
  -v /opt/gander:/workspace/work/gander \
  -v /data/models:/workspace/models \
  "$IMAGE" bash
docker exec -it gander-validation bash
```

使用 host 网络是为了保持三个服务只监听 127.0.0.1，同时宿主机可通过 SSH 转发访问；不需对外开放模型端口。其他容器平台按实际 NPU 注入方式配置。若服务器本身已有匹配环境，可直接在现有容器内从下一步开始。

## 2. 安装固定社区源码和本地变更

在容器内（部署根目录可改，原 launcher 采用相对目录结构）：

```bash
cd /workspace/work/gander/gander-npu-agent-companion
export PATH=/usr/local/python3.12.13/bin:$PATH
source /usr/local/Ascend/ascend-toolkit/set_env.sh
source /usr/local/Ascend/nnal/atb/set_env.sh
./scripts/preflight.sh
sha256sum -c SHA256SUMS
./bootstrap.sh
./install-deps.sh
./scripts/preflight.sh
```

预检应有两颗可见 NPU，逐卡简单计算通过，且最后三套 Python 模块来源显示为 `code/` 下对应源码。若基础环境版本与 `requirements/base-observed.txt` 不符，不要盲目覆盖底层包；先选择兼容镜像。原脚本固定 Python 路径，别的 Python 安装路径需统一适配所有 launcher；不得混用系统 Python。

`bootstrap.sh` 根据 `sources.tsv` fetch 固定提交、应用 patch、复制新增文件（冲突立即停止），不是拉社区最新 main。清单如下：

| 源码 | 基准 | 本地改动 |
|---|---|---|
| vLLM | v0.31.0 / db9527a | 无，源码覆盖 |
| vLLM-Ascend | v0.31.0rc1 / 5e40bc7 | RMSNorm 无 bias 的 torch_npu 回退 |
| vLLM-Omni | PR #7346 / 313b1a1 | NPU MRv1、全双工、流式/打断等核心及前端修复；新增完整 gander_brain 和启动配置 |
| Omni-Interaction-Agent | 847ad12 | Runtime gateway 的 Agent 状态/调度修复 |
| Omni-Interaction-Agent（独立 ASR 源码路径） | b3d8a3d | 仅原生 ASR/VAD 文件的已使用补丁 |

同一社区 Gander 仓库之所以保留两个基准，是当前实际的 Runtime 和 ASR 路径不同；没有携带参考工程的其他未使用改动。脚本不安装或改写原镜像中的 editable 包；用启动时 PYTHONPATH 实际加载三套固定源码。这就是此部署版本的手工源码安装方式。Ascend 的 catlass 子模块属于编译所需；现方案用镜像既有底层扩展、不从头编译，所以不初始化该子模块。若重新编译应遵循对应 Ascend 的安装说明处理 ABI，而不是任意复制不同版本的 .so。

`install-deps.sh` 下载固定 OpenCode v1.2.27 ARM64 CLI，按实际安装版本补充三个隔离依赖目录：`.gander-deps`、`.gander-asr-deps`、`.gander-qwen-asr-deps`，其中 Qwen ASR 使用 Transformers 4.57.6，主模型保留镜像 Transformers 5.19.0。使用 `--no-deps --target` 不升级 NPU 基础环境。局域网不可访问 GitHub/PyPI/Hugging Face 时应通过批准的镜像源或先在有网机器下载对应固定版本；不需要把全社区源代码重复打包。

## 3. 模型权重

当前稳定部署实际使用 [Gander-Omni/Gander](https://huggingface.co/Gander-Omni/Gander) 和 [Qwen/Qwen3-ASR-1.7B](https://huggingface.co/Qwen/Qwen3-ASR-1.7B)（第二张 NPU，BF16）。不是先前 0.6B 的默认 launcher。可另下载 [Qwen/Qwen3-ASR-0.6B](https://huggingface.co/Qwen/Qwen3-ASR-0.6B) 并修改环境配置以节省资源。当前 Gander release manifest 中 Thinker/Talker 都是 materialized 完整权重，采用 PR compose 路径，不需要另下载 MiniCPM-o 基座；faster-whisper 仅作为 VAD 等 Python 依赖，不需要独立 Whisper 权重（除非回退 Whisper ASR）。模型下载约数十 GB，留足磁盘。

```bash
hf download Gander-Omni/Gander --revision 24fc4cc8543f95daf99be53b6199403a7732688f --local-dir /workspace/models/Gander
hf download Qwen/Qwen3-ASR-1.7B --local-dir /workspace/models/Qwen3-ASR-1.7B
# 可选：hf download Qwen/Qwen3-ASR-0.6B --local-dir /workspace/models/Qwen3-ASR-0.6B
cp deploy.env.example deploy.env
chmod 600 deploy.env
# 编辑 deploy.env，填写本机模型真实路径及外部模型服务；不要写密钥
./scripts/prepare-model.sh
ls -l gander-model
```

若目标环境缺 `hf` 命令，在独立下载环境安装 Hugging Face CLI，避免改变推理镜像。Gander revision 来自本机下载缓存元数据；1.7B 原权重通过 ModelScope master 下载（本机 .mv 记录 CreatedAt:1769775387），也可在独立下载环境使用 `modelscope download --model Qwen/Qwen3-ASR-1.7B --local_dir /workspace/models/Qwen3-ASR-1.7B`。目标机应记录实际下载版本。compose 会生成索引、配置和指向权重的软链接，因此模型目录必须保持挂载，不要复制这些指向旧路径的软链接到其他主机。

## 4. 配置 OpenCode

编辑 `deploy.env`（必填真实 URL 与精确模型 ID）。默认 lean，8192 输出 tokens 与当前实际 OpenCode 服务一致。示例：

```bash
export GANDER_BACKEND_CLI=opencode
export GANDER_ENABLE_BRAIN=1
export GANDER_BRAIN_MODE=lean
export GANDER_OPENCODE_BASE_URL='http://YOUR_MODEL_SERVER:8000/v1'
export GANDER_OPENCODE_MODEL='qwen3.6-35b-a3b'
export GANDER_OPENCODE_CONTEXT_TOKENS=32768
export GANDER_OPENCODE_OUTPUT_TOKENS=8192
export GANDER_OPENCODE_TIMEOUT=600
export GANDER_OPENCODE_WRITE_APPROVAL=ask
export GANDER_WEB_PORT=7863
```

URL 是 OpenAI 兼容 API 基址（vLLM、SGLang 或符合协议的云 API）。需要流式 chat completions、工具调用、tool role 多轮回传；Coordinator 还需要稳定结构化任务规划。模型名必须匹配服务实际 ID，上下文/输出上限不得超过真实服务限制。OpenCode CLI 本身不占 NPU 显存，推理由外部模型服务负责；若模型服务也在本机需另评估剩余 HBM。若配置认证，在启动 Web 的同一 shell 输入密钥，不保存文件或命令历史：
```bash
read -rsp 'API key: ' GANDER_OPENCODE_API_KEY; echo
export GANDER_OPENCODE_API_KEY
```
如果模型服务无认证，保持变量未设置即可。当前任务工作区、文件内容可能被送到你配置的外部模型服务；业务数据需经过授权。当前 main 的模板默认使用写审批 `ask`；旧 alpha 标签的模板仍为 `allow`，仅建议在可信隔离工作目录使用；不应把系统根目录、私密目录当作任务工作区。Web 无面向公网的认证保障，只在可信网络通过 SSH 或带 TLS/认证的网关访问。

## 5. 启动（三个进程，分别写日志）

以下命令均从交付包解压后的根目录执行；每次新的 shell 启动前确保 CANN 环境已经 source。先确认 NPU 空闲，三个端口 8091/8995/7863 未占用。

```bash
# 模型：NPU 0 Thinker/Talker；NPU 1 Code2Wav
nohup ./scripts/start-model.sh > logs/gander-model.log 2>&1 &
echo $! > logs/gander-model.pid
# ASR：NPU 1，Qwen3-ASR-1.7B
nohup ./scripts/start-asr.sh > logs/gander-asr.log 2>&1 &
echo $! > logs/gander-asr.pid

# 权重加载完成后健康检查，失败时先看对应日志，不反复启动。
curl -fsS http://127.0.0.1:8091/health
curl -fsS http://127.0.0.1:8995/health
# ASR 返回 device: npu:1 和 Qwen 模型路径。

# 已按第 4 节配置认证的同一 shell
./scripts/start-web.sh --check-config
nohup ./scripts/start-web.sh > logs/gander-web.log 2>&1 &
echo $! > logs/gander-web.pid
./scripts/check-services.sh
```

前端访问（本地 Win10 CMD / PowerShell 或其他客户端）：
```bash
ssh -N -L 7863:127.0.0.1:7863 user@YOUR_SERVER
```
保持 SSH 连接，浏览器打开 `http://127.0.0.1:7863/` 并授权麦克风。若服务需跳板机，使用自己的 `-J` 配置。若本地 7863 已占用，可将 SSH 左侧改成 17863，浏览器访问 17863。前端标题显示 CLI、执行模型及模式，Workspace Files 可上传附件。

切换 coordinator：等待所有任务结束、关闭浏览器会话，确认 `logs/gander-web.pid` 属于当前启动的网关后使用 `kill -TERM "$(cat logs/gander-web.pid)"`，修改 deploy.env 中 `GANDER_BRAIN_MODE=coordinator`，重新执行 Web 配置检查及启动即可。模型和 ASR 不需要重启。修改 `GANDER_BACKEND_CLI=codex` 切回旧 Provider（需自行配置已兼容的 Codex CLI 和其模型认证）。停止整个服务时按 Web、ASR、模型顺序结束确认过的各 PID；不可全局 pkill Python 或其他服务。

## 6. 验收

- 服务：`./scripts/check-services.sh`、`npu-smi info`。前端 `/brain/config` 应显示 `backend_cli: opencode`、正确模型、模式、`max_sessions: 2`。
- 双会话真实音频（模型启动就绪）：
  ```bash
  cd code/vllm-omni-pr7346
  ./smoke-gander-npu.sh /tmp/gander-npu-duplex-check
  ```
- 独立验证 Agent 实际任务（在可信测试目录中）：
  ```bash
  # 回到交付根目录
  source deploy.env
  cd code/vllm-omni-pr7346
  mkdir -p var/gander-brain/deploy-fixture
  printf '部署测试文件\n' > var/gander-brain/deploy-fixture/brain-proof.txt
  python examples/online_serving/gander_brain/verify_brain.py \
    --backend-cli opencode --opencode-bin ../../.gander-opencode/bin/opencode \
    --opencode-base-url "$GANDER_OPENCODE_BASE_URL" --opencode-model "$GANDER_OPENCODE_MODEL" \
    --brain-mode lean --workspace "$PWD/var/gander-brain/deploy-fixture" --expect brain-proof.txt --timeout 180
  ```
  Coordinator 重复测试，将 `--brain-mode lean` 换为 `coordinator`。可选规划模型需与服务配置一致。
- 前端真实语音：普通问答→长语音中插话→旧语音及时停止且新语音播放→检查每句 ASR 字幕；发起创建报告/读取文档/编写代码→任务运行时继续普通对话→检查任务状态、文件内容、结果自然语音播报→确认/拒绝、取消、倒序列表、附件上传；两个标签页同时对话，确认会话隔离。两种模式分别验证，不能仅以任务状态或文本输出判定真实音频通过。
- 自动回归（无须真实外部模型 API，使用测试 fixture）：
  ```bash
  cd code/vllm-omni-pr7346
  export PYTHONPATH="$PWD:$PWD/../../.gander-asr-deps:$PWD/../Omni-Interaction-Agent/minicpm_ft"
  export GANDER_TEST_OPENCODE_BIN="$PWD/../../.gander-opencode/bin/opencode"
  python -m unittest discover -s examples/online_serving/gander_brain -p 'test_*.py'
  # 可选 Node 24+，仅用于前端自动测试；线上无需 Node
  node --test examples/online_serving/gander_brain/test_*.cjs tests/examples/test_realtime_web_profiles.cjs
  ```

日志：`logs/gander-model.log` / `logs/gander-asr.log` / `logs/gander-web.log`；每会话任务日志在 `code/vllm-omni-pr7346/var/gander-brain/`（bridge.jsonl、任务账本、OpenCode 子进程日志）。不要把含真实业务内容的日志与工作区对外分享。

其他说明见源码 overlay 的 `examples/online_serving/gander_brain/OPENCODE.md`、`QWEN_NPU_ASR.md`、`COORDINATOR.md`。旧文档中的端口、路径或 0.6B 默认值，以本交付 README 和 deploy.env 为准。新服务器推理性能和稳定性需要按本节现场验收，当前机器的回归证明不代表新硬件已经实测。
