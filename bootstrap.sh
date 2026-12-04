#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
root=$PWD
sha256sum -c SHA256SUMS >/dev/null
while IFS=$'\t' read -r dir url commit ref patch; do
  mkdir -p "$(dirname "$dir")"
  if [[ ! -d "$dir/.git" ]]; then
    [[ ! -e "$dir" ]] || { echo "Refusing existing non-checkout: $dir" >&2; exit 1; }
    git init -q "$dir"
    git -C "$dir" remote add origin "$url"
  fi
  if ! git -C "$dir" cat-file -e "$commit^{commit}" 2>/dev/null; then
    if [[ "$ref" != '-' ]]; then
      git -C "$dir" fetch --depth=1 origin "$ref" || true
    fi
    if ! git -C "$dir" cat-file -e "$commit^{commit}" 2>/dev/null; then
      git -C "$dir" fetch --depth=1 origin "$commit"
    fi
  fi
  if ! git -C "$dir" rev-parse --verify HEAD >/dev/null 2>&1; then
    git -C "$dir" checkout --detach "$commit"
  fi
  [[ "$(git -C "$dir" rev-parse HEAD)" == "$commit" ]] || { echo "Wrong HEAD: $dir" >&2; exit 1; }
  if [[ "$patch" != '-' ]]; then
    if git -C "$dir" apply --check "$root/patches/$patch"; then
      git -C "$dir" apply "$root/patches/$patch"
    elif git -C "$dir" apply --reverse --check "$root/patches/$patch"; then
      echo "Already applied: $patch"
    else
      echo "Patch conflict: $patch" >&2; exit 1
    fi
  fi
done < sources.tsv
# Existing files must match byte-for-byte; do not overwrite local edits.
src="$root/overlay/vllm-omni-pr7346"
dst="$root/code/vllm-omni-pr7346"
while IFS= read -r -d '' f; do
  rel=${f#"$src/"}
  if [[ -e "$dst/$rel" ]]; then
    cmp "$f" "$dst/$rel" || { echo "Overlay conflict: $rel" >&2; exit 1; }
  else
    mkdir -p "$(dirname "$dst/$rel")"
    cp -p "$f" "$dst/$rel"
  fi
done < <(find "$src" -type f -print0)
mkdir -p logs gander-workspace
echo "Source overlay ready at $root/code"
