# Gander Lean Agent（Ascend NPU）

## 架构

交付前端仅发送实时音频。CPU 网关将原始音频发送给 vLLM-Omni Gander，同时通过 Qwen NPU ASR 获取文字，由 Gander 原生 `task_start`、`task_send`、`task_resolve` 决定何时操作后台任务。任务绑定完整 ASR 而不是模型生成的短任务名。原生 Lean Gateway 和 Codex app-server 执行任务，SQLite ledger 记录状态。后台任务独立于对话输出，任务状态优先展示在 UI，完整结果保存在账本，只有用户安静、当前回复及实际播放结束才进行模型结果回注。工具回执和 worker_delivery 使用原生 `<tool_response>` 内容及媒体 unit；回注必须收到模型确认。打断当前语音不等于取消任务。

## 当前环境与启动

从 `/workspace/work/gander/code/vllm-omni-pr7346` 执行。Gander、Qwen ASR、Web 分别监听 8091、8995、7862；每项在独立终端运行，已运行的服务无需重复启动。

```bash
export PATH=/usr/local/python3.12.13/bin:$PATH
./serve-gander-npu.sh 2>&1 | tee /tmp/gander-model.log
```

```bash
export PATH=/usr/local/python3.12.13/bin:$PATH
GANDER_QWEN_ASR_MODEL=/workspace/models/Qwen3-ASR-1.7B ./serve-gander-qwen-asr-npu.sh 2>&1 | tee /tmp/gander-asr.log
```

```bash
export PATH=/usr/local/python3.12.13/bin:$PATH
codex login status
GANDER_ENABLE_BRAIN=1 ./serve-gander-web.sh --check-config
GANDER_ENABLE_BRAIN=1 ./serve-gander-web.sh --asr-url http://127.0.0.1:8995 2>&1 | tee /tmp/gander-lean-web.log
```

若登录不可用，在服务器上执行 `codex login`。ASR 0.6B 可不设置 `GANDER_QWEN_ASR_MODEL` 启动。浏览器打开 `http://127.0.0.1:7862/`；远程可通过 SSH 端口转发。启动后检查：

```bash
curl -fsS http://127.0.0.1:8091/health
curl -fsS http://127.0.0.1:8995/health
curl -fsS http://127.0.0.1:7862/brain/config
```

第三项应有 `conversation_only: false` 和 `voice_enabled: true`。最多两个并发实时会话，每会话有独立任务 ledger。启动前可设置 `GANDER_TASK_WORKSPACE=/path/to/dedicated/workspace` 和 `GANDER_NATIVE_SOURCE=/path/to/Omni-Interaction-Agent`。

## ASR 与自然对话

Lean 网关自动以当前工作区根目录文件名（最多八个、240 字符）作为 Qwen ASR 的可选词汇提示，仅使用文件名，不读取文件内容或沿用模型回复。保留更充分的语音首尾缓冲，不延长断句静音阈值。ASR 与 Gander 原始音频推理相互独立。原生 task_start 与明显普通聊天或无对应工作区操作证据的转写冲突时，不派发任务，由模型回答或澄清；工具调用关联发起响应时的语音轮次。明确请求无新回复时允许一次原始语音重投，旧回复输出不能误记作新问题回复。现场旁人或重叠人声仍可能进入字幕，单麦克风不具备说话人分离保证。

## 前端时序与任务语音

任务卡片耗时以当前 generation 的原生 Worker run 开始/结束时间为准，包含等待权限确认的时间，不包含 ASR、浏览器时钟差异或完成后等待播报时间。运行中用浏览器单调时钟更新显示，已完成后固定实际耗时。任务完成提示仅短暂浮现，不进入对话历史；最终任务状态保留在任务侧栏。

权限确认仅将操作类型、用途及确认问题送入模型，完整权限说明与命令保留在会话区域的可展开详情中，审批机制保持不变。后台结果回注前将 Markdown 表格、链接、代码块及格式标记转换为简短口语文本，完整原始结果和产物仍保留在任务账本与工作区。

## 文件能力及权限

前端 Workspace files 点击 Upload 后打开附件弹窗，不占用主页面空间；可在会话开始前或运行中上传附件，支持批量选择和拖放，单个文件最大 20 MiB，不覆盖已有同名文件；上传成功后在当前目录自动刷新。二进制附件可以保存和下载，但当前 Worker 的文件工具仅支持 UTF-8 文本读取和编辑，不代表可以解析所有 PDF/Office 格式。

当前容器中 Codex 的命令执行沙箱不能创建 bubblewrap 用户命名空间。保持原生 `workspace-write` 和审批机制，不切换为无沙箱。网关提供专用工作区 MCP：列目录、读 UTF-8 文件、创建目录、创建/更新文本和源代码、检查 Python 语法。文件更新要求读取原版本并提供 SHA-256；拒绝路径越界和符号链接，单文件最大 256 KiB。不提供任意 Shell 执行或二进制 Office 文件生成。在支持原生沙箱的环境中，Codex 可按原生权限使用常规工具。请使用专用工作区，避免将账号凭据和私有目录作为任务工作区。

## 验收与限制

已验证真实 Codex Worker 读取文件、创建 Markdown/Python 文件与语法检查；通过真实浏览器麦克风录音测试验证 Gander 原生任务调用、任务运行中回答普通问题、完成状态展示及 Gander 播报实际文件结果。在一次读文件实测中，任务在运行约 19 秒后完成；期间 Gander 回答“一加一等于几”，随后主动播报文件中实际暗号。编码录音测试生成了 `lean-validation/form_validator_optimized.py`，语法检查及独立四组确定性行为对比通过；Worker 因原文件未替换、尚未进行实际性能压测而报告非完成状态，不能视作完整性能优化验收。语音模型和 ASR 输出存在随机性，极短间隔语音仍可能需要单次重投或用户重说。关闭会话时 Runtime 随之关闭，任务不能跨连接继续恢复；产物和 ledger 保留。语音插话不影响正在运行的任务。

日志：启动命令中的三个日志文件；任务细节在 `var/gander-brain/<session>/`（`bridge.jsonl` 与 ledger，包含任务内容，不应公开或提交）。建议核对 `brain.accepted`、`brain.task_state`、`brain.task_result`、`brain.applied` 及实际语音回复。详细 UI 操作见 [ASCEND_CONSOLE.md](ASCEND_CONSOLE.md)。
