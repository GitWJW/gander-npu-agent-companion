# Gander on Ascend NPU: Full-Duplex Voice and Agent Runtime

[![Source checks](https://github.com/GitWJW/gander-npu-agent-companion/actions/workflows/source-checks.yml/badge.svg)](https://github.com/GitWJW/gander-npu-agent-companion/actions/workflows/source-checks.yml)
[![Experimental alpha](https://img.shields.io/badge/status-experimental%20alpha-orange)](https://github.com/GitWJW/gander-npu-agent-companion/releases/tag/v0.1.0-alpha)

> **Experimental public alpha.** Independent companion application and integration kit, not an official vLLM-Omni Gander release. See [v0.1.0-alpha](https://github.com/GitWJW/gander-npu-agent-companion/releases/tag/v0.1.0-alpha) and the [validation and publication checklist](docs/PUBLICATION_CHECKLIST.zh.md) for the remaining review and target-hardware acceptance boundaries.

This project demonstrates Gander full-duplex speech and asynchronous application-side agent tasks on Ascend NPU, reusing vLLM-Omni and the native Gander Runtime. It keeps model serving independent from the optional worker CLI and its language model.

## Features

- Two realtime sessions on one Gander vLLM-Omni instance on two visible 64-GiB Ascend NPUs.
- Thinker/Talker/Code2Wav serving, separate Qwen3-ASR NPU sidecar, interruption and playback coordination.
- Optional Lean and Coordinator agents, Codex/OpenCode providers, task status/confirmation/cancellation and result delivery.
- A local web console with conversation history and workspace file operations.

## Architecture

```mermaid
flowchart LR
    B["Browser: audio / playback / workspace"] <-->|"Realtime WebSocket"| G["Voice-agent gateway"]
    G <-->|"Full-duplex audio / tool result"| N["vLLM-Omni on Ascend NPU"]
    N --> T["NPU 0: Thinker + Talker"]
    N --> W["NPU 1: Code2Wav"]
    G --> A["NPU 1: Qwen3-ASR sidecar"]
    G <-->|"Tasks and results"| R["Optional native Agent Runtime"]
    R --> C["Codex or OpenCode CLI"]
    C --> M["Configured external language model"]
```

Model serving does not depend on a worker CLI or its model endpoint. The optional gateway connects the speech, transcript, and task-delivery flows.

## Compatibility

This prototype is pinned to the unmerged Gander [draft PR #7346](https://github.com/vllm-project/vllm-omni/pull/7346) at `313b1a18872d743e7aa7687d9348f1ce32fb20c8`, vLLM 0.31.0, vLLM-Ascend 0.31.0rc1 and two pinned native Runtime/ASR revisions. See [sources.tsv](sources.tsv). It does **not** claim Gander support in upstream main.

Validated local environment: Linux aarch64, Ubuntu 22.04, Python 3.12.13, CANN 9.3.0, Torch 2.10.0+cpu, Torch NPU 2.10.0.post7. The public `quay.io/ascend/vllm-omni:v0.34.0` candidate image has matching ARM64/CANN/Python metadata; it still requires target-machine verification. See [deployment guide](docs/DEPLOYMENT.zh.md).

## Quick start

In a compatible NPU container with GitHub, PyPI and model access:

```bash
git clone https://github.com/GitWJW/gander-npu-agent-companion.git
cd gander-npu-agent-companion
# Optional: pin the experimental release with git checkout v0.1.0-alpha.
export PATH=/usr/local/python3.12.13/bin:$PATH
source /usr/local/Ascend/ascend-toolkit/set_env.sh
source /usr/local/Ascend/nnal/atb/set_env.sh
./bootstrap.sh
./install-deps.sh
./scripts/preflight.sh
cp deploy.env.example deploy.env
# Edit deploy.env: local model paths, private model service URL and model ID.
# Obtain Gander-Omni/Gander and Qwen/Qwen3-ASR-1.7B separately.
./scripts/prepare-model.sh
```

Run the model, ASR and web gateway separately:
```bash
nohup ./scripts/start-model.sh > logs/gander-model.log 2>&1 &
nohup ./scripts/start-asr.sh > logs/gander-asr.log 2>&1 &
# Wait for model and ASR loading, then verify both endpoints.
curl -fsS http://127.0.0.1:8091/health
curl -fsS http://127.0.0.1:8995/health
# Configure API authentication if required, then start the web gateway.
./scripts/start-web.sh --check-config
nohup ./scripts/start-web.sh > logs/gander-web.log 2>&1 &
./scripts/check-services.sh
```

The web console binds to loopback by default (7863). Use SSH forwarding or an authenticated TLS gateway. For offline deployment, prepare the pinned source and isolated dependencies on an authorized connected system before transferring them; do not install a different CANN/Torch stack into the image.

## Scope and safety

The optional agent uses an explicitly configured OpenAI-compatible model endpoint. Tool execution stays in the application/worker, not the inference engine. The bundled OpenCode provider restricts tools to a dedicated workspace and supports write approval. The main-branch deployment template defaults to explicit write approval (`ask`); use `allow` only for a trusted, dedicated test workspace. This demo is not a multi-tenant security boundary: sessions have independent conversation state, but a configured workspace can be shared. Do not expose it directly to an untrusted network. Do not send confidential workspace content to an unapproved model API. Closing a browser connection can end its tasks.

## Validation and roadmap

The source baseline passed 132 Python and 54 JavaScript regression tests using deterministic fixtures (including the real OpenCode CLI against a local fixture API). The source-checks CI workflow validates pinned reconstruction, manifest, shell/Python syntax and JavaScript event regressions on CPU; it does not run NPU inference or the 132 full Python integration tests. These checks do not prove arbitrary external model quality, target-hardware compatibility or performance. See [baseline evidence](docs/BASELINE_VALIDATION.zh.md), [release candidate verification](docs/RELEASE_CANDIDATE_VALIDATION.zh.md) and [roadmap](docs/ROADMAP.zh.md).

Upstream relationship: [RFC #8958](https://github.com/vllm-project/vllm-omni/issues/8958) and [draft #7346](https://github.com/vllm-project/vllm-omni/pull/7346). Generalizable fixes should be reproduced on current upstream and submitted as narrow PRs; model-specific integration remains pinned until the upstream contract is ready.

The repository contains the Apache-2.0 license and upstream notices; the outstanding file-level attribution and rights review must be confirmed by the rights holder. See the publication checklist. See [third-party notices](THIRD_PARTY_NOTICES.md). This is an independent project; upstream names do not imply endorsement.
