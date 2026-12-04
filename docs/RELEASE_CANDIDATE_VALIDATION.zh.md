# 发布候选验证

测试日期 2026-12-04。

- 从候选 Git 提交克隆到新的临时目录，核验 SHA256SUMS。
- 使用本机现有的五个上游 Git base commit 创建干净 checkout（不依赖远程下载），执行 bootstrap.sh 应用全部 patch 和 overlay：通过。
- 复用当前已验证的独立 Python 依赖、模型链接、OpenCode 1.2.27 CLI。
- Lean/Coordinator --check-config：通过。
- Python 自动回归（包含真实 CLI + 本地确定性 API fixture）：132/132 通过。
- Node 24 前端/音频事件回归：54/54 通过。
- 将五份测试的部分示例词/文件名脱敏为通用名称，另将候选测试中的一处表单文件名替换为示例名称；未修改运行时代码。

本次未重新安装基础镜像或 Python 依赖，未抢占正在运行的 NPU 模型服务；不是新设备真实语音/实际外部模型验收。公开发布前须完成 PUBLICATION_CHECKLIST.zh.md 未完成项。
