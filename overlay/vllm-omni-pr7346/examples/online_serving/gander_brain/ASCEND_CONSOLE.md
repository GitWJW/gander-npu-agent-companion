# Gander Ascend 前端验收

从 `/workspace/work/gander/code/vllm-omni-pr7346` 启动三个终端。已经运行的服务可以跳过对应启动命令。

```bash
./serve-gander-npu.sh 2>&1 | tee /tmp/gander-model.log
```

模型就绪后，`curl -fsS http://127.0.0.1:8091/health` 返回 HTTP 200。要显示用户语音字幕，可启动 CPU ASR。

```bash
./serve-gander-asr.sh 2>&1 | tee /tmp/gander-asr.log
curl -fsS http://127.0.0.1:8995/health
```

```bash
./serve-gander-web.sh --asr-url http://127.0.0.1:8995 2>&1 | tee /tmp/gander-console.log
```

无需用户语音字幕时，直接运行 `./serve-gander-web.sh`。默认工作区为 `/workspace/work/gander/gander-workspace`，可通过 `GANDER_TASK_WORKSPACE` 指定专用目录。启动脚本默认启用工作区附件上传（点击 Upload 打开附件弹窗，支持多文件、拖放，单个文件 ≤ 20 MiB，同名文件不覆盖）。控制台默认绑定本机回环地址。

ASR 默认使用中文，普通断句静音 1200 ms，短语句 1500 ms。优先准确率时可使用 Qwen3-ASR-1.7B NPU sidecar；0.6B 仍可通过原命令启动。快捷对话模式为每个会话维护独立 Silero VAD 状态。多语言测试可在 **ASR language** 选择 **Auto**。现场语音字幕按说话时间原位回填，可能包含旁人或重叠人声。

远程浏览器可通过 `ssh -N -L 7862:127.0.0.1:7862 用户@服务器` 转发。浏览器打开 `http://127.0.0.1:7862/`。

1. 点击 **Start session** 并允许麦克风。检查波形、输入电平和 **Settings → Events** 中的会话 ID。
2. 请 Gander 讲一段较长的故事。等回复开始播放后，说“停一下，告诉我一加一等于几”。在 **Settings → Events** 中查看旧回复的停止记录，听取新回复。建议戴耳机，降低回声被当成插话的概率。
3. **Interrupt** 可主动停止当前回复。麦克风仍保持打开，可以继续提问。自然插话由 Gander 模型决定何时打断，新回复开始时浏览器也会丢弃未播完的旧音频。
4. 打开第二个标签页以验证独立会话。对比 **Settings → Events** 中的会话 ID，再点击 **End session** 释放名额。
5. **Clear** 会归档并清空当前时间线，保留连接和模型上下文。**History** 显示浏览器内保存的对话。

## ASR 准确率调优

优先中文转写准确率时，在第二张逻辑 NPU 上启动 1.7B：

```bash
GANDER_QWEN_ASR_MODEL=/workspace/models/Qwen3-ASR-1.7B ./serve-gander-qwen-asr-npu.sh
```

交付前端不再展示 ASR 参考词汇输入及视频模块，保留中文 ASR 与实时语音。ASR 保留更充分的首尾音频，并提供音量、噪声底、实际模型输入与裁剪时长日志，以便排查弱音或音频质量问题。原 0.6B 通过不设置 `GANDER_QWEN_ASR_MODEL` 的启动命令恢复。

## 噪声与多人交互

- 浏览器请求回声消除、降噪及自动增益。可选 Noise gate 默认关闭，启用后保留 500 ms 开门时间，减少弱音节被剪切。
- Silero 普通人声检测只驱动现场字幕。连续 192 ms 高置信人声且高于自适应背景音量门槛时，允许浏览器快速暂停当前正在播放的回复 420 ms。暂停不消耗 PCM、不发送取消命令，同一回复的候选暂停间隔至少 2500 ms。
- 如果模型确认插话（取消事件或新的回复 ID），立即清空旧音频并确认实际已播放时长；否则自动恢复同一回复。普通 listen 状态、附和及旁人说话不直接清空播放队列。对与旧回复重叠、转写确认为明确指令或新提问的语音，如果原生仍未取消或生成新回复，网关定向取消旧回复，并将原始用户音频仅重投递一次。该后备路径可能触发底层 Gander 上下文 epoch 重置；普通原生交互保留原上下文。
- 现场语音字幕记录麦克风拾音，目前没有说话人身份识别或音源分离。多人重叠时字幕可能混入旁人内容，Gander 原生模型独立根据连续音频判断是否回应。
- 验证时分别测试持续噪声、短附和、旁人交谈、真实插话和重叠说话，比较 Events 中的候选暂停、恢复、模型取消及新回复，同时核对字幕和语义结果。

## Lean Agent 模式

Lean 复用开源 Gander 的 `GanderGateway`、`TaskToolHandler`、任务 ledger 和 Codex Worker，不额外加载 Coordinator 模型。任务语音转写由同一 Qwen NPU ASR 服务提供，实时 Gander 音频始终独立传输。

```bash
export PATH=/usr/local/python3.12.13/bin:$PATH
codex login status
GANDER_ENABLE_BRAIN=1 ./serve-gander-web.sh --check-config
GANDER_ENABLE_BRAIN=1 ./serve-gander-web.sh --asr-url http://127.0.0.1:8995
```

交付界面采用对话主区与任务/文件侧栏，底部集中展示麦克风、会话操作、ASR 与播放状态；降噪、语言、Signals 和 Events 收纳到 Settings 弹窗。默认仍保留纯对话模式；启用 Lean 后在 `http://127.0.0.1:7862/` 进入同一界面，任务列表仅展示任务名称、简短指令、状态、进度、耗时及取消按钮；完整结果仍由模型播报并保存在账本。工作区支持附件上传、读取、下载及运行后自动刷新。默认工作区为 `/workspace/work/gander/gander-workspace`，可通过 `GANDER_TASK_WORKSPACE` 覆盖。原生源码可用 `GANDER_NATIVE_SOURCE` 指定。

建议依次验收：

1. “请帮我查看工作区有哪些文件，找到 `lean-validation/pickup-code.txt` 后告诉我里面的暗号。”
2. 任务开始后继续聊天，例如问“一加一等于几？”；任务仍执行，旧语音可以打断，不应取消后台任务。
3. “请在工作区创建 `hello.md`，写一段 Gander 的功能介绍。”
4. “请新建一个 Python 文件，定义一个两数求和函数，检查语法后告诉我文件路径。”
5. 在任务列表核对状态与真实文件；关注任务完成后是否避开当前讲话和播放，主动补报。

详细启动、权限、日志、已验证结果与限制见 [LEAN_NPU.md](LEAN_NPU.md)。
