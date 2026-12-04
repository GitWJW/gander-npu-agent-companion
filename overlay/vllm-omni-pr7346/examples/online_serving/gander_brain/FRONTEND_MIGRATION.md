# 原生优化版前端迁移到 vLLM-Omni：实现与验收

界面参考并复用当前工作目录 `Omni-Interaction-Agent-前端优化版本/minicpm_ft/mcpmft/infer/static/index.html` 和 `app.css`，CSS 原样保留在 ui/app.css。新版为原来的暗色三栏布局：左侧麦克风和工作区文件，中间对话时间线，右侧任务和运行信号。

## 范围与协议适配

| 优化版交互 | vLLM-Omni 适配 |
| --- | --- |
| Start session / Stop | 调用原有 realtime_web 音频客户端的启动/停止控件；复用采集、PCM 重采样、播放 worklet 和真实 playback.ack |
| 波形/输入电平/会话计时 | 观察同一 WebSocket 发送的 16 kHz PCM，绘制波形及电平；不创建第二个麦克风采集器 |
| Noise gate | 可选噪声门，默认关闭，不额外修改原有 PCM；启用后用户调整门限才对低电平片段发送同长度静音 |
| ASR language | 默认沿用服务端 --asr-language；用户选择时通过 brain.asr_language 更新当前 live ASR 语言，不改模型指令 |
| 完整对话和实时字幕 | 使用现有 BrainChat 的 ASR、模型字幕拼接/最终补齐及后台结果通知，保持安全文本渲染 |
| History / Clear / Reset view | 当前浏览器最多 30 份本地历史。清空/Reset view 归档并清理对话显示，保留当前任务卡片，不发送模型 reset 或 task cancel |
| 任务和运行信号 | 使用当前 brain.* 状态事件；执行受理、结果、延期补报和重试均沿用现有链路。后端没有提供的模型延迟/KV 数量显示 Not provided |
| 工作区文件 | 新 UI API 限制在 --workspace 根目录内：目录导航、文本/图片预览和附件下载，不通过文件面板绕过 Brain 执行用户的 agent 指令 |
| 上传文件 | 默认关闭；--allow-workspace-upload 开启。单文件最多 20 MiB，禁止覆写已有文件，失败清理临时文件 |
| 追加要求/侧问/权限/取消 | 收在左侧 Brain controls 内，原有 brain.control 的 main/fork/cancel/allow_once/deny 保留 |

优化版原始 app.js 使用的是原生 ready/chunk/task_status 等协议，不能直接覆盖到 vLLM 页面。本次 ui/adapter.js 连接其界面控件与现有协议，保留共享 realtime_web 客户端在隔离的隐藏 DOM 中工作。HTML 和共享脚本的元素 ID 同步隔离，避免原生面板与旧客户端重名。CSS 显式隐藏禁用的控件；当前摄像头功能维持关闭，不将未支持的 Camera/Screen 展示为可用功能。

此次没有改动 bridge.py、runtime.py、live_voice.py、verify_brain.py 的任务执行逻辑，没有改动 ASR 推理参数、vLLM 模型代码或原生 Runtime/Codex provider。server.py 的改动仅为页面/资源适配、工作区 UI API、ASR 语言选择事件。已有短噪声绑定保护、安全暂停补报、投递重试与跨 epoch 任务回注保持原实现。

Reset view 刻意标明“view”，其行为不同于原生前端的模型上下文 Reset：模型重置会改变正在执行任务的对话关联，本次需求要求保持 Brain 行为，因此不伪装成完整模型 Reset。Stop 则仍按原有行为结束会话和 Runtime，不是仅关闭页面显示。

## 部署

1. 将整个 `examples/online_serving/gander_brain` 目录同步到 Linux 工程，包含新增 `ui` 目录、`workspace_ui.py` 和现有桥接文件。
2. 使用原有参数重启 8084 server.py，保持 --asr-url、--brain-output-mode prompt、--task-slate-mode off、--workspace、--runtime-dir 等配置。
3. 强制刷新网页。此轮前端迁移不要求重启 8091 模型服务或 8995 ASR，不需要把优化版原生工程部署到 Linux。
4. 如果需要网页上传，额外添加 --allow-workspace-upload。默认上传按钮不可用，查询/预览/下载可用。

没有增加 GANDER_BRAIN_TOKEN。文件 UI API 可访问 --workspace 以内文件，请继续将工作区配置为希望提供给该页面的任务目录。上传能力不会修改 Brain 的 --sandbox，默认 read-only Brain 仍以原只读配置运行。

## 已完成的本地验证

```bash
python -m unittest discover -s examples/online_serving/gander_brain -p 'test_*.py' -v
node examples/online_serving/gander_brain/test_chat.cjs
node examples/online_serving/gander_brain/test_console.cjs
node --check examples/online_serving/gander_brain/ui/adapter.js
```

47 项 Python 回归通过；两个 Node 事件流测试通过。验证内容包括：

- 原有真实原生 Gateway/provider/SQLite 配合替身模型的任务启动、同会话多任务、完整任务文本、短噪声保护、故事期间执行后补报、失败重试、模型 epoch 和 fence 回归。
- 新页面资源能通过 HTTP 加载、HTML ID 无重复、静态脚本挂钩有效、ASR 语言事件不会作为模型输入转发。
- 工作区 HTTP 文件查询/下载、默认禁止上传、越界路径拒绝、开启上传后的写入、不覆盖、20 MiB 上限和失败清理。
- 新控制台默认 PCM 不修改、真实 playback.ack 原样转发、可选噪声门、历史归档及 Reset view 不发送模型重置/取消。

本地浏览器实际检查了暗色三栏布局、目录导航、文本文件预览、历史窗口和脚本错误；浏览器未发现 JS error/warn。ui/preview.jpg 保存本地临时工作区和模拟后端的界面截图，不是实际模型运行证明。

测试模型、ASR 和 Codex App Server 采用替身；未在当前 Windows 环境进行真实 GPU/麦克风/Codex 推理。preview_ui.py 仅为本地 UI 临时工作区测试服务，不能作为 Linux 生产启动入口。

## Linux 完整验收

1. Start session，确认任务指令的真实 ASR 和模型字幕出现在时间线，播放 ACK 持续返回。
2. 说“使用真实工具查询当前工作目录路径”，确认 task_detected、accepted、task_snapshot 和最终结果，路径仍来自 Brain/Codex，不是文件面板数据。
3. 任务执行中要求讲故事，故事结束后确认原任务 applied/task_notification 和实际语音补报。
4. 同一会话再查询文件，确认新 task_id；测试追加、侧问、取消等原有控制。
5. 任务运行中点击 Clear 或 Reset view，任务卡和后台执行继续，完成后仍补报；检查本地历史已保存清空前的对话。
6. 查询/预览/下载文件；若启用上传，上传一个新文件后由 Brain 用真实工具读取它，确认原有执行功能仍可用。
7. Stop 后再 Start，确认工作区名额正常释放，历史可查看，旧会话停止行为保持原样。

这些是现场验收步骤，本地回归不能替代实际 Linux 模型/音频验证。回归已覆盖关键任务链路，未宣称仅靠静态截图就证明所有真实模型行为完全不受影响。
