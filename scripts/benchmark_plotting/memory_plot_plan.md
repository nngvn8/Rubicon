# Memory plotting: plan

All changes are in [plot_memory.py](plot_memory.py), plus its test and docs.

## Result

One figure type, two panels, written as four variants into `<batch>/memory/`:

| File | Content |
|---|---|
| `round_1.png` | measured round 1 |
| `round_2.png` | measured round 2 |
| `mean_rounds_2-N.png` | mean of rounds 2..N (1-indexed, N = last measured round) |
| `all_rounds.png` | all rounds sequentially (what `memory.png` shows today) |

- **Top panel:** CU RSS above session baseline and tracked requested capacity (from `tracking_timeline`), both in MiB.
- **Bottom panel:** the existing lanes chart (plans per query, operator segments), unchanged.
- **Removed:** `tracking_queries.png`, `tracking_operators.png`, `tracking_timeline.png`, `memory.png`, and every page-fault value, including the `touched` metric in the overview.
- Round numbers are the `round` field of measured plans, so warmup rounds are never counted.

## Data used

Two files per benchmark session, both loaded by the existing `load_memory`. Nothing new is read.

| File | Fields used | Used for |
|---|---|---|
| `memory_samples.csv` | `timestamp_ns`, `rss_bytes` | RSS curve (one row about every 20 ms) |
| `memory_summary.json` | `plans` (`plan_id`, `query`, `round`, `warmup`, `start_ns`, `end_ns`) | plan bars, round membership, anchors |
| | `operator_tracking.operators` (`plan_id`, `query`, `start_ns`, `end_ns`) | black operator segments |
| | `operator_tracking.plans[].timeline` (`[[t_ns, bytes], ...]`) | tracked requested capacity |
| | `metadata` (`baseline_bytes`, `max_gap_ms`, `benchmark.execution_mode`) | baseline, gap breaks, titles |

All times are absolute `CLOCK_MONOTONIC` nanoseconds. `build_trace` subtracts the start of the view and converts to seconds.

## Averaging (discussion, c)

Rounds are not equally long (230 to 245 s in the sf-50 run), so averaging by time since round start would blur later queries. Proposed method, piecewise-linear time warp:

1. Per round, take anchors: the first sample time, every plan start and end (sorted), the last sample time. All in seconds since that round's start. All rounds must have the same number of anchors, otherwise the mean is undefined (checked in code).
2. Average each anchor position over rounds 2..N. This gives the common time axis ("mean anchors").
3. Map each round's sample times onto that axis with `np.interp(t, anchors_round, anchors_mean)`.
4. Resample RSS and tracked capacity on a 20 ms grid (the sampling interval) and average. Draw min to max as a band.
5. The lanes use the mean plan start and end. Operator segments are omitted in this variant.

In concurrent mode plan order is not stable across rounds, so use only the round boundaries as anchors (the same code with fewer anchors).

Alternative: plain offset from round start, cut at the shortest round. It is simpler but misaligns queries by up to about 15 s towards the end.

### What `np.interp(t, anchors_round, anchors_mean)` does

- `t`: NumPy array with the sample times of one round, in seconds since the round start (`trace['t']`, about 12,000 values).
- `anchors_round`: list of that round's anchor times, increasing (about 28 values: 13 plans x 2 edges + 2 ends). In the code it is `own`.
- `anchors_mean`: list of the same length, the mean of each anchor over all rounds. The same for every round.
- Returns an array of the same length as `t` with the warped times. For each `t[i]` it finds the two neighbouring round anchors `a[k] <= t[i] <= a[k+1]` and applies the straight line through the points `(a[k], m[k])` and `(a[k+1], m[k+1])`, where `m` are the mean anchors: `warped = m[k] + (t[i] - a[k]) / (a[k+1] - a[k]) * (m[k+1] - m[k])`.
- Example: in round 5, plan q1-1 ends at 6.3 s, the mean end is 6.0 s. Sample `t = 6.3` maps to 6.0. The sample at 3.15 s, halfway through that plan's first segment, maps to 3.0 s. Every plan boundary of every round lands on the same x, and the samples in between are stretched or squeezed evenly.
- Values outside `[anchors_round[0], anchors_round[-1]]` are clamped to the end values. This cannot occur here, since the first and last anchors are the first and last sample.
- The second call, `np.interp(axis, warped, trace['rss'])`, uses the same function the other way round: `warped` (increasing, so valid) is the x of the RSS samples, and it reads the RSS value at each point of the uniform `axis`. Now all rounds share one x axis and can be averaged point by point.

## Code removed completely

1. Everything that produced the three tracking figures or read page faults and requested bytes.
2. The old `render_memory`, which takes `(samples, summary)` and is replaced by a trace-based version.
3. `sys` was only needed by `operator_names`.

```python
def operator_names(summary: dict) -> dict: ...         # only used by tracking_operators
def native_operators(summary: dict) -> dict: ...       # only carried the removed per-operator scalars
def render_tracking_timeline(samples, summary, round_number=None): ...
def render_tracking_queries(samples, summary): ...
def render_tracking_operators(samples, summary, top=15): ...
def render_memory(samples, summary): ...               # replaced by the new one below

TRACKING_FIGURES = (('tracking_timeline.png', render_tracking_timeline),
                    ('tracking_queries.png', render_tracking_queries),
                    ('tracking_operators.png', render_tracking_operators))

import sys   # no longer used
```

In `METRICS` the entry `('touched', 'Touched (page faults x 4 KiB, includes temporaries)', 'C0')` is removed. In `plan_metrics` the `touched` dict, its loop over `native` and `per_query[...]['touched']` are removed.

## New and changed code

### `plan_metrics` (changed)

1. Sum `retained_bytes` of all operators per plan (footprint).
2. Take the peak of each plan's tracked-capacity timeline.
3. Per query, take the median over measured rounds. The `touched` (page fault) value is gone.

```python
def plan_metrics(summary: dict) -> dict:
    """Median over the measured rounds of footprint and peak capacity, per query (MiB)."""
    tracking = summary['operator_tracking']
    plans = measured_plans(summary)
    peak = {t['plan_id']: max((p[1] for p in t['timeline']), default=0) for t in tracking['plans']}
    retained = defaultdict(float)
    for o in tracking['operators']:
        retained[o['plan_id']] += o['retained_bytes']
    per_query = defaultdict(lambda: defaultdict(list))
    for plan_id, w in plans.items():
        if plan_id in peak:
            per_query[w['query']]['retained'].append(retained[plan_id] / MIB)
            per_query[w['query']]['peak'].append(peak[plan_id] / MIB)
    return {query: {key: statistics.median(values) for key, values in metrics.items()}
            for query, metrics in per_query.items()}
```

### `METRICS` and `render_overview` (changed)

1. `METRICS` keeps two entries.
2. The two panels that offset three dots per query now spread two dots with `np.linspace`.

```python
METRICS = (('retained', 'Footprint (sum of retained output bytes)', 'C2'),
           ('peak', 'Peak requested capacity (upper bound)', 'C3'))

# in render_overview, replacing both zip((-0.2, 0, 0.2), METRICS) loops:
offsets = np.linspace(-0.15, 0.15, len(METRICS))
for offset, (key, label, color) in zip(offsets, METRICS):
    ...
```

### `build_trace` (new)

1. Subtract the baseline from the RSS samples and keep those inside `[start - pad, end + pad]`.
2. Evaluate the sum of the plans' tracked-capacity step functions at exactly those sample times (`step_sum`).
3. Convert plan windows and operator intervals to seconds since `start_ns`.
4. Return everything as one plain dict, the only input of the renderer.

```python
GRID_S = 0.02  # RSS sampling interval

def build_trace(samples: list[dict], summary: dict, plans: dict, start_ns: int, end_ns: int,
                pad_ns: int = int(0.5e9)) -> dict:
    """RSS above baseline and tracked capacity on the sample times of [start_ns - pad, end_ns + pad]."""
    baseline = summary['metadata'].get('baseline_bytes') or samples[0]['rss_bytes']
    times = np.array([s['timestamp_ns'] for s in samples])
    rss = np.array([s['rss_bytes'] for s in samples], dtype=float)
    keep = (times >= start_ns - pad_ns) & (times <= end_ns + pad_ns)
    grid = times[keep]
    timelines = [t['timeline'] for t in summary.get('operator_tracking', {}).get('plans', [])
                 if t['plan_id'] in plans and t['timeline']]
    seconds = lambda ns: (ns - start_ns) / 1e9
    return {'t': seconds(grid), 'rss': (rss[keep] - baseline) / MIB,
            'tracked': step_sum(timelines, grid) / MIB if timelines else None,
            'plans': [(w['query'], seconds(w['start_ns']), seconds(w['end_ns']), w['warmup'])
                      for w in plans.values()],
            'operators': [(o['query'], seconds(o['start_ns']), seconds(o['end_ns']))
                          for o in summary['operators'] if o['plan_id'] in plans]}
```

### `round_trace` and `all_rounds_trace` (new)

1. `round_trace` selects the measured plans of one round and uses their first start and last end as the window.
2. `all_rounds_trace` uses every plan window (warmup included, drawn faded) and the whole sample range, without padding.

```python
def round_trace(samples, summary, round_number: int) -> dict:
    plans = {pid: w for pid, w in measured_plans(summary).items() if w['round'] == round_number}
    if not plans:
        raise ValueError(f'no measured plans in round {round_number}')
    return build_trace(samples, summary, plans, min(w['start_ns'] for w in plans.values()),
                       max(w['end_ns'] for w in plans.values()))


def all_rounds_trace(samples, summary) -> dict:
    plans = {w['plan_id']: w for w in summary['plans'] if 'end_ns' in w}
    return build_trace(samples, summary, plans, samples[0]['timestamp_ns'], samples[-1]['timestamp_ns'], 0)
```

### `mean_trace` (new)

1. Build one `round_trace` per round in `first_round..N`.
2. Per round, build the anchor list (first sample, sorted plan starts/ends, last sample). Require equal length across rounds.
3. Average the anchors position-wise to get `mean_anchors`.
4. Warp each round's sample times with `np.interp(t, own_anchors, mean_anchors)` and resample RSS and tracked capacity onto a uniform 20 ms axis.
5. Average over rounds, keep min and max of RSS as a band, and build plan bars from the mean anchors.

```python
def mean_trace(samples, summary, first_round: int = 2) -> dict:
    """Mean over rounds first_round..N after warping every round onto the mean plan boundaries."""
    plans = measured_plans(summary)
    rounds = sorted({w['round'] for w in plans.values() if w['round'] >= first_round})
    if not rounds:
        raise ValueError(f'no measured rounds from round {first_round}')
    sequential = summary['metadata'].get('benchmark', {}).get('execution_mode') == 'sequential'
    traces, anchors = [], []
    for number in rounds:
        trace = round_trace(samples, summary, number)
        edges = sorted(t for _, s, e, _ in trace['plans'] for t in (s, e)) if sequential else []
        anchors.append([trace['t'][0], *edges, trace['t'][-1]])
        traces.append(trace)
    if len({len(a) for a in anchors}) != 1:
        raise ValueError('rounds have different numbers of plans; cannot align them')
    mean_anchors = np.mean(anchors, axis=0)
    axis = np.arange(mean_anchors[0], mean_anchors[-1], GRID_S)
    rss, tracked = [], []
    for trace, own in zip(traces, anchors):
        warped = np.interp(trace['t'], own, mean_anchors)
        rss.append(np.interp(axis, warped, trace['rss']))
        if trace['tracked'] is not None:
            tracked.append(np.interp(axis, warped, trace['tracked']))
    rss = np.array(rss)
    # Plan bars of the mean view: mean start/end per query, from the mean anchors.
    queries = [q for q, *_ in sorted(traces[0]['plans'], key=lambda p: p[1])] if sequential else []
    edges = mean_anchors[1:-1].reshape(-1, 2) if sequential else np.empty((0, 2))
    return {'t': axis, 'rss': rss.mean(axis=0), 'rss_band': (rss.min(axis=0), rss.max(axis=0)),
            'tracked': np.mean(tracked, axis=0) if tracked else None,
            'plans': [(q, s, e, False) for q, (s, e) in zip(queries, edges)], 'operators': []}
```

Plans are sorted by start so that they pair up with the sorted anchors. This relies on plans not overlapping, which holds in sequential mode only.

### `render_memory` (new, replaces the old one)

1. Top panel: RSS curve (broken at sampling gaps), optional min-max band, tracked capacity as a step line.
2. Bottom panel: unchanged lanes chart, one lane per query, plan bars and operator segments.
3. Close the figure on error, as the current code does.

```python
def render_memory(trace: dict, title: str, max_gap_s: float = 0.1):
    """Top: RSS above baseline and tracked capacity. Bottom: plans per query (lanes chart)."""
    queries = list(dict.fromkeys(q for q, *_ in trace['plans']))
    lane_by_query = {q: i for i, q in enumerate(queries)}
    fig, (top, lanes) = plt.subplots(2, 1, sharex=True, figsize=(14, 7),
                                     gridspec_kw={'height_ratios': [2, 1]})
    try:
        t, rss, tracked = trace['t'], trace['rss'], trace['tracked']
        # Break the curves where the sampling had a gap, as before.
        cut = np.where(np.diff(t) > max_gap_s)[0] + 1
        with_gaps = lambda a: np.insert(a, cut, np.nan)
        top.plot(with_gaps(t), with_gaps(rss), color='C0', linewidth=0.8, label='CU RSS above session baseline')
        if 'rss_band' in trace:
            top.fill_between(t, *trace['rss_band'], color='C0', alpha=0.15, label='RSS min to max over rounds')
        if tracked is not None:
            top.step(t, tracked, where='post', color='C3', linewidth=0.8,
                     label='Tracked requested capacity (outputs + temporaries, all plans)')
        top.set(ylabel='MiB', title=title)
        top.legend(loc='upper left')
        for query, start, end, warmup in trace['plans']:
            lane = lane_by_query[query]
            lanes.broken_barh([(start, end - start)], (lane - 0.35, 0.7),
                              facecolors=f'C{lane % 10}', alpha=0.3 if warmup else 0.7)
        for query, start, end in trace['operators']:
            if query in lane_by_query:
                lanes.plot([start, end], [lane_by_query[query]] * 2, color='black', linewidth=0.6, alpha=0.5)
        lanes.set_yticks(range(len(queries)), queries, fontsize=7)
        lanes.set(xlabel='Seconds', title='Plans by query; black segments: clock-aligned operators')
        if not trace['plans']:
            lanes.text(0.5, 0.5, 'No completed plan intervals', transform=lanes.transAxes, ha='center')
        fig.tight_layout()
        return fig
    except Exception:
        plt.close(fig)
        raise
```

### `memory_views` (new) and `export_memory` (changed part)

1. `memory_views` names the four versions and defers building each trace (lambda), so a missing round only skips that file.
2. `export_memory` creates the `memory/` folder, renders each view and records the files in the manifest.

```python
def memory_views(samples, summary) -> dict:
    """File name -> (trace builder, title) for the four chart versions."""
    mode = summary['metadata'].get('benchmark', {}).get('execution_mode', '')
    last = max((w['round'] for w in measured_plans(summary).values()), default=0)
    return {
        'round_1.png': (lambda: round_trace(samples, summary, 1), f'Measured round 1 ({mode})'),
        'round_2.png': (lambda: round_trace(samples, summary, 2), f'Measured round 2 ({mode})'),
        f'mean_rounds_2-{last}.png': (lambda: mean_trace(samples, summary, 2),
                                     f'Mean of measured rounds 2..{last} ({mode}), aligned on plan boundaries'),
        'all_rounds.png': (lambda: all_rounds_trace(samples, summary), f'All rounds ({mode})'),
    }


# inside export_memory, replacing the memory.png / TRACKING_FIGURES block:
folder = staging / 'memory'
folder.mkdir()
figures = []
for name, (build, title) in memory_views(samples, summary).items():
    try:
        figure = render_memory(build(), title, summary['metadata'].get('max_gap_ms', float('inf')) / 1e3)
    except ValueError as error:  # e.g. fewer than two rounds: skip this version only
        print(f'Skipping {name}: {error}')
        continue
    try:
        figure.savefig(folder / name, dpi=160)
        figures.append(f'memory/{name}')
    finally:
        plt.close(figure)
```

`main()` prints `output / "memory"` instead of `output / "memory.png"`.

## Tests and docs

- [tests/test_memory.py](tests/test_memory.py): adapt the three `render_memory` tests to the trace API (they assert RSS `[8, 12, 8]`, which becomes baseline-relative). Add one test that `mean_trace` of two rounds of different length maps plan boundaries to the same x positions.
- Update `memory.png` mentions in [README.md](README.md) (line 90) and [../../ram_measurement.md](../../ram_measurement.md) (line 31).
- Verify by rendering `benchmarking/data/materialize_into_join=true/sequential/2026-11-16T23-33-25Z_sf-50_runs-20_workers-48` and checking that the four PNGs look right.
