# Gander Coordinator 模式（Ascend NPU）

## 架构与边界

复用 `Omni-Interaction-Agent` 原生 `CodexCoordinator`、`GanderGateway`、`TaskToolHandler` 和 Codex Worker，Gander 仍负责实时语音、语义判断与原生任务调用。Coordinator 负责把完整语音指令转成一个原生主任务契约，以及处理原生 Worker 交互监督。Worker 执行实际操作，Coordinator 不接收工作区写入工具；原生只读规划权限与 Worker 审批机制保持独立。

实时语音发起任务时，网关先提交一次 `pending` 工具回执，说明正在规划而非已开始执行。原生规划在独立异步锁中等待，不占用实时对话或已有 Worker 结果投递锁。规划结果经原生 Runtime 校验后才进入任务执行状态。规划失败不会伪造任务或重复提交工具回执。任务列表展示规划阶段、Worker 状态和实际执行耗时，完整规划在账本与日志保留；普通对话不显示长规划正文。

原生 `task_start` 只接受一个主任务创建动作，并非任意 DAG 或无限并行子任务。`task_send`（追加/侧问）和 `task_resolve`（取消/权限）继续走原生接口。两种模式共用 ASR、实时语音、播放 ACK、插话恢复、文件工具、口语化结果和前端。模型服务和 ASR 服务不需要分别为 Coordinator 启动一份。

## 字幕准确性与任务绑定

默认关闭工作区文件名词汇注入；Qwen ASR 服务也默认忽略旧客户端传入的参考词汇。只有显式开启网关 `--asr-workspace-context` 和 ASR `--enable-context` 才启用实验性词汇提示。命中提示词回显时使用同一段 PCM 无提示重试，仍不可信则丢弃，不展示假字幕、不触发任务或语音重放。不完整的任务追加指令（如“建设方案的”）应先澄清，正在等待用户回答的任务仍走原生交互。

Gander 普通对话直接理解原始语音，Qwen ASR 提供字幕及 Agent 指令绑定；两者识别结果可能不同。保留原生插话决策与播放 ACK，不以字幕替换实时音频。中文回复字幕跨生成单元保留未完成的 UTF-8 字符，切换会话、取消或新回复时清空解码状态。

常规流式 VAD 无分段而模型实际开始新语音回复时，网关可从最近 20 秒的内存 PCM 中筛选有声片段，最长 12 秒补写一次字幕。ASR 服务的恢复模式采用有界增益与独立 VAD，不启用词汇提示；无可靠结果时显示未识别提示，不编造字幕。补写字幕按原始语音时间展示，不进入任务绑定、澄清或语音重放。正常 ASR 分段、任务回注和旧音频不应触发重复补写。任务卡片按创建时间倒序，旧任务进度更新不改变顺序。

权限确认以原生 ledger 中当前待处理的 user interaction 为准，不等待语音播报。页面允许一次/拒绝携带任务及 interaction ID，提交时禁用重复点击，收到回执立即同步实际状态。已处理、过期或被取消的请求不能通过旧按钮影响后续审批；审批同时取消的语音投递不应阻断最终任务结果。此实现需要当前 `Omni-Interaction-Agent/gander_runtime/gander_runtime/gateway.py` 的精确 interaction 绑定接口。

Worker 询问术语、名称或范围时，原任务卡片显示可编辑的补充框。唯一待确认任务中的相关语音可作为候选，中文模式下的短专业术语候选可以异步进行一次无词汇提示的自动语言复识别，备选不会自动覆盖手动输入。用户可输入准确文字并点击“确认并继续”，或者明确说“任务确认：Java 开发技术”。普通会话、问题、背景人声及泛化续写命令不能自动提交候选；语音回复和页面回答绑定原 task/interaction ID，不新建任务。对调研主题的 ASR/模型标签冲突使用中性待确认标签，由 Worker 先询问准确名称，不采信未经确认的推测。ASR 备选仅供选择，不代表准确率或置信度评分。

## 启动（当前环境）

```bash
export PATH=/usr/local/python3.12.13/bin:$PATH
export NO_PROXY=127.0.0.1,localhost
export no_proxy=127.0.0.1,localhost
cd /workspace/work/gander/code/vllm-omni-pr7346
```

若模型/ASR 尚未运行，分别在独立终端启动：

```bash
./serve-gander-npu.sh
```

```bash
GANDER_QWEN_ASR_MODEL=/workspace/models/Qwen3-ASR-1.7B ./serve-gander-qwen-asr-npu.sh
```

```bash
codex login status
GANDER_ENABLE_BRAIN=1 GANDER_BRAIN_MODE=coordinator ./serve-gander-web.sh --asr-url http://127.0.0.1:8995
```

浏览器打开 `http://127.0.0.1:7862/`，标题应显示 Coordinator；`/brain/config` 中 `brain_mode=coordinator`。默认 Coordinator 使用原生 schema，Worker 使用 prompt 输出契约；可选 `--coordinator-model`、`--coordinator-timeout 60`、`--coordinator-max-turns 8`。如果模型不兼容 Coordinator schema，可用 `--coordinator-output-mode prompt`，但仍必须通过原生计划校验。规划语音默认关闭，避免打断聊天。

切回 Lean：先正常结束当前会话及 Web 网关，再用 `GANDER_ENABLE_BRAIN=1 GANDER_BRAIN_MODE=lean ./serve-gander-web.sh --asr-url http://127.0.0.1:8995`。模型和 ASR 不重启。两个网关可用于短期隔离测试，但实际并发容量仍由同一个 vLLM-Omni 实例决定，不能把各网关的会话上限简单相加。

## 验收

1. 普通聊天、连续问答和插话；不应创建后台任务。
2. 语音要求读取工作区文件，观察规划中、执行中、完成；规划时继续提问，确认普通对话仍有回复。
3. 创建 Markdown 和 Python 文件，核对实际产物与语法检查；随后追加指令或取消实际任务。
4. 核对 ASR、任务时长、短暂完成提示、权限说明与简短结果播报；练习批准/拒绝仅针对实际等待权限的任务。
5. 用两个会话分别测试，核对任务 owner 与结果不串联。

独立真实 Coordinator/Worker 验证工具：`examples/online_serving/gander_brain/verify_brain.py --brain-mode coordinator --coordinator-output-mode schema --brain-output-mode prompt --sandbox workspace-write --workspace /path/to/test-workspace --task '...' --trace-codex`。当前容器的 Shell 沙箱仍有限制，普通文档/代码使用限定工作区文件工具验证。任务生成的完整计划、实际 Worker 事件和结果在 `var/gander-brain/<session>/` 的 `ledger.sqlite`、`coordinator-plans.jsonl`、`coordinator-metrics.jsonl`、`bridge.jsonl` 中；不要公开其中的用户内容。服务端日志记录规划、受理、Worker 时长与模型回注状态。
