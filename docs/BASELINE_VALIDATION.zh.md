# 交付重建验证记录（2026-12-04）

以下是在当前 NPU 容器的独立临时目录中执行的实际检查，并非在目标服务器重新完成模型推理。

| 检查 | 结果 |
|---|---|
| 社区 vLLM / Ascend tag、Omni PR head、两个原生 Gander commit 可达 | PASS |
| 全新目录从 GitHub fetch 五个固定 checkout，应用四个 patch 及新增文件 | PASS |
| 重建的所有已修改文件和新增 overlay 文件逐字节对比当前工作区 | PASS |
| Bash launcher/安装脚本语法检查 | PASS |
| 使用当前基础依赖对真实 Gander 权重生成组合索引、配置和软链接 | PASS |
| 重建源码的 OpenCode Lean / Coordinator --check-config | PASS |
| Python 单元及集成回归（真实 OpenCode 1.2.27 CLI，确定性本地兼容 API fixture） | 132/132 PASS |
| Node 24 前端及实时音频事件回归 | 54/54 PASS |
| 社区 vLLM-Omni v0.34.0 活动 manifest、arm64 子 manifest、镜像配置 | PASS，CANN 9.3.0、Python 3.12.13 路径一致 |

镜像 registry manifest list:
`sha256:333cf2cc24da537be6b8bb7f6b740f375dce2efdc78194e900e3ba8b6eeb1fd6`

linux/arm64 child:
`sha256:cfb3b558172868b7017051a6a5e4a65ba581521abd39d17c17e5f32d9c01d82b`

原服务健康接口在本次整理时确认：ASR Qwen3-ASR-1.7B / npu:1；OpenCode coordinator/lean 两个网关；模型名称 qwen3.6-35b-a3b；双会话配置。未停止原服务，也未进行跨服务器实际模型加载或外部收费 API 测试。隔离依赖测试复用了本机已安装目录；目标服务器安装、NPU 内存和真实语音/任务验收仍按 README 执行。
