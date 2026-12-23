#!/usr/bin/env bash
# Builds the ingest function's package for Linux ARM, without Docker.
# Lambda can't store compiled files and CDK resets file dates, so compiled code ships with unchecked hashes.
set -euo pipefail
cd "$(dirname "$0")/.."
out=${1:-infra/build/ingest}
requirements=$(mktemp)
trap 'rm -f "$requirements"' EXIT

rm -rf "$out"
mkdir -p "$out"
uv export -q --locked --only-group ingest --no-emit-project -o "$requirements"
uv pip install -q --target "$out" --python-version 3.14 --python-platform aarch64-manylinux_2_28 \
    --only-binary :all: --no-deps --require-hashes -r "$requirements"
rm -rf "$out/bin" "$out/.lock"
rsync -a --exclude __pycache__ src/omni_pilot_cloud "$out/"
uv run -q --no-project -p 3.14 python -m compileall -q -j 0 --invalidation-mode unchecked-hash \
    -s "$out" -p /var/task "$out"
