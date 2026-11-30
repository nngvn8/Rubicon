#!/bin/bash

RUBICON_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG="${RUBICON_ROOT}/experiments/configs/benchmark_example.yaml"
cd "$RUBICON_ROOT"

PLAN_SOURCE=plans

sed -i -E "s/^plan_source:.*/plan_source: ${PLAN_SOURCE}/" "$CONFIG" || exit 1
sed -i -E "s/^(  into_join:).*/\1 true/" "$CONFIG"
bash scripts/run_benchmark_batches.sh

PLAN_SOURCE=pb_plans

sed -i -E "s/^plan_source:.*/plan_source: ${PLAN_SOURCE}/" "$CONFIG" || exit 1
sed -i -E "s/^(  into_join:).*/\1 false/" "$CONFIG"
bash scripts/run_benchmark_batches.sh