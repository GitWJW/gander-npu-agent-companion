# Gander 后台 Agent：Codex / OpenCode 切换

本扩展只替换后台任务执行与 Coordinator 规划 Provider。Gander NPU
全双工语音推理、NPU ASR、字幕、插话打断、任务状态、用户确认、任务结果播报沿用现有链路。
默认仍使用 Codex，无需迁移原有配置。OpenCode 使用独立本地 CLI 进程，
不需要登录 Codex，也不会将配置的模型自动替换成其他模型。

## 1. 安装与检查

当前环境为 Ubuntu 22.04 / aarch64 / Python 3.12.13 / Ascend CANN 9.3。
保留已经适配的三套 vLLM 包以及现有 Gander、ASR 权重。
以下命令在当前 NPU 工作区执行，OpenCode 版本固定为已验证的 1.2.27：

```bash
cd /workspace/work/gander
mkdir -p .gander-opencode/bin
curl -fL https://github.com/anomalyco/opencode/releases/download/v1.2.27/opencode-linux-arm64.tar.gz \
  -o .gander-opencode/opencode-linux-arm64-1.2.27.tar.gz
tar -xzf .gander-opencode/opencode-linux-arm64-1.2.27.tar.gz -C .gander-opencode/bin
.gander-opencode/bin/opencode --version

export PATH=/usr/local/python3.12.13/bin:$PATH
cd code/vllm-omni-pr7346
python -c 'import httpx, uvicorn; print(httpx.__version__)'
```

如缺少 Web 依赖，参照 [LEAN_NPU.md](LEAN_NPU.md) 中的安装方式，
补充 `examples/online_serving/gander_brain/requirements.txt`，不要升级现有 NPU 推理依赖。

## 2. 配置 OpenAI 兼容模型服务

待 Qwen/DeepSeek 的模型服务提供后，填写真实地址和模型 ID（以下为占位值）：

```bash
export GANDER_BACKEND_CLI=opencode
export GANDER_OPENCODE_BASE_URL='http://MODEL_HOST:8000/v1'
export GANDER_OPENCODE_MODEL='MODEL_ID'
# 可选：如果 Coordinator 使用同一地址下的另一模型
# export GANDER_OPENCODE_COORDINATOR_MODEL='PLANNER_MODEL_ID'
# 可选：有认证的服务通过环境变量提供密钥，不要写入源码
# export GANDER_OPENCODE_API_KEY=...
export GANDER_OPENCODE_CONTEXT_TOKENS=32768
export GANDER_OPENCODE_OUTPUT_TOKENS=4096
export GANDER_OPENCODE_TIMEOUT=600
```

模型 ID 必须精确匹配服务的 `/v1/models` 返回值。服务需支持
`/v1/chat/completions` 流式响应、工具调用及 tool role 的多轮对话；
Coordinator 还需要稳定地生成符合约束的 JSON。vLLM 的工具解析器、
自动工具调用参数与模型版本、聊天模板有关，应以该模型的部署说明为准。
上下文和输出限制须与模型侧真实配置一致。只支持一个 API 基地址，
可配置该地址下不同的执行模型和规划模型。OpenCode 的推理负载在已配置的
模型服务上，CLI 自身不占用 Gander 的 NPU 显存。

## 3. 启动

沿用原来的 Gander 与 ASR 服务（端口 8091、8995），只需重启 Web 网关。
如果服务器尚未部署基础模型，先按照 [LEAN_NPU.md](LEAN_NPU.md) 和
[QWEN_NPU_ASR.md](QWEN_NPU_ASR.md) 完成对应模型服务的启动。

```bash
export GANDER_ENABLE_BRAIN=1
export GANDER_BRAIN_MODE=coordinator  # 或 lean
./serve-gander-web.sh --asr-url http://127.0.0.1:8995 --check-config
# 在已有网关停止后执行
mkdir -p ../../logs
nohup ./serve-gander-web.sh --asr-url http://127.0.0.1:8995 \
  > ../../logs/gander-opencode-web.log 2>&1 &
curl http://127.0.0.1:7862/brain/config
```

打开原有 Web 页面。标题区域显示例如 `Coordinator · OpenCode · Qwen3-32B`，
长模型名省略显示，鼠标悬停可查看完整名称与规划模型。
任务仍按同一原生 Runtime 协议执行。切换 CLI 不会迁移旧 CLI 的内部会话，
建议在任务结束、新会话开始前切换。

恢复 Codex：停止旧 Web 网关，保持其他配置不变后重新启动：

```bash
export GANDER_BACKEND_CLI=codex
nohup ./serve-gander-web.sh --asr-url http://127.0.0.1:8995 \
  > ../../logs/gander-codex-web.log 2>&1 &
```

Codex 默认仍使用自身配置模型，若设置了 `GANDER_BRAIN_MODEL` 则显示具体 ID。

## 4. 验证

真实模型端点就绪后，首先独立检查任务执行，不经过语音：

```bash
mkdir -p var/gander-brain/fixture
printf '测试文件\n' > var/gander-brain/fixture/brain-proof.txt
python examples/online_serving/gander_brain/verify_brain.py \
  --backend-cli opencode --opencode-bin ../../.gander-opencode/bin/opencode \
  --opencode-base-url "$GANDER_OPENCODE_BASE_URL" \
  --opencode-model "$GANDER_OPENCODE_MODEL" --brain-mode coordinator \
  --workspace "$PWD/var/gander-brain/fixture" --expect brain-proof.txt --timeout 180
```

在前端用语音验证：列出文件、读取 Word/Markdown、创建文档、编写 Python，
在后台任务执行时询问普通问题、插话、取消任务和响应任务确认。
操作成功应以实际文件、终态和用户可听到的回复为准。

自动测试（无需真实模型服务）：

```bash
export PYTHONPATH="$PWD:$PWD/../../.gander-asr-deps:$PWD/../Omni-Interaction-Agent/minicpm_ft"
export GANDER_TEST_OPENCODE_BIN="$PWD/../../.gander-opencode/bin/opencode"
python -m unittest discover -s examples/online_serving/gander_brain -p 'test_*.py'
node --test examples/online_serving/gander_brain/test_*.cjs tests/examples/test_realtime_web_profiles.cjs
```

真实 CLI 的自动测试采用确定性的本地 OpenAI 兼容服务，因此验证协议及工具，
不评价真实 Qwen/DeepSeek 的任务理解、工具选择和响应质量。
可选的 `verify_cli_voice.py PORT LABEL` 使用 Playwright 和仓库录音，
测试工作区需要一个包含“松柏七号”的 `pickup-code.md` 测试文件。
日志位于 `var/gander-brain/<session>/`（包括 `opencode/opencode.stderr.log`、
`bridge.jsonl`、任务账本和 Coordinator 规划证据）。

## 5. 当前 OpenCode Provider 能力范围

支持工作区文本读写、文件列表、创建目录、Python 语法检查及 Word正文读取，
不开放任意 Shell、网络工具或工作区外的文件读写。写入可配置为
`GANDER_OPENCODE_WRITE_APPROVAL=ask`，在前端确认一次后执行。
任务支持取消、同一任务会话的后续指令、用户补充信息与权限确认；
执行中的新指令在下一轮处理。不支持独立并发 side query 或跨进程会话恢复。
原有 Codex Provider 的功能与配置没有改变。

## 6. 2026-11-30 当前环境验证记录

- 实际 OpenCode CLI 1.2.27（aarch64）与本地 OpenAI 兼容测试端点：
  Lean + Coordinator、MCP 实际读写、续接、取消、运行中补充指令、
  模型返回格式异常、只读、询问/批准/拒绝权限均通过。
- Python 126 项、前端 JavaScript 54 项回归通过。
- Gander 真实 NPU 双工推理 + 当前 Qwen3-ASR-1.7B NPU 语音识别：
  四组浏览器录音回放（OpenCode/Codex × Lean/Coordinator）均取得实际
  工作区文件内容，后台任务执行时先回答了独立的算术问题，再播报任务结果；
  页面无 JavaScript 异常。任务耗时按执行终态展示。
- 模拟端点仅验证 OpenCode 协议和集成链路；没有真实 Qwen/DeepSeek Agent
  服务地址，因此不能评价其 Agent 推理质量或生产吞吐。正式网关仍是 Codex。

本机证据：`/workspace/work/gander/logs/20261130/opencode-*.log`，
其中 `opencode-{coordinator,lean,codex-regression,codex-lean}-browser.log`
记录语音回放、字幕、任务状态、播报顺序和异常；`cli-label-786{2,3}.png`
记录两种 CLI 的标题区域。
