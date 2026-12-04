# 语音发起 Brain 任务和反馈：部署与验证

ASR 低延迟启动参数和同音频性能对照见 [ASR_LATENCY.md](ASR_LATENCY.md)。

当前默认是 Start session 内持续语音交互：浏览器现有麦克风 PCM 直接发送给 Gander，同时服务器按声音能量和停顿自动划分用户轮次，调用原生 ASR，并将完整转写绑定为 `TurnEnvelope.final_asr`。是否创建后台任务由 Gander 的工具调用决定；ASR 不以关键词自行创建任务。原生 lean Runtime/Codex 执行后，结果进入网页面板并回注给 Gander 语音播报。

同一会话支持多个语音任务，以及原生 `task_start`、`task_send(main/fork)`、`task_resolve`。每段语音最多 60 秒，默认停顿 600 ms 结束转写；工具调用先到时会等待该段 ASR 完成，最多等待 ASR 超时加 65 秒。一次用户轮次只允许一次任务动作，重复调用去重，ASR 失败返回工具错误，不用任务名称猜测执行指令。执行期间保持会话打开。

兼容模式仍保留：取消“实时对话任务模式”可使用下方文字任务；独立录音按钮收在“兼容模式”内。默认实时模式不使用下方预填的开场任务，因此点击 Start session 不会自动执行旧的文件列表要求。

## 1. 保持 vLLM-Omni 后端运行

继续使用现有 `ws://127.0.0.1:8091` 和 `gander` 模型。先前通过的独立 Brain 验证仍适用，不需要重新部署 GPU 模型。

## 2. 启动原生 ASR（单独终端）

在用于 ASR 的 Python 环境安装依赖；可与桥接共用环境。

```bash
pip install -r /nas/disk2/80234707/work/vLLM-Omni-S2S/code/vllm-omni-pr-7346-gander/examples/online_serving/gander_brain/requirements-asr.txt
export PYTHONPATH="/nas/disk2/80234707/work/Gander/code/Omni-Interaction-Agent/minicpm_ft${PYTHONPATH:+:$PYTHONPATH}"
python -m mcpmft.infer.asr \
  --model /absolute/path/to/faster-whisper-small \
  --device cpu --compute-type int8 \
  --host 127.0.0.1 --port 8995
```

`--model` 必须换成实际存在的 faster-whisper/CTranslate2 模型目录（例如包含 `model.bin`、`config.json` 和 tokenizer 文件）。原生服务使用 `local_files_only=True`，此命令不会自动下载权重，Gander 权重目录不能代替 Whisper 权重目录。中文识别选择支持中文的多语言模型。CPU/int8 避免占用现有 Gander GPU；实际转写时延取决于 CPU 和 ASR 模型。

```bash
curl --fail http://127.0.0.1:8995/health
```

## 3. 启动新的桥接（另一终端）

同步本目录修改后的文件到 Linux 工程，重启旧 8084 服务。无需设置 GANDER_BRAIN_TOKEN，网页直接访问即可测试。

```bash
python /nas/disk2/80234707/work/vLLM-Omni-S2S/code/vllm-omni-pr-7346-gander/examples/online_serving/gander_brain/server.py \
  --backend ws://127.0.0.1:8091 \
  --model gander \
  --ref-audio /model/80234707/work/MiniCPM-O/ref_minicpm_signature.wav \
  --native-source /nas/disk2/80234707/work/Gander/code/Omni-Interaction-Agent \
  --workspace /nas/disk2/80234707/work/Gander/workspace/gander-vllm/gander-brain/fixture \
  --runtime-dir /nas/disk2/80234707/work/Gander/workspace/gander-vllm/gander-brain \
  --brain-output-mode prompt --task-slate-mode off \
  --asr-url http://127.0.0.1:8995 --asr-language zh --asr-timeout 120 \
  --sandbox read-only --host 0.0.0.0 --port 8084
```

参考音频路径按实际部署替换。`--asr-url` 是原生 ASR 的基础 URL，不包含 `/transcribe`；不配置时仍可使用文字任务，语音按钮提示配置缺失。`--asr-language` 默认自动检测，`zh` 为中文提示。`--asr-timeout` 为转写请求秒数。保留 `prompt` 以避免当前 Qwen 的结构化输出问题，保留 `off` 以避免 task-slate KV 重建问题。

浏览器需要 HTTPS 或 localhost 才能访问麦克风。远程可用支持 WebSocket 的 HTTPS 反向代理，或 SSH 转发 `ssh -N -L 8084:127.0.0.1:8084 user@server`，再在本机访问 `http://localhost:8084`。不要直接用远程 HTTP IP 地址测试麦克风。

## 4. 网页语音验收

1. 选择 Gander/minicpm-native 配置，保持“实时对话任务模式”勾选，无需访问令牌。
2. 点击 Start session，允许麦克风。先说“你好”，检查正常聊天，没有 Brain 任务创建。
3. 直接说：“请使用真实文件系统工具，只读列出当前工作目录第一层的文件和文件夹，告诉我实际路径、名称和数量，不要修改文件。”说完停顿约一秒，无需其他录音按钮。检查页面显示当前用户语音转写。
4. 保持会话打开。结果面板应出现实际路径和 `brain-proof.txt`。等待 Gander 语音汇报，确认内容与真实工具输出一致。
5. 保持同一会话，继续说“再用工具读取 brain-proof.txt，告诉我内容”，验证第二项任务有新的 turn_id/task_id，并返回真实内容。
6. 测试“把刚才任务结果按名称排序”“帮我问一下这个任务当前进度”“取消刚才那个任务”，检查模型分别选择 main/fork/resolve；这取决于 Gander 对任务意图和目标的识别，未出现工具调用时不能宣称已经执行。
7. 导出 Brain 事件，记录会话证据目录。完成任务并收到最终播报后再结束会话。

链路验收必须逐层检查：

| 阶段 | 成功证据 |
| --- | --- |
| 用户语音转写 | `brain.asr_started` 后出现 `brain.turn_final`，含 turn_id、实际文本、音频 SHA256、source=live_voice_asr |
| 可信任务绑定 | `brain.turn_waiting` 后的 `brain.accepted` 使用相同 turn_id，objective 与转写一致 |
| Gander 发起工具 | `brain.model_call`/`brain.accepted`，真实 `task_start` 和 task_id |
| Brain 真正完成 | `brain.task_snapshot` 为 completed，result 含真实名称；Codex 工具事件与 ledger 可核对 |
| 最终结果回注 | 最终完成 delivery 后出现同一 delivery_id 的 `brain.applied`；普通进度 applied 不算最终通过 |
| 实际语音反馈 | 收到音频和播放 ACK，并实际听到正确结果；仅 applied 或音频开始日志不能证明播报正确 |

完整结果在结果面板、`bridge.jsonl` 和 ledger；语音回注保持现有 700 字符上限，长结果可能只播报摘要。服务器不保存原始录音，日志保存任务/结果文本和音频摘要。静音不创建任务，空转写/ASR 故障明确失败。ASR 成功而未出现 accepted 时检查模型是否输出工具调用；任务完成但无 applied 时检查后端上下文确认。

新增调参：`--asr-vad-threshold 0.012` 为归一化 PCM RMS 门限，`--asr-silence-ms 600` 为结束轮次的静音时长。声音小漏识别可适度降低门限，背景噪音被识别可提高门限；长句停顿被截断可增加静音时长至 1200–1500 ms。这是可配置的能量分段，不是完整复刻原生客户端的 VAD/时间对齐。使用耳机和浏览器回声消除，避免扬声器回灌被当作用户语音。ASR 请求串行处理且队列有上限，CPU 太慢时会延迟工具受理；可使用较小的多语言 Whisper 模型。

多任务结果按 task_id 关联各自的启动 call_id，不会将任务 A 的完成结果注入任务 B 的工具调用。仍保留单活动浏览器、断连结束 Runtime、默认只读、无跨连接恢复等限制；实时模式中已受理任务的异步结果可在后续模型 epoch 继续回注。动态 task-slate 默认关闭，因此多任务指代仍需明确任务名称，不能宣称与原生 Gander 的所有交互能力完全一致。

## 5. 自动验证与实际限制

```bash
python -m unittest discover \
  -s examples/online_serving/gander_brain -p 'test_*.py' -v
node --check examples/online_serving/gander_brain/brain.js
node examples/online_serving/gander_brain/test_chat.cjs
```

本地 30 项测试通过，JS 语法和 Python 编译检查通过。新增测试覆盖持续 PCM 分段、静音、ASR 先后竞态、下一段语音不会替换已等待轮次、同会话多任务与各自结果回注、重复轮次拒绝和 ASR 故障不执行任务。测试的 ASR、Gander 模型和 Codex App Server 使用替身，Runtime/Gateway/ledger 使用真实原生实现；不代表真实 ASR 推理、麦克风采集、GPU 工具调用和语音播报已在 Linux 上通过。这些需按上述步骤验收。


## 对话展示和等待体验优化

参考原生前端的用户/Gander 分角色时间线，页面新增“实时对话”和“任务进度”双栏。用户发言先显示聆听/转写占位，再用实际 ASR 原文替换。Gander 音频字幕逐字更新，以最终字幕或完整消息补齐；文本和音频字幕不会重复显示同一回答。可导出完整对话 JSON。诊断事件默认折叠，避免每个事件都重绘整份日志。用户和模型文本均以 textContent 渲染。

模型输出完整工具调用后，页面立即显示“已收到：任务名称”，此时还未宣称工具已执行。之后依次显示等待完整语音、任务已提交、原生账本的排队/执行/完成状态与完整结果，每张卡片显示等待秒数。系统状态卡片与模型对话分开；提示词要求 Gander 收到工具受理回执后先简短语音确认任务，再报告实际最终结果。页面确认是确定性反馈，语音确认仍由模型生成，不能保证每次措辞完全相同。

实际延迟优化：会话建立后后台调用原生 provider.warmup，预启动 Codex App Server；等待 ASR 时不再持有控制锁，避免拖住先前任务的结果回注；结束轮次默认等待从 800 ms 降到 600 ms，送入 ASR 前保留 100 ms 尾部静音，减少无用音频。任务状态变化每秒推送，音频转发不等待 ASR 推理。

同步 chat.js、brain.js、panel.html、server.py、bridge.py、live_voice.py、runtime.py 和文档等本目录文件，重启 8084 桥接并强制刷新网页。ASR 服务与 vLLM 服务继续使用现有启动方式。如果旧命令显式指定 --asr-silence-ms 800，改为 600 才会使用较短的停顿；语句被切断时可调回 800 或更高。

验收：点击 Start session，看到 Brain 预热后变为“已就绪”；说一句话后用户栏出现真实转写，模型栏完整显示实际回答；提出文件查询后，任务卡应先显示“已收到”，再显示执行和实际结果。输入下一项语音要求时，上一项已完成结果仍应及时返回。检查下列耗时定位瓶颈：

- brain.asr_started.queue_ms：语音片段在 ASR 队列中的等待时间。
- brain.turn_final.asr_ms：该片段的转写请求耗时。
- brain.accepted.detection_to_accept_ms：模型已输出任务调用后，到原生 Runtime 受理的耗时。
- 任务卡计时：从模型识别任务到完成的总等待时间。

这些优化不改变 GPU 推理速度，也不能消除 Codex 模型生成、工具执行或 CPU ASR 本身的耗时。当前无实际 Linux 延迟基准，不承诺具体加速倍率。30 项 Python 回归和 Node 对话事件流测试通过，覆盖任务提示先于 ASR 完成、待转写不阻塞其他任务送达、字幕拼接/最终补齐/去重、ASR 占位替换、状态不回退和对话导出。真实麦克风、界面布局及最终语音仍需部署后验收。


## 任务执行期间切换聊天主题，完成后主动补报

本次参考原生 `task_tools_online.py` 的 pending delivery / safe_pause 投递方式：普通聊天不会取消后台任务。若查询目录任务完成时 Gander 正在讲故事，页面先保留实际结果并显示等待补报；等模型回答结束、浏览器的 playback.ack 确认音频已播放完毕，且用户当前没有继续说话，再将完成事件投递给 Gander。通知仍关联查询目录任务的 task_id/call_id，不会绑定到故事或后续任务。回注包含原始任务和实际结果，提示 Gander 明确说“刚才查询工作目录的任务已完成”，然后汇报实际路径。

完成通知投递成功后，对话面板增加独立的“后台任务结果”系统记录；这不是伪造的模型语音，Gander 实际回复仍单独显示。该记录使用 delivery_id 去重。input.context.applied 仅代表后端已消费结果，不能单独证明用户听到了语音，仍需实际听取补报内容。用户不断讲话或模型不断输出时，普通通知会继续等待安全暂停；原生高风险 interrupt 消息维持优先投递。会话断连后的恢复仍不在本 MVP 范围内。

同步与重启（本次必须重启两个服务）：

1. 同步整个 examples/online_serving/gander_brain 目录。
2. 同步 vllm_omni/model_executor/models/minicpmo_4_5/gander_tools.py。
3. 重启 vLLM-Omni 8091 模型后端，重新加载协议校验改动；重启 8084 桥接并强制刷新网页。ASR 服务无需因本次改动重启。

后端协议改动仅允许已收到同步受理回执的历史 task_start/task_send/task_resolve 调用接收新 epoch 的 worker_delivery。未知调用、未受理调用、未来 epoch 调用、任意非任务事件及旧 epoch 的同步 tool_result 仍拒绝。消息本身必须声明当前 epoch。同一 epoch 的投递重试沿用固定 event_id 和相同 payload，利用已有上下文回执去重，避免确认超时后盲目重复追加；失败保留原生 pending delivery 并退避重试，而不是结束投递循环。

验收复现：先问“用真实工具查询当前工作目录路径”，看到任务已提交后马上说“给我讲龟兔赛跑的故事”。观察 task_snapshot 的实际结果，以及 delivery_deferred；故事播放完毕后应出现原任务 delivery_id 的 applied 和 task_notification，随后听取 Gander 对目录路径的补充汇报。短任务可能先于故事启动完成，需要选择实际耗时稍长的只读任务才能覆盖“故事中完成”的场景。过程中若发生对话 epoch 变化，应出现 conversation_advanced，不应将已受理后台任务直接废弃。投递临时失败可看到 delivery_retry，消息仍保留在账本。

本次 35 项 Python 测试与 Node 对话事件流测试通过。新增真实原生 Runtime 回归覆盖“任务期间讲故事、模型回答结束但音频尚未播完、播放 ACK 后补报、跨 epoch 继续关联原任务、瞬时回注失败退避重试”；直接执行后端实际校验函数的 CPU 测试覆盖历史已受理任务事件、未知/未受理/未来调用拒绝、同步结果仍严格隔离及重试去重。仓库 GPU 依赖的完整后端测试未在本机运行；ASR、Gander/Codex 模型和浏览器音频仍由测试替身模拟，因此最终 Linux 语音补报需按上述场景验收。


## 2026-10-12 日志复查：补报已投递，后端旧轮次追加导致断连

该次日志出现 delivery_deferred → 故事 response.done → context.confirmed → applied → task_notification，之后有新 audio.output_started。因此结果保留和安全暂停后的回注已发生，但音频内容是否为实际路径需核对字幕或听取。真正的断连报错为 accepted fence turn_id=7，却追加 turn_id=5，发生在模型后端 model_channel.append_runtime_input，不是 Brain 任务执行报错。

修复文件需额外同步并重启 8091 后端：

- vllm_omni/engine/duplex/session/helpers.py：未指定轮次的实时输入使用当前 accepted fence，不落到仍在播放的旧回答轮次。
- vllm_omni/engine/duplex/session/model_channel.py：同一会话、同一 epoch 下已被新轮次取代的旧追加属于过期工作，记录 Discarding superseded duplex append 并返回未提交，不再当作 fatal runtime_append_failed 关闭会话。不同会话等其他错误仍走原来的异常处理；明确指定旧轮次的请求不会被重标成新请求。

现有桥接/ASR 启动参数不需要改变。37 项本地回归通过，包括直接执行实际后端 helper 和追加异常处理函数的 CPU 测试；尚需真实 GPU 复测连续任务、讲故事、补报和第二项任务启动时是否保持会话。未承诺该保护解决所有引擎并发问题。

日志还显示 ASR 请求 9216 ms / 15310 ms，第二段音频仅 2260 ms 且 queue_ms=7，主要耗时在转写请求而非队列。原文“龟兔赛跑”被转写为“歸途賽法”，也提示识别质量需单独优化。Codex 返回了工作目录文本，但没有最终 JSON/full_result 结构，被原生 provider 标为 partial；当前保留原始结果和 partial，不伪造 completed。日志中未包含真实命令事件，因此不能仅凭路径文本验证工具执行成功。


## 后续日志：短噪声误绑定修复

新日志中，完整指令 db3c... 的 ASR 正在推理，后续 fe07... 的短声音被丢弃，却覆盖了工具绑定轮次。模型输出文件查询 task_start 时绑定 fe07...，因此立即拒绝；稍后 db3c... 正确转写出来也没有对应的待处理工具调用。

已分离 observed（所有声音片段，供 UI 显示）与 binding_latest（至少 240 ms 的有效声音片段，供工具绑定）。短噪声不再覆盖上一条正在 ASR 的有效片段；新的有效片段仍会替换旧绑定，且新有效片段的 ASR 失败不会回退执行旧指令。同步 live_voice.py、server.py、voice.py 后重启 8084；本修复无需重启 8091。45 项本地回归通过，包括该先后顺序的复现。

空转写错误现在保留 discarded_reason、audio 的 rms/peak/active_speech_ms、discarded_segments 和 timing，供区分声音过低、静音过滤或解码无结果；不能仅凭空转写就断定是背景噪声。

日志另显示 1.92 秒音频 inference_ms=11616.9 / rtf=6.05；3.36 秒音频 inference_ms=7410 / rtf=2.205；服务 queue_ms=0。这证明瓶颈仍在 ASR 推理，不在桥接排队。不同语音样本不能用于计算前后精确提速。后续请核对 curl http://127.0.0.1:8995/health 与实际 ASR 启动命令中的模型、设备、计算类型、beam_size 和线程配置，再做同音频对照；当前日志没有这些配置，不能断言某项低延迟参数已生效。
