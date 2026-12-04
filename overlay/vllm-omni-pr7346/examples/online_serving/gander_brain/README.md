# Gander Brain：实时语音与 Lean Agent

后台 CLI 可选 Codex 或 OpenCode；Qwen、DeepSeek 等 OpenAI 兼容服务接入和切换方式见 [OPENCODE.md](OPENCODE.md)。

Ascend NPU 当前部署与验证请以 [LEAN_NPU.md](LEAN_NPU.md) 为准。以下旧示例包含高级验证参数和兼容文字模式。

当前页面已迁移为原生“前端优化版本”的暗色三栏控制台。迁移范围、部署和不影响 Brain 的回归验证见 [FRONTEND_MIGRATION.md](FRONTEND_MIGRATION.md)。

这个示例保留 vLLM-Omni 作为 Gander 实时语音推理服务，额外运行一个 CPU WebSocket 桥接服务。桥接使用相邻 `Omni-Interaction-Agent` 源码中的 `GanderGateway(mode="lean")`、`TaskToolHandler`、SQLite ledger 和 `CodexWorkerProvider`，不加载原生 Gander 模型，也不引入 coordinator 模型。

```text
浏览器（Start session 持续 PCM → Gander + 自动分段 ASR / 播放 ACK）
       ↕ 8084：会话和 Runtime/Brain 桥接
       ├─ vLLM-Omni:8091 → Gander → task_start(name)
       └─ 原生 lean Gateway → Codex app-server → 工具执行
                    → ledger / worker_delivery
                    → input.context.append → Gander 语音汇报
```

Brain 在这里依赖 Codex CLI、有效登录和可用模型服务。Gander 负责决定调用 `task_start`、实时交互和结果汇报；Codex 执行后台任务。网页不会用固定 Python 文件列表冒充 Brain。

## MVP 范围

网页默认实时语音任务模式，需要 `--asr-url`；使用下文传统文字验证步骤时先取消网页实时模式勾选。当前 lean 默认 `--task-slate-mode off`：保留工具回执与 worker_delivery 的 runtime_event 追加及 applied 确认，不做动态 task_slate/KV 重建。下文关于 slate/epoch 重建的说明仅适用于显式 `--task-slate-mode rebuild` 的高级测试模式。

- 每次连接绑定一条完整任务，可由语音录音和原生 ASR 转写产生，也可直接填写文字。模型的 `name` 只是任务标签。完整转写持久化为原生 `TurnEnvelope.final_asr`，不会拿短标签代替任务指令。
- 当前 Ascend 启动脚本支持两个独立活动会话。实时语音模式支持多项任务，每个用户语音轮次仅一次任务动作，重复 `call_id` 去重；兼容文字模式仍每会话一项任务。
- 实时语音模式开放原生 task_start/task_send/task_resolve，由 Gander 识别任务、追加、侧问和取消等意图；页面文字控制仍保留。
- 复用原有麦克风、PCM、实时音频和真实播放 ACK；Ascend 控制台支持摄像头和屏幕共享。上下文重建更新 epoch；实时模式中已受理的后台任务结果可跨后续对话 epoch 投递，旧 epoch 的同步工具回执仍保持隔离。
- 工具受理回执只发一次。后台消息使用 `runtime_event`，等模型 `context.applied` 确认后才标记送达，完整结果可从 UI/ledger 查阅。
- 通用入口默认只读；Ascend Lean 启动脚本使用 workspace-write 与专用工作区文件工具。连接关闭会结束对应 Runtime，暂不支持跨连接恢复。

Start session 内实时语音任务（无需独立录音）完整部署、验收及限制见 [VOICE.md](VOICE.md)。

## 1. 环境准备

以下 Linux 命令从 `vllm-omni-pr-7346-gander` 根目录执行。GPU 环境继续使用你已经部署的 vLLM / vLLM-Omni。CPU 桥接可以独立虚拟环境运行，无需安装 Torch。

```bash
python -m venv .venv-brain
source .venv-brain/bin/activate
pip install -r examples/online_serving/gander_brain/requirements.txt
codex --version
codex login status
codex app-server --help
```

未登录时在服务所在机器执行 `codex login`。必须保留原生 Runtime 源码：默认读取 `../Omni-Interaction-Agent`；路径不同使用 `--native-source /absolute/path/Omni-Interaction-Agent`。只使用它的 Runtime 和协议模块，当前 checkout 作为兼容性基准，没有把原生推理栈装进 vLLM 环境。

CLI 会探测 app-server 的 `--stdio` / `--listen stdio://` 支持。Windows 可指定 `--codex-bin C:\nvm4w\nodejs\codex.cmd`，不要传 PowerShell 的 `.ps1` 包装器。

Brain 默认使用 Codex 配置中的模型；可用 `--brain-model 实际可用的Codex模型ID` 覆盖。它与 `--model` 指定的 Gander 模型不同。

原生 provider 会建立独立 Codex home 并复制登录配置。运行状态与认证缓存默认在 `var/gander-brain/`，已经加入 Git 忽略。该目录只供服务账户访问，不应作为静态目录或提交到仓库。日志中任务文字和结果保留，音频被省略。

## 2. 先验证真实 Brain（不需要 GPU）

先使用一个内容已知的目录，证明后台执行而不是语言模型猜测目录。

```bash
mkdir -p var/gander-brain/fixture
printf 'verification fixture\n' > var/gander-brain/fixture/brain-proof.txt
python examples/online_serving/gander_brain/verify_brain.py \
  --workspace "$PWD/var/gander-brain/fixture" \
  --expect brain-proof.txt --timeout 180
```

成功条件：退出码 0，`status=completed`，真实结果包含 `brain-proof.txt`。输出给出 `task_id` 和证据目录，保存 `verification.json`、`ledger.sqlite` 和 Codex stderr。这个脚本直接调用原生 Runtime，不经过 Gander，因此只证明 Brain 能运行，不能证明 Gander 委派或语音汇报。

再验证自己的工作目录：

```bash
python examples/online_serving/gander_brain/verify_brain.py \
  --workspace /absolute/path/to/your/project \
  --task '请调用真实文件系统工具，列出当前工作目录的一层文件与目录，分别标注文件和目录。只读，不修改任何文件。'
```

如果超时、登录失效或模型服务不可用，脚本返回非零；查看证据目录的 `codex/codex-app-server.stderr.log`。`task_start` 被接受并不等于任务成功。首次 CPU 实测的失败原因见下面记录。

如果任务 `status=completed` 但 `--expect` 失败，说明 Runtime 终态不等于验收通过。脚本现在单独输出 `verification_status`、`validation_errors` 和 `diagnostic_hints`；空结果或只有 `{"status":"success"}` 的占位结果也会失败。

诊断重跑时增加 `--trace-codex`，会在证据目录写入 `codex-events.jsonl`：保留 `item/started`、`item/completed`、`turn/completed` 和 error 通知，不改变原生消息队列或解析结果。文件可能包含工具输出和项目内容，只在诊断时开启。检查 `commandExecution` 的命令、工作目录、退出码、输出，以及 `agentMessage` 的原始最终文字：

- 原始回复的 `full_result` 就只有 success：模型没有给出任务内容，先使用明确要求把实际文件名写入 `full_result` 的任务提示，检查实际模型配置和工具执行。
- 原始回复包含完整文件列表，但 `verification.json.result` 丢失：对照 `--native-source` 的 provider 解析与 final-message 拼接逻辑修复。报告包含 provider 源文件路径和 SHA256，便于区分服务器和本地版本。
- 出现 duplicated JSON prefix 修复日志：说明返回文本或拼接曾异常；修复日志本身不证明修复后的内容正确。以原始最终消息和工具事件定位。

`--expect` 仍只检查返回结果是否包含指定字符串，不直接证明工具调用；真实执行还应核对工具事件与 fixture 内容。不要删除 `--expect` 来掩盖失败。

2026-10-10 结果契约修正：桥接 App Server 在原生 developerInstructions 后追加明确的主任务输出说明，并给 `turn/start.outputSchema.full_result` 增加字段描述。原生任务文字、状态、工具配置和解析结果保持原样；不会从 work_state 中补造文件列表。诊断日志额外记录 thread/start、thread/resume 和 turn/start 的相关请求字段，便于核对实际传入的指令与 schema。

对目录 fixture 的严格验证，可增加 `--require-command-execution`（自动开启 `--trace-codex`）。它要求记录到 `item/completed` 的 `commandExecution` 且 `exitCode=0`；没有命令事件时验收失败，不把 agentMessage 的“已经执行”当作执行证据。此选项仅针对使用 shell 命令的验证，其他 MCP 文件工具不计入这个命令检查。

```bash
python examples/online_serving/gander_brain/verify_brain.py \
  --workspace "$PWD/var/gander-brain/fixture" --expect brain-proof.txt \
  --require-command-execution --timeout 180 \
  --task 'Run a real shell command to list immediate files and directories in the working directory, including hidden entries. Put the actual directory path, entry names, types and counts into full_result. If shell tools are unavailable or fail, report failed with the actual error. Read only; do not modify files.'
```

如果仍只有 agentMessage，没有真实命令事件，检查实际 Codex 模型/模型服务的工具调用支持、有效 shell 工具配置，以及启动时的工具错误。可在同一 fixture 用独立 Codex CLI 做对照；不要因此开放写权限或关闭沙箱。若原始 full_result 仍为空，保留最新请求与回复用于定位；提示词修正不是实际执行成功的证明。

### outputSchema 与工具调用的兼容模式

服务器上的 Qwen3.8-27B 对照日志显示：独立 CLI 不带 output schema 时真实执行 `pwd && ls -la` 成功；带原生 FINAL_OUTPUT_SCHEMA 后没有命令事件，最终回复出现非法 JSON。这组结果指向该部署的结构化输出与工具调用组合问题，不代表所有模型或服务版本都有该问题。

`verify_brain.py` 和 `server.py` 现在均支持 `--brain-output-mode schema|prompt`，默认仍为 schema。针对上述部署使用 `--brain-output-mode prompt`：不发送 `turn/start.outputSchema`，把同一最终 JSON 格式作为额外文字输入；原生 Runtime、工具、只读沙箱、账本和结果解析保留。原始用户任务不被重写，完整答案仍必须进入 full_result。非 JSON、空结果、缺少标记或缺少要求的命令证据仍会失败，不从模型描述补造结果。

```bash
python examples/online_serving/gander_brain/verify_brain.py \
  --workspace "$PWD/var/gander-brain/fixture" \
  --brain-output-mode prompt --require-command-execution \
  --expect brain-proof.txt --timeout 180 \
  --task 'Use the shell tool to run pwd and ls -la. Report actual output in full_result. Do not infer file names. If execution fails, report failed and the exact tool error.'
```

独立 Brain 验证通过后，在桥接 server.py 的原有启动命令中同样增加 `--brain-output-mode prompt`。此兼容模式的本地自动化回归通过；真实服务器效果需要上述命令验证，不能仅凭增加参数宣布修复成功。

## 3. 启动 vLLM-Omni

使用原来的 GPU 环境和已验证的模型配置；以下是项目中 Gander 的启动方式：

```bash
vllm serve /path/to/composed/gander-model --omni --trust-remote-code \
  --deploy-config vllm_omni/deploy/gander.yaml --host 0.0.0.0 --port 8091
curl --fail http://127.0.0.1:8091/health
curl http://127.0.0.1:8091/v1/models
```

`--model` 使用 `/v1/models` 返回的模型 ID；`--ref-audio` 使用现有可用参考 WAV。不要仅根据服务启动日志判断 Brain 可用。

## 4. 启动桥接网页

在 CPU 桥接环境执行；以下参数中工作目录是 Codex 真正执行工具的目录。

```bash
python examples/online_serving/gander_brain/server.py \
  --backend ws://127.0.0.1:8091 \
  --model /path/to/composed/gander-model \
  --ref-audio /path/to/composed/gander-model/assets/ref_audio.wav \
  --workspace /absolute/path/to/your/project \
  --host 0.0.0.0 --port 8084
```

同一命令加 `--check-config` 可检查路径、Runtime 导入和 Codex transport；它不验证模型登录、GPU 推理或真实任务。

本机打开 `http://127.0.0.1:8084`；远程使用服务器 IP。`0.0.0.0` 是监听地址，不能作为目标浏览器地址。远程麦克风需要 HTTPS 安全上下文（本机 localhost 是例外），使用已有 HTTPS 反向代理且支持 WebSocket。网页无需访问令牌，打开后即可测试。

Windows PowerShell（从仓库根目录，替换模型和音频路径）：

```powershell
python examples/online_serving/gander_brain/server.py --backend ws://127.0.0.1:8091 --model "实际模型ID" --ref-audio "D:\models\ref_audio.wav" --workspace "D:\your\project" --codex-bin "C:\nvm4w\nodejs\codex.cmd" --host 0.0.0.0 --port 8084
```

## 5. 网页端到端验收

1. 开场任务填写“请调用真实文件系统工具，列出当前工作目录的一层文件与目录，标注类型。只读，不修改文件。”点击页面连接按钮。
2. 观察 `brain.bound`：完整任务文字正确；`brain.ready`：工作目录正确。
3. 必须看到模型实际 `task_start` 的 `brain.model_call`，再看到 `brain.accepted` 和真实 `task_id`。如果没有模型调用，属于 Gander 工具委派未通过，不应点击假执行按钮代替。
4. 等 `brain.task_snapshot` 的 `status=completed`，检查真实目录名，包括新创建的唯一标记文件。用终端 `ls -la` / `Get-ChildItem` 比对。
5. 必须看到 `brain.delivery` 后面的 `brain.applied`，再检查 Gander 语音是否正确汇报。账本完成但没有 applied，说明结果回注未通过；applied 但没有正确语音，说明语音汇报未通过。
6. 点击导出事件保存 JSON，并保留服务打印的会话证据目录。该目录中的 `bridge.jsonl` 记录上下文 event_id、call_id、epoch，`ledger.sqlite` 保存完整任务和结果。

可以边运行边问“后台现在做到了哪一步”，模型不应重复启动任务。另开新会话测试较长只读任务：“递归统计项目中各类源码文件数，跳过 .git 和依赖目录”；任务运行时点击取消，验证取消回执与 ledger 最终状态，不把已完成任务的取消当作取消成功。main 控件追加“结果请按文件类型汇总”；fork 控件测试新 lane；需要授权时页面显示 worker_delivery 的问题，再 allow_once/deny。是否触发权限问询取决于任务与原生 provider 策略，允许按钮不是完成证明。

若要执行写任务，显式启动 `--sandbox workspace-write`，仅在专门测试目录验证，例如“创建 brain-test.txt，写入 hello，读取核对”。MVP 默认读目录验证无需开启写权限。

## 6. 自动化验证与实测记录

### 服务端终端日志

server.py 默认 `--log-level info`，终端输出带 `[brain]` 标记的 JSON 日志。保持 `--brain-output-mode prompt` 等现有参数即可，不需要新增启动参数。可用 shell 的 `2>&1 | tee brain-server.log` 保存 Uvicorn stderr 与 stdout；日志不记录音频数据，但包含任务文字和截断的结果预览。

观察阶段：`ready`（后端连接与证据路径）、`bound`（完整任务）、`session.update_sent` / `session.created` / `session.updated`、`audio.input_started`、`model_call`、`accepted`、`task_snapshot`、`delivery`、`context.sent` / `context.confirmed`、`applied`、`audio.output_started`。日志带 owner、model_session、call_id、task_ids、epoch，回注日志带 event_id，送达日志带 delivery_id。长字段截断到约 1200 字符，完整结果在 bridge.jsonl/ledger.sqlite。

每 15 秒有 `status` 日志，包含音频包累计数、实际 ledger 任务状态与待确认 event_id。`waiting=gander_task_start` 表示还没有 Gander 工具调用；音频包为 0 时先检查麦克风/网页连接。`waiting=context_confirmation` 表示正在等待模型确认上下文，超时输出 `context.failed`，不能当作送达成功。

验收依据：同一任务的 `task_snapshot.status=completed` 且结果正确，以及最终 delivery_id 的 `applied`。`audio.output_started` 只证明后端开始发出音频，不证明浏览器播放或语音内容正确，仍需实际听取。普通进度消息的 applied 也不能代表最终完成。正常网页断开记录 browser.disconnected/session.closed，不打印失败堆栈。

如果会话 ready/updated、音频包持续增长，但一直 waiting=gander_task_start：先确认 session.update_sent 日志含 `prompt=native_gander_tool_prompt_plus_delegation`。桥接现在从当前 checkout 的 gander_tools.py 读取 GANDER_TOOL_SYSTEM_PROMPT（只做 AST 字面量读取，不导入 GPU 栈），保留原生 listen/speak/interrupt/tool_call 和 schema 占位符后追加应用约定。此前短自定义 instructions 会替换原生工具提示词，这是一处已修正的配置缺陷；真实 GPU 委派仍需验证。

若 Brain 已 completed，但在 context.sent(kind=task_slate) 后出现 `native_duplex_input_history_unavailable: missing prefix or overlapping unit`，失败在 Stage-0 上下文重建，尚未发送最终 runtime_event。针对最小 MVP 同步最新 bridge.py/server.py，并用 `--task-slate-mode off` 新开会话：日志应出现 slate.skipped → context.sent(kind=runtime_event) → context.confirmed → applied。任务状态从回执和 worker_delivery 获取，不保留“当前没有后台任务”的过期初始 slate。这是避开非必要重建的 MVP 路径，并未修复或验证引擎的历史重建/自动 rollover 能力；长会话仍需单独验收。

status 的 backend_events 记录收到的后端事件计数；model.event_first 记录首次 listen/speak/function-call 事件；model.response_done 记录响应终态与输出类型。如果除了 session 事件没有模型输出，结合 8091 服务日志检查推理链路；若持续 listen 而无工具调用，检查模型决策及初始 TEXT 输入。追加/取消按钮仅用于已有任务，任务尚未创建时出现 No Brain task exists yet 是结果，不是启动失败的原因。

```bash
python -m unittest discover -s examples/online_serving/gander_brain -p 'test_*.py' -v
node --check examples/online_serving/gander_brain/brain.js
```

测试使用**真实原生 Gateway / provider / SQLite**，但 Codex App Server 与 Gander WebSocket 采用明确的模拟响应，不访问账户凭据、不加载模型。覆盖绑定不可变、模型调用去重、完整任务持久化、结果 call_id 关联、epoch 重建、applied 确认与超时、音频转发、无令牌直接访问，以及 HTTP 页面/JS 和 WebSocket 完整联调。

2026-10-09 当前机器记录：上述 8 项 Python 测试通过，Python 编译与 JavaScript 语法检查通过。真实 Codex smoke 已启动 app-server 并进入模型请求，但在 45 秒内超时；stderr 记录 `stream disconnected ... sampling_error: request timed out`。因此**真实 Brain 执行未验证通过**，需要在目标部署机器完成第 2 节。当前机器没有对目标 GPU 的 Gander 服务做真实端到端验证；第 5 节是必须执行的验收步骤。此 MVP 不宣称覆盖原生 Gander 所有能力。

## 代码定位

`runtime.py` 加载原生 lean Runtime 和 Codex transport；`bridge.py` 管理不可变任务绑定、模型回执和后台消息；`server.py` 提供实时代理与共享网页；`chat.js` / `brain.js` / `panel.html` 提供完整对话、任务即时状态、控制和证据显示；`verify_brain.py` 是真实 Brain 独立验证入口。持续聊天后补报功能包含 gander_tools.py 的历史已受理任务事件校验改动，部署时需同步该文件并重启模型后端；不改动模型权重。
