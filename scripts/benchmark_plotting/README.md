# Benchmark comparison plots

## Maintenance guide (read before editing)

Binding rules for every change to this directory, human or AI. The refactor
described in [plan.md](plan.md) is finished; the pre-refactor scripts are gone.

### Structure
- Linear pipeline, called in order by `plot.py`; nothing else orchestrates:
  `config → discover → load → validate_loaded → prepare → validate_prepared → render → publish`.
- `pipelinesteps/`: one module per step (`prepare_*`/`render_*` split into `timing` and `memory`).
- `helpers/`: only code shared by at least two steps.
- `helpers/structures.py`: the objects passed between steps (`TimingRun`, `MemoryRun`, `Plan`, `Curve`, `Trace`, ...). Flat dataclasses with attribute access instead of nested dicts; metadata stays a dict as in the files (`run.benchmark`, `run.memory`), properties give the fields every step needs (`run.scale_factor`, `run.measured_plans`, ...).
- `testing/`: tests per step/helper.
- Root: entry point, `config.yaml`, `requirements.txt`, docs.
- Subcommands: `timing`, `memory`, `update-index` (rebuilds `index.html` from existing manifests only).
- Plot kinds are one table in `plot.py`: `kind → (prepare function, render function)`; which runs/kinds are used comes from the config. A new plot = one prepare function + one render function + one table row.

### Responsibilities per step
- `load`: read files into the run objects of `helpers/structures.py`. No checks; a missing section becomes `None` for `validate` to report.
- `validate`: only critical checks. Structural problem → raise. Statistical gap → notice, plot anyway. Do not add checks just because the module exists.
- `prepare`: all computation. Pure functions, data in → arrays/tables out. The only place where numbers are derived.
- `render`: arrays → matplotlib figure. No computation, no file I/O.
- `publish`: staging dir → figures → `manifest.json` → atomic rename → `index.html`.
- Notices: one `warn()` prints to stderr and records the message for the manifest. Never only one of both.

### Coding style
- Readable for intermediate Python: plain loops, pandas/numpy calls, small comprehensions. No decorators (except `@dataclass` and `@property` in `helpers/structures.py`), metaclasses, generators, functional tricks or frameworks. Type hints on signatures and dataclass fields only.
- One function per logical task. No micro-helpers, no god functions.
- One-line comment before each logical block, technical, saying what the next lines do (may restate the code; it is there to speed up reading).
- Blank lines separate logical blocks.
- Names say what a value is; singular for one value, plural for collections.
- Reduce code where possible; do not reintroduce removed machinery (see below).

### Configuration
- `config.yaml` is always the baseline. CLI flags override YAML keys one to one (flags, not positional arguments): explicit names read better and match the YAML keys.
- Timing pair under `timing:` (`baseline`, `comparison`), memory run directories and plot kinds under `memory:`. Example: `plot.py memory --runs DIR ... --plots timeline`, `plot.py timing --baseline DIR --comparison DIR`.
- One function parses YAML, one parses flags; they are called one after the other. Inputs YAML, outputs (manifest) JSON.

### Deliberate design decisions
- Current data format only. Older runs are migrated, not supported in code.
- Memory curves come from `memtrack_events.csv` (full resolution), not from the thinned `timeline`/`timeline_net` in `memory_summary.json`. No thinning in plotting.
- Memory lines: **RSS** (measured), **allocation** (requested capacity at event times, step line), **estimate** (step part for temporaries and frees, plus one straight-line ramp per output buffer from its alloc to its shrink, or to its operator's end if never shrunk; jumps are vertical). Integrals/averages of the estimate: trapezoid rule over the curve's own points, values interpolated only at the window edges (exact). Details: [plan.md](plan.md), "Estimate line".
- Allocation logic is copied from `experiments/utils/memtrack.py:derive`, not imported; the estimate is plotting's own model. The collector and C++ tracker stay unchanged.
- Curves are computed per operator `(plan, item)` and per plan, never saved; the CSV is the single source of truth.
- `buf` from the CSV is called `alloc_id` in plotting code.
- Timing change: only `change_ci` (median change + percentile bootstrap of both sides, fixed seed). The old `change` chart was dropped because it ignores baseline spread. The CI is drawn only if both sides have ≥ `min_ci_n` (10) observations; otherwise dot + notice. n stays in the labels. Bootstrap results are not written to files.
- Bootstrap is descriptive: resample count does not improve quality, sample size does; rounds are not independent.
- No auto-pairing of runs; baseline/comparison are configured explicitly.
- Reproducibility = simple manifest (inputs, config, notices, figures, timestamp). No fingerprints, rendering hashes, tamper detection or inputs-changed guards.
- Index: simple scan of manifests, no verification.
- Intermediate data stays in memory; only figures, manifests and the index are written.
- Figures should stay visually stable across refactors; tests may be restructured.

### Tests
- Prepare functions: tiny hand-made inputs with hand-checked numbers.
- Validate: one test per critical check.
- Config/publish: one smoke test each. Render: smoke only.
- Run from the repository root: `python3 -m unittest discover -s scripts/benchmark_plotting/testing`.

## Usage

Install dependencies, then run from the repository root:

```bash
python3 -m pip install -r scripts/benchmark_plotting/requirements.txt
python3 scripts/benchmark_plotting/plot.py timing                 # settings from config.yaml
python3 scripts/benchmark_plotting/plot.py timing --baseline DIR --comparison DIR
python3 scripts/benchmark_plotting/plot.py memory --runs DIR ... --plots timeline mean stacked
python3 scripts/benchmark_plotting/plot.py update-index           # rebuild index.html only
```

- `timing` compares two experiment directories containing `results.json` (`metadata.benchmark` with the run settings, and `queries`). Plots: `change_ci`, `rounds`, `metric_comparison`, `metric_relationships`, `duration_exceedance`, `cross_scale`. Metrics: `total_response_time`, `plan_duration`, `operator_work`.
- `memory` reads run directories with `memory_samples.csv`, `memory_summary.json` (`metadata.benchmark`, `metadata.memory`, `plans`) and `memtrack_events.csv`. An optional `plan_structure.json` (written by `run_query.py`: per plan file, item id → operator name and dependency item ids) fills `Plan.operators` (item id → `Operator`) by the plan's query; it stays `None` for runs without the file. Plots: `timeline` (rounds 1 and 2), `mean` (rounds 2..N), `stacked` (all rounds), `overview`, `cross_scale`. `overview` takes one run per execution mode and scale factor, `cross_scale` one merged and one non-merged run (`mat_merging.into_join`) per mode and scale factor; request them in separate calls when the run sets differ. `memory.cross_scale` in the YAML selects the operator kinds (`operators`: `OperatorName` names, e.g. `[MATERIALIZE, HASHJOIN, HASHJOIN_MAT]`, whose estimate curves are summed per plan; needs `plan_structure.json`; `null` = whole plan), the `metrics` (`peak`, `integral`, `average` of the estimate per plan and round) and the `views` (`relative`: merged vs non-merged median in %; `absolute`: merged − non-merged median in MiB or MiB·s; `spread`: (max − min) / median over the measured rounds, one matrix per run), with `limits` per view (`null` = from the data). Every metric is drawn in every view, one figure `cross_scale_<metric>_<view>.png` each.
- Flags override the YAML key of the same name: `--baseline`, `--comparison`, `--baseline-label`, `--comparison-label`, `--metrics`, `--queries`, `--plots`, `--min-ci-n`, `--output-dir` (timing); `--runs`, `--plots`, `--output-dir` (memory). Other keys (pagination, bootstrap, cross-scale settings) are set in the YAML; `--config FILE` selects another YAML. Paths in the YAML are relative to the YAML file.
- Output: one batch directory per run under `output_dir` (`benchmarking/plots/runtime` or `benchmarking/plots/memory`) containing the figures and `manifest.json`; `index.html` beside the batches lists them.
- Adding a plot: one prepare function, one render function, one row in the table in `plot.py`.
