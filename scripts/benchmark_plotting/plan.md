# Plotting refactor plan

Work plan only. Rules (structure, step responsibilities, code style, config, validation policy, notices, deliberate design decisions) live in the **"Maintenance guide" at the top of [README.md](README.md)**: read it first, then this file's section for your phase. Do not duplicate rules here.

## Goals
- Linear pipeline, one module per step, plain functions (no framework, no dataclass layer).
- Smaller code: drop fingerprints/tamper checks/double-loading, legacy formats, duplication.
- Figures visually unchanged (except the estimate line replacing the green one); current data format only.

## Pipeline (`plot.py`, subcommands: `timing`, `memory`, `update-index`)
```
config → discover → load → validate_loaded → prepare → validate_prepared → render → publish
```
- `update-index`: runs only the index step of `publish` (rescan manifests, rewrite `index.html`).

## File structure
Root = everything that is not a pipeline step, helper or test.
```
plot.py                  entry point, subcommands, plot-kind table
config.yaml              default config (replaces config.json, config_template.json, config_cross_scale.json)
requirements.txt         + PyYAML
README.md
plan.md
pipelinesteps/           one module per stage, called in order by plot.py
helpers/                 only what several steps share
testing/                 one test file per step/helper
```

### `pipelinesteps/`
| Module | Content |
|---|---|
| `config.py` | `parse_yaml(path)`, `parse_flags(argv)`, `merge(yaml, flags)` (flags override). YAML in, JSON out. |
| `discover.py` | resolve configured dirs/files → list of runs (baseline/comparison pair for timing; run dirs for memory). No auto-pairing. |
| `load.py` | read files → raw structures. No checks. Timing + memory loaders. |
| `validate.py` | `validate_loaded(...)`, `validate_prepared(...)`. Critical checks only (below). |
| `prepare_timing.py` | medians, deviations, bootstrap CI, exceedance counts, cross-scale ratios, pagination split. |
| `prepare_memory.py` | `memory_curves` (allocation + estimate, per operator and per plan), RSS trace, round/all-rounds/mean traces, overview metrics (retained, peak), cross-scale peak/integral/average and deviation matrices. |
| `render_timing.py`, `render_memory.py` | arrays → matplotlib figure. No computation. |
| `publish.py` | staging dir, save figures, `manifest.json`, atomic rename, simplified `index.html`. |

### `helpers/`
- Only what at least two steps share. Known candidates: `notices.py` (`warn`), `metrics.py` (`METRICS`), `natural_key`, `query_label`.

## Plot kinds (rows of the table in `plot.py`: `kind → (prepare, render)`)
- Timing: `change_ci`, `rounds`, `metric_comparison`, `metric_relationships`, `duration_exceedance`, `cross_scale`. Old `change` is dropped.
- Memory: `timeline` (measured rounds 1 and 2), `mean` (rounds 2..N, aligned), `stacked` (all rounds, one panel per line), `overview`, `cross_scale`. Lines/legend: **RSS**, **allocation** (old red/gross), **estimate** (replaces green/net).
- `change_ci` prepare: percent change of medians + percentile bootstrap of both sides (from `bootstrap.py`), CI only if both sides have ≥ `min_ci_n` (10, in `config.yaml`) observations.
- Pagination = `paginate(queries, size)` in `prepare_timing.py`; render gets one page.

## Old code → new location (every current feature must land somewhere)
Timing
| Old | New |
|---|---|
| `plot_benchmarks.read_config`, `cross_scale.read_cross_scale_config` | `config.py` |
| `plot_benchmarks.render_pair` | split over `plot.py` (kind loop), `discover`, `load`, `validate`, `prepare_timing`, `render_timing`, `publish` |
| `data.load_experiment`, `Experiment` | `load.py` |
| `data.check_comparison`, observation-count notices in `render_pair`, `cross_scale.prepare_cross_scale` checks | `validate.py` |
| `data.values`, `summarize`, `summarize_changes`, `duration_exceedance_counts` | `prepare_timing.py` |
| `bootstrap.bootstrap_median_change`, `summarize_bootstrap` | `prepare_timing.py` (no CSV output) |
| `plots.plot_panels` (`rounds`), `plot_change_ci`, `plot_metric_comparison`, `plot_metric_relationships`, `plot_duration_exceedance`, `plot_cross_scale`, captions | `render_timing.py` (computations inside them move to `prepare_timing.py`) |
| `plots.plot_change`, `format_delta` (only used by `change`) | dropped |
| `plot_benchmarks.output_batch`, `comparison_name/parent`, `write_manifest`, `cross_scale.write_cross_scale_manifest`/`render_cross_scale` | `publish.py` (simplified) / `plot.py` table |
| `index.py` (`compact_variant`, `flatten_metadata`, `configuration_metadata`, `annotate_records`, `batch_records`, `write_index`) | `publish.py` (simplified) |
| `input_fingerprints`, `rendering_*`, `*_rendering`, `index.verified_rendering`, `rendering_difference`, `canonical_json` | dropped |
| `generate_bootstrap.py` | dropped |

Memory
| Old (`plot_memory.py`) | New |
|---|---|
| `load_memory` | `load.py` + `validate.py` (adds `memtrack_events.csv`) |
| `measured_plans`, `step_sum`, `build_trace` | `prepare_memory.py` (`memory_curves` + trace assembly) |
| `round_trace`, `all_rounds_trace`, `mean_trace`, `memory_views` | `prepare_memory.py` (`timeline`, `stacked`, `mean`) |
| `render_memory` | `render_memory.py` |
| `plan_metrics`, `load_overview_run`, `render_overview`, `export_overview` | `overview` kind: `prepare_memory.py` / `render_memory.py` |
| `plan_cross_metrics`, `load_cross_scale_run`, `deviation_matrix`, `render_cross_scale`, `export_cross_scale` | `cross_scale` kind: `prepare_memory.py` / `render_memory.py` |
| `export_memory`, `fingerprints`, `batch_description`, `main` | `plot.py` + `publish.py` |

Not touched, kept as they are: `memory_plot_plan.md`, `memory_plotting_understanding.md` (personal notes).

## Validation checks (policy: see README)
`validate_loaded`:
- files exist, parse, required fields present; current format only
- baseline/comparison settings compatible; same query set; no duplicate scale factors
- memory: samples ordered and non-empty; `memtrack_events.csv` present → else error; dropped events (kind 4) → notice

`validate_prepared`:
- observation count vs expected rounds → notice
- zero/missing baseline median → notice
- fewer than `min_ci_n` observations → notice (CI omitted)
- at least two rounds for mean view → skip with notice
- memory: measured plan without a curve (no memtrack events) → notice

## Publish
- Stage dir → figures saved into it → manifest (inputs w/ paths, config, notices, figures, timestamp) → atomic rename.
- Index: scan manifests, write `index.html` (name, time, kind, config summary, links). No verification logic.

## Estimate line (replaces green/net)
- One function `memory_curves(events, plan_ids)` computes allocation (old red) and estimate together. The allocation route is copied from `experiments/utils/memtrack.py:derive` (gross), not imported (plotting stays independent of `experiments/`), without thinning and per-operator scalars. The estimate is plotting's own model, not derive's net route.
- Estimate = step part + one ramp per output buffer, added up:
  - Ramp: a buffer counts 0 at its alloc, grows on a straight line to its final size, then holds that size until its free.
    - Shrunk buffer: from (alloc time, 0) to (shrink time, allocated size + shrink delta).
    - Never-shrunk buffer: from (alloc time, 0) to (operator `end_ns`, allocated size). Its final size is known when the operator ends; a buffer that keeps its size records no shrink (the tracker logs a shrink only if `newBytes < bytes`). 3220 of 4320 buffers in the sf-100 sequential run of 2026-11-24.
    - No time span (end ≤ alloc time): the buffer becomes a step at its alloc time.
  - Step part: temporaries (absolute levels), frees, and shrinks whose alloc is not in the log, as in the allocation route (`level_steps`).
  - A shrink is matched to its alloc by `alloc_id` within the same `(plan, item)`: the tracker books a shrink only against the running operator's own buffers, after their alloc.
- `estimate_curve(step_t, step_levels, ramps)` builds one curve from both parts:
  - Corners: every step time and every ramp start and end. Between corners the sum is linear, so the corner points describe the curve exactly.
  - Every ramp adds its own share at every corner (`np.interp`), so no buffer is pinned to another buffer's corner.
  - A step time gets two points, the level just before and the level after, so jumps are vertical and add no area.
- Per operator: that operator's step part and ramps. Per plan: step part = `plan_timeline` over the operators' step parts (absolute levels must be summed, not concatenated), ramps = all ramps of the plan, one `estimate_curve` call. The plan curve is not built from the operator curves.
- A ramp ends at the shrink or operator end, never at the free: free events carry no buffer id (`buf` = 0 for all frees), so a free is a step of its own.
- `buf` is renamed to `alloc_id` on load (one id per event); the CSV header stays `buf` (collector unchanged).
- Returned: `{'operators': {(plan, item): {'t', 'allocation', 'estimate_t', 'estimate', 'start_ns', 'end_ns', 'retained'}}, 'plans': {plan: {'t', 'allocation', 'estimate_t', 'estimate'}}}`, bytes. Estimate times are integer ns in their own array (≈1.3e16, beyond float's exact integer range). `start_ns`/`end_ns` = first/last temp snapshot of the operator (as in `derive`); they feed the lane segments, `retained` and the never-shrunk ramps.
- Why the model changed in phase 3: the first version moved each alloc to its shrink time and joined all plan points with straight lines. On sf-100 that had three defects:
  - Pinning: a hash join shrinks its two result buffers 23–45 ns apart. The second buffer's line started at the first one's shrink point, so half of each join output appeared as a vertical jump.
  - Never-shrunk outputs (e.g. 2 × 4578 MiB join results in q2) stayed jumps at their alloc, while RSS climbs over about 15 s.
  - Frees and temporaries turned into slopes.
  - With the ramp model, mean |estimate − RSS| over the measured rounds dropped from 1793 to 1189 MiB (sequential) and from 6550 to 1441 MiB (concurrent).
- Overview metrics (old `plan_metrics` read summary scalars): `retained` = sum over a plan's operators of their output level at the operator's `end_ns` (old `retained_bytes`); `peak` = max of the plan's allocation curve. Both computed from `memory_curves`. Small numeric differences to the old values are fine (the old peak came from the thinned summary timeline); the logic (retained = outputs at operator end, peak = max of plan allocation) must stay the same. Mention the differences in the phase 2 report.
- Rendering: allocation as steps (unchanged red line); estimate as its points connected with straight lines (plain `plot`, no `steps-post`), evaluated on the RSS sample grid with `np.interp` (at a doubled time it returns the after value).
- Metrics: peak = max of the estimate points (before values included). Integral/average over the plan window: trapezoid rule over the curve's own points inside the window (edges inclusive) plus `np.interp` values at both window edges; exact for this piecewise-linear curve. Never re-interpolate at the curve's own times: `np.interp` returns the after value for both points of a jump and spreads the jump over the previous interval.
- Feeds `timeline`/`mean`/`stacked` and cross-scale peak/integral/average (instead of `timeline_net`).
- Per-operator curves are not saved: recomputed from the CSV in well under a second; the CSV stays the single source of truth.
- Input (verified): `memtrack_events.csv` next to `memory_summary.json`, written by `experiments/utils/memory.py:255` from the binary log. Columns `t_ns,plan,item,value,kind,buf`; kind 0 alloc, 1 shrink, 2 free, 3 temp level (absolute), 4 dropped. Values: alloc = +bytes (worst case), shrink = negative delta (final − allocated), free = negative delta, temp = absolute level per `(plan, item)`.
- Plan id → query/round/warmup and plan windows still come from `memory_summary.json`.
- Collector and tracker stay unchanged. Runs without `memtrack_events.csv` are unsupported.
- No thinning: ~15k events per 10-round session; stride thinning (`plan_timeline`, 2000 points) can skip the true peak. Summary `timeline`/`timeline_net` no longer used by plotting.

## Migration order (4 phases)
Effort levels: low, medium, high, extra high (max is not used: it overthinks). Escalate one level, or switch model, only when a phase fails twice at the current setting.

### Phase 1: baseline, shared infrastructure, timing track
- Read first: README maintenance guide; sections Pipeline, File structure, Plot kinds, Old→new (timing), Validation checks, Publish.
- Baseline first: run tests; render reference PNGs (timing and memory, all plot kinds) from the current code into a directory outside the repo (e.g. `/tmp/plot_reference`) for visual diffs in later phases.
- `notices.py`, `config.py` (YAML + flags), `publish.py` (+ simplified index, `update-index`).
- Timing track through the pipeline (`load`, `validate`, `prepare_timing` incl. `change_ci` bootstrap, `render_timing`).
- Model: Sonnet, medium. Mostly moving code to a clear spec; checked by tests and reference PNGs.

### Phase 2: memory track, parity with today
- Read first: README maintenance guide; sections Plot kinds, Old→new (memory), Estimate line (input format and `memory_curves` structure; implement allocation only), Validation checks.
- `load`/`validate` for memory from `memtrack_events.csv`; `memory_curves` produces allocation, reproducing today's red line; RSS trace, round/all-rounds/mean traces, overview metrics, cross-scale deviation matrices; `render_memory`.
- Cross-scale metrics temporarily use allocation until the estimate exists (decide on the spot, note it in the report).
- Model: Sonnet, medium (high if parity with the reference PNGs does not come out on the first pass).

### Phase 3: estimate
- Read first: README maintenance guide; section Estimate line in full.
- Add the estimate to `memory_curves` (step part + one ramp per buffer, see Estimate line; trapezoid integrals on the curve's own points); wire into `timeline`/`mean`/`stacked`/cross-scale metrics.
- Hand-checked unit tests with tiny event lists: one buffer with shrink and free, two overlapping operators, a temporary released when a ramp ends, an alloc without shrink (ramps to operator end), two buffers shrunk at different times (no pinning), a window that cuts a ramp and ends on a jump.
- Model: Opus, high. Extra high only if high fails twice. The only step where correctness depends on reasoning, not copying. Read the result yourself.

### Phase 4: cleanup and review
- Read first: README maintenance guide; sections Old→new and Pipeline.
- Delete old modules, rewrite remaining tests per step into `testing/` (scope: README "Tests"), replace README's pre-refactor documentation (keep and update its maintenance guide), add PyYAML to `requirements.txt`. Keep every existing `.md` file except the README's pre-refactor part.
- Final review of the whole diff against the README maintenance guide (style, step responsibilities, no removed machinery reintroduced), tests green, figures compared to the reference.
- Reference comparison: delete `plot_memory.py` and the old tests only after it. The reference's green line is the old net line, so only RSS, allocation and the plan bars are comparable; the estimate differs by design.
- Model: Opus, high for the review; the deletion/docs part works at Sonnet, medium.

### Reporting protocol
Each phase runs in a fresh chat. Start prompt: "Implement phase N of scripts/benchmark_plotting/plan.md; read the README maintenance guide first." The previous phase's report is the only handover (paste it, or save it as `files/phase_N_report.md` in the session folder, not in the repo).

After each phase the agent stops and reports, without starting the next one, so the model/effort can be switched:
- done: what was implemented, files added/removed;
- verification: tests and figure comparison results, with failures stated;
- deviations: anything that differs from this plan, and why;
- open points or risks for the next phase;
- recommended model and effort for the next phase.

### General rules for all phases
- Small steps, each ending in a verified state; refactoring and behaviour changes are not mixed.
- Verify with tests and visual diffs, not with the agent's own claim.
- Stuck or plan wrong: stop and revise the plan instead of patching around it.

