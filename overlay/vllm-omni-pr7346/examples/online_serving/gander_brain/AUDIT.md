# lean / coordinator 功能审查与修复

本次针对当前本地源码和原生 Gander Runtime 检查任务绑定、工具协议、结果解析、任务更新、通知投递、播放 ACK、打断、多会话、文件区和资源释放。

## 已修复

1. 迟到的旧 output_audio_buffer.cleared 曾清空全部网关播放记录。现在只清理它关联的 response_id，保留新回复的记录；没有 response_id 的全局清空语义保持。
2. 网关曾在客户端发送 ACK 时提前更新播放游标，即使后端拒绝 ACK。现在仅在后端 playback.acknowledged 后记账；非法、负数、NaN、Infinity 游标明确拒绝。
3. 新 generation 的任务继续执行时，Tasks 卡可能永久保留“已完成”。状态事件新增 generation，前端允许新轮次重新执行，并忽略旧 generation 的迟到状态。
4. Worker 能返回 completed 加空 full_result。现在降级为 partial 并解释缺少实际结果，保存原始回复，不虚构执行内容；这不替代真实工具证据核验。
5. 初始化请求在 session.created 前可能重复提交或改绑。现在记录 session.update 已发送状态，禁止重复初始化及中途改绑。
6. 浏览器畸形 JSON/数组请求曾结束整个会话。现在报告请求错误，随后合法请求仍能继续；畸形模型 function_call 缺少 call_id 也不再使输出循环崩溃。
7. ASR 比实时模型回答更晚完成时会误报无响应。增加话轮期间模型输出记录；协调期间仍保持原有不误报逻辑。
8. 格式规范化的证据文件写入失败曾可能中断 Worker 通知处理。现在明确记录证据保存错误，但继续处理结果。
9. 文件区遇到无法解析的链接曾导致列表失败。现在标记不可用或返回明确的路径错误；已有根目录限制、上传大小限制和不覆盖规则保留。

## 原生策略与有意保留的边界

- Coordinator 的 final=hold 是原生策略，不是网络异常。task_result 现在包含 final_delivery_timing，Conversation 对 hold 明确说明不自动语音播报；不擅自覆盖明确的静默策略。提示词明确“关闭工具过程播报不等于关闭最终结果”。
- 字面任务完成状态、文字结果到达、结果回注确认和实际语音播放是不同事实，不能相互替代。
- 默认 lean、单会话容量和只读沙箱保留。coordinator、多会话、workspace-write、方案语音均按现有参数显式开启。
- 两个会话的模型连接、Runtime 和账本独立，但 --workspace 是共享文件目录，不构成多租户文件隔离。无令牌访问按之前用户要求保留。
- 断开连接会关闭该会话的 Runtime；当前实现不承诺断线后后台继续执行或跨新会话恢复任务。
- 原生 Coordinator 创建一个主任务并监督 Worker，不等价于额外实现任意 DAG。
- 文件路径限制不应当被解释为对任意恶意本地进程、文件替换竞态或高权限 shell 的安全隔离。

## 验证

回归测试包含原生 Runtime/Coordinator 与模拟 Codex App Server、本机 WebSocket、多会话、任务结果和权限/取消路径；播放器使用实际 AudioWorklet 代码验证 PCM 队列和打断。
没有在本机验证真实 Linux GPU 并发、真实 Codex 权限升级与真实麦克风/扬声器。ASR 错字、Coordinator 规划质量和模型是否正确播报仍需要实际模型复验。

同步后重启 8084 并强制刷新。依次在 lean、coordinator 下验证：普通聊天；目录查询；写文件再读取核验；追加修改；批准/拒绝/取消；任务执行中插话及完成补报；两个设备分别执行任务；关闭一个连接后另一连接继续运行。
重点检查 task_result.result、final_delivery_timing、context.confirmed、后续音频转写和 playback.acknowledged。确实没有结果时应显示 partial 或明确缺失提示，而不是仅以 completed 宣称验证成功。

本轮最终验证：70 项 Python 回归测试通过；37 项原生播放器测试和三组前端检查通过。故障注入测试中的错误日志为预期验证输出。
