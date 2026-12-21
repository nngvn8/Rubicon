# Plan: uniform memory cross-scale plot

Scope: the memory `cross_scale` plot only (config, validate, prepare, render). Overview and timing stay unchanged.

## Problem
- The config packs metric and comparison into one string (`integral`, `integral_diff`, `integral_spread`); validate,
  prepare and render each strip the suffixes again.
- Storage is mixed: median and `_spread` are precomputed, `_diff` is computed when the figure is built, so each
  branch looks up a different name.
- Three matrix functions with different inputs (`deviation_matrix`, `difference_matrix`, `value_matrix`).
- Colour limits from three sources (`color_limits`, `spread_limits`, computed for `_diff`).
- Render branches on the suffix for colormap, scale, text format, labels and title.
- Deep `setdefault` nesting `mode → merged → scale → query → statistic`, plus a separate `rounds` dict.
- Matrices are filled by nested loops with `.get(..., {})` chains for missing data.

## Target: metric × view, one path for every figure
Every figure is one metric (`peak`, `integral`, `average`) shown in one view (`relative`, `absolute`, `spread`).

### Config
```yaml
cross_scale:
  operators: [MATERIALIZE, HASHJOIN, HASHJOIN_MAT]   # null = whole plan
  metrics: [peak, integral, average]
  views: [relative, absolute, spread]
  limits: {relative: [-20, 20], absolute: null, spread: [0, 50]}   # null = from the data
```
Replaces suffixed metric names, `color_limits` and `spread_limits`. Existing YAMLs are migrated, not supported.

### Figure list (interface)
One function turns the config into the list of `(metric, view)` pairs; prepare and validate only iterate over that
list (`for metric, view in cross_scale_figures(...)`). Changing how figures are specified (e.g. an explicit list of
pairs) changes only this function.
```python
def cross_scale_figures(cross_scale_settings: dict) -> list[tuple[str, str]]:
    # (metric, view) of every figure: the cross product of the configured metrics and views.
    return [(metric, view) for metric in cross_scale_settings["metrics"] for view in cross_scale_settings["views"]]
```

### Prepare (pandas)
1. Store only per-round values in one long table `metrics_per_round`, one row per value:

   | mode | merged | scale | query | metric | round | value |
   |---|---|---|---|---|---|---|
   | sequential | False | 50 | q1-1_1.pb | integral | 1 | 11412.3 |

   `plan_cross_metrics(run, operator_kinds)` returns these rows for one run; `prepare_cross_scale` concatenates all
   runs. Removes `plan_cross_metrics_statistics`, the nesting and `rounds`; n = number of rows of a cell's run.
2. One table of views, like the plot-kind table in `plot.py`:
   ```python
   # view -> (cell_func, compares merged with non-merged)
   CROSS_VIEWS = {
       "relative": (relative_change, True),   # 100 * (median(merged) / median(non_merged) - 1)
       "absolute": (absolute_change, True),   # median(merged) - median(non_merged)
       "spread": (round_spread, False),       # 100 * (max - min) / median of one run
   }
   ```
   A `cell_func` takes the rows of one cell (a DataFrame of the panel's runs, all rounds) and returns one number;
   it splits merged and non-merged with boolean masks on the `merged` column. Named functions, no lambdas.
3. One `view_matrix` replaces the three matrix functions. Panels are lists of `(mode, merged)` pairs: comparison
   views `[(mode, False), (mode, True)]` per mode; spread `[(mode, merged)]` per mode and merged/non-merged.
   ```python
   def view_matrix(metrics_per_round: pd.DataFrame, panel_runs: list[tuple[str, bool]], metric: str, cell_func,
                   queries: list[str], scale_factors: list[int]) -> pd.DataFrame:
       # Rows of the panel's runs and this metric; df[boolean Series] keeps the rows where it is True,
       # apply(tuple, axis=1) builds one (mode, merged) tuple per row.
       in_panel = metrics_per_round[["mode", "merged"]].apply(tuple, axis=1).isin(panel_runs)
       panel_rows = metrics_per_round[in_panel & (metrics_per_round["metric"] == metric)]

       # groupby + apply: one cell_func call per (query, scale) group -> Series indexed by (query, scale);
       # unstack("scale"): moves the scale index level into the columns;
       # reindex: fixes row/column order, missing combinations become NaN.
       cells = panel_rows.groupby(["query", "scale"]).apply(cell_func)
       return cells.unstack("scale").reindex(index=queries, columns=scale_factors)
   ```
   | Parameter | Content | Use |
   |---|---|---|
   | `metrics_per_round` | long table of all runs (step 1) | source of every cell |
   | `panel_runs` | the panel's runs as `(mode, merged)` pairs | selects the rows of the panel |
   | `metric` | `peak`, `integral` or `average` | selects the rows of the metric |
   | `cell_func` | the view's function | turns one cell's rows into one number |
   | `queries` | union over all runs, natural order | rows; same in every panel, so rows align |
   | `scale_factors` | sorted scale factors of the panel's mode | columns |
4. Limits always come from prepare: `limits[view]`, or symmetric/positive from the data when `null`.
5. Figure data carries `metric`, `view`, `panels`, `queries`, `limits`, `operator_kinds`; file name
   `cross_scale_<metric>_<view>.png`.

### Render
One table keyed by view: colormap, norm (diverging / symmetric log / sequential), value format, colour-bar label,
title line, colour-bar extension. Unit from `CROSS_UNITS[metric]`. No string parsing, no `if spread / elif difference`.

### Validate
`metrics` ⊆ `CROSS_METRICS`, `views` ⊆ `CROSS_VIEWS`, `limits` keys known, operator names known; selected operators
need `plan_structure.json`; spread with fewer than two rounds → notice.

### Naming (from the review)
`figure_metric`/`key` → `metric` + `view`; `memory`/`memory_conf` → `memory_settings`; `settings` →
`cross_scale_settings`; `operators` (selection) → `operator_kinds`; `runs`/`scales` in matrix helpers →
`metrics_per_round` (long table); `spread`/`difference` (bools) → gone via the view table; `strong` → `dark_cell`;
`label`/`heading` → `colorbar_label`/`figure_title`; `keys` → `operator_keys`.

### Comments on pandas calls
Every non-trivial pandas call gets a very short comment on how the call works, not only what it is used for, e.g.
`# groupby + apply: one cell_func call per (query, scale) group -> Series indexed by (query, scale)`,
`# unstack("scale"): moves the scale index level into the columns`,
`# reindex: fixes row/column order, missing combinations become NaN`,
`# df[boolean Series]: keeps the rows where the Series is True`.

## Steps
1. Config: new keys in `config.yaml`, docstring in `config.py`; migrate session YAMLs.
2. Prepare: `cross_scale_figures`, long table `metrics_per_round`, cell functions, `CROSS_VIEWS`, `view_matrix`, limits.
3. Render: view table, drop suffix branches.
4. Validate: new checks, drop suffix parsing.
5. README: `memory.cross_scale` description.
6. Tests: one prepare test per cell function (hand-checked numbers on a tiny DataFrame), `view_matrix` with a
   missing cell,
   one validate test per check, render smoke per view.
7. Verify: whole-plan `relative` figures bit-identical to the current `peak`/`integral`/`average`; regenerate
   both scopes and compare with the current batches.

## Result
New view = one cell function + one row in `CROSS_VIEWS` + one row in the render table.
