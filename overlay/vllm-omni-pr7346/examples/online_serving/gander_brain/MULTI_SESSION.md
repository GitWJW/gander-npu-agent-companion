# Gander Brain 多会话

## 原因与范围

旧版 8084 网关使用全局 asyncio.Lock，仅准入一个连接。现在使用容量受限的信号量；默认仍为 1，通过 --max-sessions 显式开启。
每个连接独立创建 backend WebSocket、BrainBridge owner、LiveVoice、Gateway/Provider、SQLite 账本和 UUID Runtime 目录。关闭连接仅清理该连接的资源。
模型推理、原生打断、播放 ACK、工具调用、任务结果回注均沿用现有路径。

## 配置

8091 必须使用支持并发的部署配置。例如在 vllm-omni 工程目录启动：

```bash
vllm serve /absolute/path/to/gander-model --omni --trust-remote-code \
  --deploy-config vllm_omni/deploy/gander.yaml --port 8091
```

当前 gander.yaml 的 duplex_session.max_sessions、active_stream_window 和各阶段 max_num_seqs 为 4。
不要假定正在运行的服务已经加载此配置，检查实际启动命令和配置。

在现有 8084 server.py 命令中增加：

```bash
--max-sessions 2
```

重启网关，强制刷新页面。先用两个浏览器或设备验证，再评估是否提升到 4。
网关配置应与后端容量匹配；超过网关上限返回 resource_exhausted。
多个 Uvicorn worker 各有自己的准入计数；本实现按单进程运行。

## 实际验证

1. 两个设备同时 Start session，分别提不同普通问题，确认文本和音频不会串联。
2. 分别提交带不同标记的只读 Brain 任务，核对日志 owner、model_session、task_id 和 Runtime 目录相互独立。
3. A 插话打断，B 的播报持续；A 关闭后，B 仍可提交任务。
4. 再开启 C，确认释放名额可复用；超过配置上限时应明确拒绝。
5. 写文件验证使用不同名称，例如 session-a-proof.txt 和 session-b-proof.txt，创建后各自读取核验。

工作目录仍是启动参数 --workspace 指定的同一目录，文件不按会话隔离；不要在并发写入测试中操作同一文件。
ASR 服务、Codex 后端和 GPU 负载决定实际延迟，网关并发上限不会增加这些服务的算力。

## 本地验证边界

50 项 Python 回归测试通过。新增 loopback 双会话测试覆盖独立 Runtime 目录、消息路由、满额拒绝、退出释放和存活连接。
该测试使用模拟模型和 Codex App Server，没有验证真实 GPU 并发音频和实际 Codex 多任务负载。
