#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
uname -m
npu-smi info
"$PY" - <<'PY'
import sys
import importlib.metadata as m
import torch, torch_npu
assert sys.version_info[:2] == (3,12), sys.version
for name in ['torch','torch_npu','triton','triton_ascend','transformers','vllm','vllm_ascend','vllm-omni','fastapi','uvicorn','websockets']:
    try: print(name, m.version(name))
    except m.PackageNotFoundError: print(name, 'not installed')
assert torch.npu.device_count() >= 2, 'At least two visible NPUs required'
for i in range(2):
    x=torch.ones(4,device=f'npu:{i}')
    assert (x+x).cpu().tolist() == [2.0]*4
    print('PASS lightweight NPU calculation',i)
PY
if [[ -d "$OMNI" && -d "$ROOT/.gander-deps" ]]; then
  cd "$OMNI"
  export PYTHONPATH="$OMNI:$ROOT/code/vllm-031:$ROOT/code/vllm-ascend-031:$ROOT/.gander-deps${PYTHONPATH:+:$PYTHONPATH}"
  "$PY" - <<'PY'
import vllm,vllm_ascend,vllm_omni
for m in (vllm,vllm_ascend,vllm_omni): print(m.__name__,m.__file__)
PY
fi
