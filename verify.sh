#!/usr/bin/env bash
set -euo pipefail
unset PYTHONOPTIMIZE

project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
workspace=$(mktemp -d)
trap 'rm -rf -- "$workspace"' EXIT
source_dir="$workspace/sic-escrow"
demo_dir="$workspace/demo"

printf '%s\n' 'Setting up the pinned SIC source and demo dependencies'
git init --quiet "$source_dir"
git -C "$source_dir" fetch --quiet --depth 1 https://github.com/siccfo/sic-escrow.git 834b12def092c0008672f57defca35391e0a1e04
git -C "$source_dir" checkout --quiet --detach FETCH_HEAD
git -c advice.detachedHead=false clone --quiet --depth 1 --branch v1.11.0 \
    https://github.com/foundry-rs/forge-std.git "$source_dir/lib/forge-std"
git -c advice.detachedHead=false clone --quiet --depth 1 --branch v5.3.0 \
    https://github.com/OpenZeppelin/openzeppelin-contracts.git "$source_dir/lib/openzeppelin-contracts"
test "$(git -C "$source_dir/lib/forge-std" rev-parse HEAD)" = "8e40513d678f392f398620b3ef2b418648b33e89"
test "$(git -C "$source_dir/lib/openzeppelin-contracts" rev-parse HEAD)" = "e4f70216d759d8e6a64144a9e1f7bbeed78e7079"

mkdir "$demo_dir"
cp -- "$project"/{demo.py,sic_tools.py,package.json,package-lock.json,requirements.txt} "$demo_dir/"
cd -- "$demo_dir"
npm ci --ignore-scripts --no-audit --no-fund
python3.11 -m venv .venv
.venv/bin/python -m pip --disable-pip-version-check install --quiet -r requirements.txt
.venv/bin/python -m pip check

printf '\n%s\n' 'Verifying default read-only access'
SIC_MAINNET=true SIC_MCP_ALLOW_WRITES=true .venv/bin/python -u demo.py --sic-source "$source_dir"
printf '\n%s\n' 'Verifying dispute, acceptance and silent finalization on Anvil'
.venv/bin/python -u demo.py --sic-source "$source_dir" --enable-local-writes
