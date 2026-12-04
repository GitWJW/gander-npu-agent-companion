# Windows 10 客户端 / Linux 模型服务端

## 平台声明

server.py 和 verify_brain.py 新增 --deployment-os auto|windows|linux。
默认 auto 自动识别实际运行系统，原来的 Linux 命令可以继续使用。显式声明不符时拒绝启动。
这是本地网关/Runtime/Codex 的系统，不是远端 Gander 或 ASR 的系统。WSL 进程应声明 linux，即使宿主是 Windows。
页面 Task runtime、brain.ready.deployment_os、/brain/config 及 --check-config 输出显示实际部署系统。

## 组件和目录

Windows 本地运行浏览器、8084 网关、Runtime、Codex App Server 和工作目录；Linux 运行 8091 Gander 与 GPU ASR。
客户端不需要安装 vLLM 或加载 Gander 权重，也不需要为了远端 ASR 在客户端安装 CUDA/PyTorch。
保留 vllm-omni 工程的 gander_brain、realtime_web、Gander prompt 代码及原生 Omni-Interaction-Agent/minicpm_ft、gander_runtime 目录结构。不要只复制 HTML。
推荐 Python 3.12、更新的 Windows 10、Chrome/Edge。Codex 原生 Win10 是 best effort，需先完成 CLI 登录、沙箱初始化及本机工具验证。

## 示例启动（PowerShell）

先复制工程/原生 Runtime 源码、准备工作目录和参考音频，并将下方路径、MODEL_ID、模型服务器和 ASR 地址替换为实际值。

```powershell
python -m pip install -r "D:\GanderClient\vllm-omni-pr-7346-gander\examples\online_serving\gander_brain\requirements.txt"

python "D:\GanderClient\vllm-omni-pr-7346-gander\examples\online_serving\gander_brain\server.py" `
  --deployment-os windows `
  --backend "ws://MODEL_SERVER_IP:8091" `
  --model "YOUR_GANDER_MODEL_ID" `
  --ref-audio "D:\GanderClient\assets\ref_audio.wav" `
  --native-source "D:\GanderClient\Omni-Interaction-Agent" `
  --workspace "D:\GanderWorkspace" `
  --runtime-dir "D:\GanderClient\runtime" `
  --codex-bin "D:\Tools\codex.exe" `
  --asr-url "http://ASR_SERVER_IP:8995" `
  --asr-language zh `
  --brain-mode lean `
  --brain-output-mode prompt `
  --sandbox workspace-write `
  --host 127.0.0.1 --port 8084
```

浏览器访问 http://localhost:8084。需要 Coordinator 时改 --brain-mode coordinator，其他协调参数沿用 COORDINATOR.md；方案语音仍使用 --brain-progress-voice。
后端必须允许来自客户端的网络连接；后端 ws://127.0.0.1:8091 只对服务器本机有效，客户端应使用服务器可达地址或已配置的隧道地址。

## Codex 启动适配

Windows 使用实际 codex.exe。启动程序时不调用 cmd.exe、不拼接 shell 命令。
默认 --codex-bin codex 会先解析原生 exe；发现 npm .cmd/.bat shim 时仅在对应 OpenAI 包的 vendor 目录中定位匹配架构的 codex.exe。无法确定时明确报错，需要指定绝对 exe 路径。
检查安装入口可运行 Get-Command codex -All；shim 路径本身不是原生 exe。
Windows 使用支持异步子进程的 Proactor 配置，Uvicorn 显式单 worker/asyncio，不使用 reload。并发网页会话仍由 --max-sessions 控制，不需要多个 Uvicorn worker。
平台提示分别传递给 Gander、Worker 和 Coordinator，声明本地路径与 PowerShell 环境，不改变沙箱权限、工具调用、音频和打断策略。
原生 Coordinator 仍保持自身控制 Agent 的权限配置；不要用启动参数绕过批准规则。

## 配置检查与验证

在同一 server.py 命令末尾加 --check-config。它检查本地路径、Codex app-server 帮助协议和模式/平台信息，不能证明远端推理、登录或真实执行可用。
独立 Runtime 验证：

```powershell
python "D:\GanderClient\vllm-omni-pr-7346-gander\examples\online_serving\gander_brain\verify_brain.py" `
  --deployment-os windows `
  --native-source "D:\GanderClient\Omni-Interaction-Agent" `
  --workspace "D:\GanderWorkspace" `
  --runtime-dir "D:\GanderClient\runtime" `
  --codex-bin "D:\Tools\codex.exe" `
  --brain-output-mode prompt `
  --task "Use Windows-compatible filesystem tools to list the actual working directory and its immediate entries. Report names in full_result. Read only." `
  --require-command-execution --timeout 180
```

verify_brain 仍为只读；用于证明本地工具执行。再验证网页创建不同名称的文件并读取核验，确认文件实际出现在 D:\GanderWorkspace；分别测试 lean/coordinator、插话、权限、最终补报和两台浏览器的独立任务。
Windows 的文件上传仍使用原子硬链接和不覆盖策略，需要支持硬链接的文件系统（如 NTFS）；失败不应改为覆盖已有文件。

## 本地测试边界

平台检测、声明不符拒绝、Windows 原生 exe/npm vendor 解析、Linux 参数兼容及既有 Brain/播放器回归已测试。
未在目标 Win10 上实测真实 Codex、Windows 沙箱、远端 GPU 模型和真实音频。首次部署先跑配置检查与本地只读工具验证。
