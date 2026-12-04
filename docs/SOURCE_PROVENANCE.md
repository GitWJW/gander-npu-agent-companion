# Source provenance and review boundaries

This inventory associates the public source groups with their known origin. It documents attribution and the remaining rights review; it is not a legal determination of ownership or a completed file-level copyright clearance.

| Public source group | Known provenance / modification |
|---|---|
| `patches/vllm-ascend.patch` | vLLM-Ascend v0.31.0rc1, pinned SHA in `sources.tsv`; modifies `vllm_ascend/ops/layernorm.py` for the local NPU compatibility path. |
| `patches/vllm-omni.patch` | vLLM-Omni draft #7346 by Sy0307, pinned head; modifies 18 existing engine, runner, model, stage-input, shared realtime client and test/doc files. The Gander model implementation remains upstream work. |
| `patches/native-runtime.patch` | Omni-Interaction-Agent pinned Runtime revision; modifies `gander_runtime/gander_runtime/gateway.py`. |
| `patches/native-asr.patch` | Separate Omni-Interaction-Agent pinned ASR revision; modifies `minicpm_ft/mcpmft/infer/asr.py`. |
| `overlay/.../gander_brain/ui/app.css`, `ui/index.html` | Adapted/reused from the local optimized native Omni-Interaction-Agent frontend, derived from upstream `minicpm_ft/mcpmft/infer/static/`. See the overlay's `FRONTEND_MIGRATION.md`; preserve the upstream attribution and review the intermediate local modifications. |
| Other `gander_brain` application, UI adapters, tests and docs | Local integration work using the upstream Gander and shared vLLM-Omni interfaces; review individual authorship, reused snippets and any file-specific notices. |
| Launchers, deployment templates and documentation | Local integration material; check new-code authorization before releasing. |

Upstream root license files were observed to be Apache-2.0 and are preserved in [LICENSES](../LICENSES/). See [third-party notices](../THIRD_PARTY_NOTICES.md) and `sources.tsv` for the exact source revisions. The patch headers identify modified upstream files; the source bootstrap fetches upstream trees separately rather than vendoring them.

The public tree contains source, documentation and test fixtures, not model weights, installed Python/NPU/OpenCode binaries, business recordings, private workspaces or private archives. The targeted history scan found no matches for known private endpoint and credential patterns; it does not guarantee the absence of all sensitive information.

Before any broader release, the responsible maintainer/rights holder must confirm the local code's authorization (including any employer approval that applies), copied frontend/third-party asset provenance and applicable notices. Do not mark this review complete until confirmed. Test fixtures and public demo evidence must use synthetic or authorized data.
