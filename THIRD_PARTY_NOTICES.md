# Third-party source and attribution inventory

Public alpha attribution inventory — the outstanding review of original headers, assets, notices and authorization must be confirmed by the rights holder. If publication is not yet authorized, keep the repository private until review is complete. Local modifications do not transfer authorship of upstream code.

| Source | Source revision | Use |
|---|---|---|
| [vLLM](https://github.com/vllm-project/vllm) | db9527a46873454610df6dbedf79a36d6bf1a7f6 | Compatible base, fetched by bootstrap |
| [vLLM-Ascend](https://github.com/vllm-project/vllm-ascend) | 5e40bc723165bfc8d8b1ec245ce5908a45dfd9d2 | NPU base, small RMSNorm compatibility patch |
| [vLLM-Omni](https://github.com/vllm-project/vllm-omni) / [Gander draft #7346 by Sy0307](https://github.com/vllm-project/vllm-omni/pull/7346) | 313b1a18872d743e7aa7687d9348f1ce32fb20c8 | Model integration base, local NPU/duplex/client patch and application overlay |
| [Omni-Interaction-Agent](https://github.com/Omni-Interaction-Gander/Omni-Interaction-Agent) | 847ad12f7c6d4d0f1768fcd5b89a9628576d5f24; b3d8a3da245ade95f5e3ed7fae267fd20b593338 | Native task Runtime and separate ASR source; two scoped patches |

The root LICENSE files of these pinned upstream repositories were observed to contain Apache License 2.0 and are retained under LICENSES/. Upstream files are fetched separately, with original license notices and headers preserved. The [source provenance inventory](docs/SOURCE_PROVENANCE.md) records the known file groups, including the adapted UI/interface behavior that still needs a file-level attribution review; do not claim ownership of upstream Gander or its model implementation.

OpenCode 1.2.27, Python packages, Gander and Qwen model weights, and the NPU base image are downloaded separately, not included in this source repository; their own licenses and terms apply. Review those terms before redistributing binaries or weights. The public repository intentionally excludes private archives, runtime logs, workspaces and model/CLI credentials.
