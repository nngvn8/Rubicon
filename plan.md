# Run data structures and metadata plan

Goal: readable, flat, typed run objects in `scripts/benchmark_plotting`, and one clean metadata layout in the files written by `experiments/`.
(The older refactor plan is `scripts/benchmark_plotting/plan.md`.)

Status: steps 1 to 5 are implemented. The migration of `benchmarking/data` is written but not yet run (see 3).

## 1. File format (writers: `experiments/run_query.py`, `experiments/utils/memory.py`)

`metadata.benchmark` is built once in `run_query.py`. `results.json` adds its own fields to it; `memory_summary.json` adds the `memory` block.

```
results.json         metadata: { benchmark }
memory_summary.json  metadata: { benchmark, memory }
benchmark:           { setup, query_order, optimizer_config, compilation, mat_merging }
```

`benchmark.setup` (every scalar setting):
`session_id` (= run directory name), `created_at` (completion time), `workers_per_cu`, `scale_factor`, `warmup_rounds`, `measured_rounds`, `execution_mode`, `cu_restarted_between_runs` (YAML `benchmark.cu_restarted_between_runs`, recorded only), `plan_source` (results.json only).

`benchmark.query_order`: plan file names in submission order (workload, not setup).

`benchmark` groups: `optimizer_config` (was `optimization`), `compilation`, `mat_merging: {into_join}` (was `variant: {materialize_into_join}`).

`memory` (collector only):
`interval_ms`, `max_gap_ms`, `baseline_bytes`, `baseline_duration_ms`, `baseline_sample_count`, `tail_ms`, `mean_sample_interval_ms`, `max_sample_interval_ms`, `mean_read_ms`, `max_read_ms`, `collector_cpu_seconds`, `memtrack_events_dropped`, `memtrack_unpaired_shrinks`, `benchmark_error`, `errors`, `warnings`.

Dropped:
- `host`, `compute_unit`, `cu_pid`, `source`, `scope`, `clock`, `experiment` (free-text `reason`/`notes`)
- top level of `memory_summary.json`: `interpretation` (constant explanatory text, identical in every file)
- redundant: `sample_count` (rows of the CSV), `baseline_start_ns`, `baseline_end_ns`, `collector_wall_seconds`, `config_file`
- internal or obsolete: `pid_start_ticks`, `memtrack_log`, `pilot_read_seconds`, `requested_source`

`mat_merging` replaces `variant` everywhere:
- YAML key `mat_merging:`.
- CLI flag `--mat-merging KEY=VALUE`.
- Result directory `benchmarking/data/into_join=<value>/<mode>/<run>`.

`materialize_into_join` is no longer part of `optimizer_config`.

## 2. Python side (`scripts/benchmark_plotting/helpers/structures.py`)

- **Run classes:** `TimingRun` and `MemoryRun` share a `Run` base (`directory`, `benchmark`). They are flat dataclasses, filled stage by stage with `dataclasses.replace`.
  - `discover` sets the paths.
  - `load` sets the file contents.
  - `prepare_curves` sets the curves.
- **Metadata stays raw dicts:** `benchmark` and `memory`, because `load` does no checks. Properties cover the hot fields: `scale_factor`, `execution_mode`, `workers_per_cu`, `measured_rounds`, `merged_into_join`, `baseline_bytes`, `max_gap_ms`, `measured_plans`.
- **Memory run fields:** `rss_samples` (was `samples`), plus `summary_path`, `rss_path` and `events_path` (was `files{}`).
- **`Plan`:** `plan_id, query, round, warmup, start_ns, end_ns | None`, with `.completed`.
- **`Curve`:** one class (`t, allocation, estimate_t, estimate, start_ns, end_ns, retained`) for operator and plan curves.
  - `MemoryRun.operator_curves: dict[OperatorKey, Curve]` and `MemoryRun.plan_curves: dict[int, Curve]`, with no wrapper.
  - A plan curve spans its operators and sums their `retained`.
- **Figure data:** the `Trace` dataclass, plus the `PlanBar`, `OperatorSegment` and `OperatorKey` NamedTuples.
- **Settings dicts:** `timing` / `memory` stay dicts. Their schema is in the `config.py` docstring.

## 3. Steps

1. Done. Writers: shared `benchmark` block, `memory` block, renames, drops, `mat_merging`; tests in `experiments/tests`.
2. Done. The existing data in the `benchmarking/data` submodule was migrated once by a throwaway script (not kept in the repository): metadata rewritten in place, and the `materialize_into_join=*` directories renamed to `into_join=*`.
   - Verified on a copy: all 54 run directories migrated, nothing outside `metadata` changed, and memory plots are pixel-identical.
   - The submodule history holds the data before the migration (`8f7f918`).
3. Done. Readers: new metadata paths, `mat_merging`; `host` is no longer compared, `session_id` is ignored in comparisons.
4. Done. `helpers/structures.py`: `Run`, `TimingRun`, `MemoryRun`, `Plan`, `Curve`.
5. Done. `Trace`, `PlanBar`, `OperatorSegment`, `OperatorKey`.
