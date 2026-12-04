# Contributing

This companion keeps the Gander application and pinned backend adaptation separate from upstream vLLM-Omni. Do not submit the entire patch stack as one upstream PR.

## Development

- Branch from a released tag; use `perf/npu-*` for measured inference changes, `feat/agent-*` for application/worker changes, and `compat/upstream-*` for upstream rebases.
- Use `sources.tsv` as the authority for backend base revisions. Run `./bootstrap.sh` in a fresh checkout and edit the corresponding local source trees.
- Record source changes as Git commits in their source repositories. Regenerate the relevant base-to-change patch or application overlay from reviewed commits; do not duplicate an overlay file in a patch. Keep the same upstream base unless deliberately migrating it.
- Update the dependency/version matrix, regenerate `./scripts/update-manifest.sh`, and re-run bootstrap from a fresh clone.
- Never commit model weights, local config, API credentials, business fixtures, native binary environments or runtime logs.

## Validation

Use the documented pinned NPU environment. For application changes, run:
```bash
cd code/vllm-omni-pr7346
export PATH=/usr/local/python3.12.13/bin:$PATH
export PYTHONPATH="$PWD:$PWD/../../.gander-asr-deps:$PWD/../Omni-Interaction-Agent/minicpm_ft"
export GANDER_TEST_OPENCODE_BIN="$PWD/../../.gander-opencode/bin/opencode"
python -m unittest discover -s examples/online_serving/gander_brain -p 'test_*.py'
node --test examples/online_serving/gander_brain/test_*.cjs tests/examples/test_realtime_web_profiles.cjs
```
Node is required only for browser-event tests. Real hardware changes also require single/dual session and audio/ASR/agent checklists with the runtime versions, load and evidence. Do not claim real model acceptance based on mock tests.

For performance PRs, describe the hypothesis, exact base and candidate commits, hardware/configuration, matched input/workload, warmup, repeat count, P50/P95 and functional quality. One optimization per commit is preferred.

## Upstream contributions

Reproduce generic bugs and performance improvements against the supported upstream revision first, then submit a focused PR to the correct upstream repository. Coordinate model-specific changes with Gander's upstream author and maintainers. Preserve authorship, required notices and applicable upstream contribution rules. See [#8958](https://github.com/vllm-project/vllm-omni/issues/8958) and [#7346](https://github.com/vllm-project/vllm-omni/pull/7346).
