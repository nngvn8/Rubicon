"""Memory computation: curves from memtrack events, traces, overview and cross-scale metrics.

Pure functions: loaded tables in, arrays out. Event values are bytes; figure data is in MiB.
"""
import statistics
from dataclasses import replace

import numpy as np
import pandas as pd

from helpers.metrics import cross_scale_figures
from helpers.naming import natural_key
from helpers.structures import Curve, MemoryRun, OperatorKey, OperatorName, OperatorSegment, Plan, PlanBar, Trace

ALLOC, SHRINK, FREE, TEMP, DROPPED = 0, 1, 2, 3, 4
MIB = 1024 ** 2
GRID_S = 0.02  # RSS sampling interval
CROSS_COLUMNS = ["mode", "merged", "scale", "query", "metric", "round", "value"]  # per-round cross-scale table


def level_steps(deltas: list[tuple], temps: list[tuple]) -> list[tuple]:
    # (time, outputs + temporaries, outputs only) of one operator after each event.
    times = sorted({t for t, _ in deltas} | {t for t, _ in temps})
    outputs = temporaries = i = j = 0
    steps = []
    for t in times:
        # Output events are deltas: add every event up to t.
        while i < len(deltas) and deltas[i][0] <= t:
            outputs += deltas[i][1]
            i += 1

        # Temp events are absolute levels: the latest one up to t replaces the previous.
        while j < len(temps) and temps[j][0] <= t:
            temporaries = temps[j][1]
            j += 1
        steps.append((t, outputs + temporaries, outputs))
    return steps


def plan_timeline(steps_per_operator: list[list[tuple]]) -> tuple[np.ndarray, np.ndarray]:
    # Turn each operator's levels back into changes, so the operators of a plan can be summed on one time axis.
    changes = []
    for steps in steps_per_operator:
        previous = 0
        for t, total, _ in steps:
            changes.append((t, total - previous))
            previous = total

    # All changes sorted by time, cumulative sum.
    changes.sort()
    times = np.array([change[0] for change in changes])
    levels = np.cumsum([change[1] for change in changes], dtype=float)

    # Several operators can change at the same nanosecond: keep only the level after all of them.
    last = np.append(times[1:] != times[:-1], True)
    return times[last], levels[last]


def memory_curves(events: pd.DataFrame, plan_ids: list[int]) -> tuple[dict[OperatorKey, Curve], dict[int, Curve]]:
    # Events of the selected plans; dropped events carry no operator.
    dropped = bool((events["kind"] == DROPPED).any())
    selected = events[events["plan"].isin(plan_ids) & (events["kind"] != DROPPED)]
    rows = list(zip(selected["t_ns"].tolist(), selected["plan"].tolist(), selected["item"].tolist(),
                    selected["value"].tolist(), selected["kind"].tolist(), selected["alloc_id"].tolist()))

    # Per (plan, item): output deltas for allocation and estimate, and absolute temporary levels.
    owners = {}
    for t, plan, item, value, kind, alloc_id in rows:
        owner = owners.setdefault((plan, item), {"allocation": [], "temps": [], "ramps": {}, "steps": []})
        if kind == TEMP:
            owner["temps"].append((t, value))
            continue
        owner["allocation"].append((t, value))

        # Estimate: an alloc opens a ramp (start, end, final size), its shrink sets end and final size; the rest are steps.
        if kind == ALLOC:
            owner["ramps"][alloc_id] = (t, None, value)
        elif kind == SHRINK and alloc_id in owner["ramps"]:
            start, _, allocated = owner["ramps"][alloc_id]
            owner["ramps"][alloc_id] = (start, t, allocated + value)
        else:
            owner["steps"].append((t, value))

    # Step functions and ramps per operator; their points are later summed per plan.
    operator_curves, plan_operators, alloc_steps, plan_steps, plan_ramps = {}, {}, {}, {}, {}
    for (plan, item), owner in owners.items():
        if not owner["temps"]:
            if dropped:
                continue  # the operator's start and end snapshots were among the dropped events
            raise ValueError(f"plan {plan}, item {item}: no temp level snapshots, the log is incomplete")
        temps = sorted(owner["temps"])
        alloc_steps_owner = level_steps(sorted(owner["allocation"]), temps)

        # First and last temp snapshot delimit the operator; retained = outputs at its end (allocation route).
        start_ns, end_ns = temps[0][0], temps[-1][0]

        # Never-shrunk buffers ramp to the operator end; a ramp without time span becomes a step at its alloc.
        ramps = []
        for start, end, size in owner["ramps"].values():
            end = end_ns if end is None else end
            if end > start:
                ramps.append((start, end, size))
            else:
                owner["steps"].append((start, size))

        # Estimate of the operator: its step part plus its ramps.
        steps = level_steps(sorted(owner["steps"]), temps)
        estimate_t, estimate = estimate_curve([step[0] for step in steps], [step[1] for step in steps], ramps)

        retained = [outputs for t, _, outputs in alloc_steps_owner if t <= end_ns][-1]
        curve = Curve(t=np.array([step[0] for step in alloc_steps_owner]),
                      allocation=np.array([step[1] for step in alloc_steps_owner], dtype=float),
                      estimate_t=estimate_t, estimate=estimate, start_ns=start_ns, end_ns=end_ns, retained=retained)
        operator_curves[OperatorKey(plan, item)] = curve
        plan_operators.setdefault(plan, []).append(curve)
        plan_ramps.setdefault(plan, []).extend(ramps)
        plan_steps.setdefault(plan, []).append(steps)
        alloc_steps.setdefault(plan, []).append(alloc_steps_owner)

    # Plan curves: allocation and estimate each on the time axis of their own points; span and retained over operators.
    plan_curves = {}
    for plan, steps_per_operator in alloc_steps.items():
        t, allocation = plan_timeline(steps_per_operator)
        step_t, step_levels = plan_timeline(plan_steps[plan])
        estimate_t, estimate = estimate_curve(step_t, step_levels, plan_ramps[plan])
        operators = plan_operators[plan]
        plan_curves[plan] = Curve(t=t, allocation=allocation, estimate_t=estimate_t, estimate=estimate,
                                  start_ns=min(operator.start_ns for operator in operators),
                                  end_ns=max(operator.end_ns for operator in operators),
                                  retained=sum(operator.retained for operator in operators))
    return operator_curves, plan_curves


def prepare_curves(run: MemoryRun) -> MemoryRun:
    # Curves of every completed plan, warmup included; the views select the plans they show.
    plan_ids = [plan.plan_id for plan in run.plans if plan.completed]
    operator_curves, plan_curves = memory_curves(run.events, plan_ids)
    return replace(run, operator_curves=operator_curves, plan_curves=plan_curves)


def step_sum(curves: list[Curve], grid: np.ndarray) -> np.ndarray:
    # Add step curves on a common grid: each level holds until the next point.
    total = np.zeros(len(grid))
    for curve in curves:
        index = np.searchsorted(curve.t, grid, side="right") - 1
        total += np.where(index >= 0, curve.allocation[np.clip(index, 0, None)], 0.0)
    return total


def line_sum(curves: list[Curve], grid: np.ndarray) -> np.ndarray:
    # Add estimate curves on a common grid: straight lines between points, zero before the first point.
    total = np.zeros(len(grid))
    for curve in curves:
        total += np.interp(grid, curve.estimate_t, curve.estimate, left=0.0)
    return total


def level_at(step_t: list, step_levels: list, times: np.ndarray, side: str) -> np.ndarray:
    # Step level just before (side="left") or just after (side="right") each time; 0 before the first step.
    index = np.searchsorted(step_t, times, side=side) - 1
    return np.where(index >= 0, np.asarray(step_levels, dtype=float)[np.clip(index, 0, None)], 0.0)


def estimate_curve(step_t: list, step_levels: list, ramps: list[tuple]) -> tuple[np.ndarray, np.ndarray]:
    # Corners: every step time and every ramp start and end; between corners the sum is linear.
    times = np.array(sorted(set(step_t) | {t for start, end, _ in ramps for t in (start, end)}))
    befores = level_at(step_t, step_levels, times, side="left")
    afters = level_at(step_t, step_levels, times, side="right")

    # Every ramp adds its own share at every corner: 0 before its start, its final size after its end.
    ramp_levels = np.zeros(len(times))
    for start, end, size in ramps:
        ramp_levels += np.interp(times, [start, end], [0, size])

    return corner_points(times, befores + ramp_levels, afters + ramp_levels)


def corner_points(times: np.ndarray, befores: np.ndarray, afters: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    # Points in time order; a corner with a jump gets a before point followed by a after point to apply vertical jump
    point_t, point_values = [], []
    for t, before, after in zip(times, befores, afters):
        if before != after:
            point_t.append(t)
            point_values.append(before)
        point_t.append(t)
        point_values.append(after)
    return np.array(point_t), np.array(point_values, dtype=float)


def summed_estimate(curves: list[Curve]) -> tuple[np.ndarray, np.ndarray]:
    # Sum of estimate curves on the union of their corners; a jump of any curve stays a vertical jump of the sum.
    times = np.unique(np.concatenate([curve.estimate_t for curve in curves]))
    befores, afters = np.zeros(len(times)), np.zeros(len(times))
    for curve in curves:
        # After a corner: np.interp takes the last of equal times, the level after a jump; 0 before the curve.
        after = np.interp(times, curve.estimate_t, curve.estimate, left=0.0)

        # Before a corner: the first of equal times where the curve has a point there; elsewhere it is continuous.
        index = np.minimum(np.searchsorted(curve.estimate_t, times, side="left"), len(curve.estimate_t) - 1) # inserted at len(curve) gets mapped to len(curve) - 1
        on_point = curve.estimate_t[index] == times # if global is between to local (5 between 0, 10, gets mapped to 10), then 5 != 10
        befores += np.where(on_point, curve.estimate[index], after)
        afters += after
    return corner_points(times, befores, afters)


def build_trace(run: MemoryRun, plans: dict[int, Plan], start_ns: int, end_ns: int, pad_ns: int = int(0.5e9)) -> Trace:
    # RSS above baseline, allocation and estimate on the sample times of [start_ns - pad, end_ns + pad], in s and MiB.
    times = run.rss_samples["timestamp_ns"].to_numpy()
    rss = run.rss_samples["rss_bytes"].to_numpy(dtype=float)
    baseline = run.baseline_bytes or rss[0]
    keep = (times >= start_ns - pad_ns) & (times <= end_ns + pad_ns)
    grid = times[keep]
    plan_curves = [run.plan_curves[plan_id] for plan_id in plans if plan_id in run.plan_curves]

    # Plan windows and operator segments relative to the trace start.
    plan_bars = [PlanBar(plan.query, (plan.start_ns - start_ns) / 1e9, (plan.end_ns - start_ns) / 1e9, plan.warmup)
                 for plan in plans.values()]
    operator_segments = [OperatorSegment(plans[key.plan].query, (curve.start_ns - start_ns) / 1e9,
                                         (curve.end_ns - start_ns) / 1e9)
                         for key, curve in run.operator_curves.items() if key.plan in plans]
    return Trace(t=(grid - start_ns) / 1e9, rss=(rss[keep] - baseline) / MIB,
                 allocation=step_sum(plan_curves, grid) / MIB if plan_curves else None,
                 estimate=line_sum(plan_curves, grid) / MIB if plan_curves else None,
                 plans=plan_bars, operators=operator_segments)


def round_trace(run: MemoryRun, round_number: int) -> Trace:
    plans = {plan_id: plan for plan_id, plan in run.measured_plans.items() if plan.round == round_number}
    return build_trace(run, plans, min(plan.start_ns for plan in plans.values()),
                       max(plan.end_ns for plan in plans.values()))


def all_rounds_trace(run: MemoryRun) -> Trace:
    plans = {plan.plan_id: plan for plan in run.plans if plan.completed}
    times = run.rss_samples["timestamp_ns"]
    return build_trace(run, plans, int(times.iloc[0]), int(times.iloc[-1]), 0)


def mean_trace(run: MemoryRun, first_round: int = 2) -> Trace:
    # Rounds first_round..N, each as its own trace with plan boundaries as anchors.
    rounds = sorted({plan.round for plan in run.measured_plans.values() if plan.round >= first_round})
    sequential = run.execution_mode == "sequential"
    traces, anchors = [], []
    for number in rounds:
        trace = round_trace(run, number)

        # Plans overlap in concurrent mode, so only the round boundaries are anchors there.
        edges = sorted(t for bar in trace.plans for t in (bar.start, bar.end)) if sequential else []
        anchors.append([trace.t[0], *edges, trace.t[-1]])
        traces.append(trace)

    # Warp each round onto the mean anchors and average RSS, allocation and estimate on one axis.
    mean_anchors = np.mean(anchors, axis=0)
    axis = np.arange(mean_anchors[0], mean_anchors[-1], GRID_S)
    rss, allocation, estimate = [], [], []
    for trace, own in zip(traces, anchors):
        warped = np.interp(trace.t, own, mean_anchors)
        rss.append(np.interp(axis, warped, trace.rss))
        if trace.allocation is not None:
            allocation.append(np.interp(axis, warped, trace.allocation))
            estimate.append(np.interp(axis, warped, trace.estimate))
    rss = np.array(rss)

    # Plan bars sit between the mean anchors; sorting by start pairs them with the sorted anchors.
    queries = [bar.query for bar in sorted(traces[0].plans, key=lambda bar: bar.start)] if sequential else []
    edges = mean_anchors[1:-1].reshape(-1, 2) if sequential else np.empty((0, 2))
    return Trace(t=axis, rss=rss.mean(axis=0), rss_band=(rss.min(axis=0), rss.max(axis=0)),
                 allocation=np.mean(allocation, axis=0) if allocation else None,
                 estimate=np.mean(estimate, axis=0) if estimate else None,
                 plans=[PlanBar(query, start, end, False) for query, (start, end) in zip(queries, edges)], operators=[])


def trace_data(run: MemoryRun, trace: Trace, title: str, stacked: bool = False) -> dict:
    # Everything render_memory needs for one figure.
    return {"trace": trace, "title": title, "stacked": stacked, "max_gap_s": run.max_gap_ms / 1e3}


def prepare_timeline(run: MemoryRun, memory: dict) -> list[tuple]:
    # Measured rounds 1 and 2, those present in the run.
    present = {plan.round for plan in run.measured_plans.values()}
    return [(f"memory/round_{number}.png",
             trace_data(run, round_trace(run, number), f"Measured round {number} ({run.execution_mode or ''})"))
            for number in (1, 2) if number in present]


def prepare_mean(run: MemoryRun, memory: dict) -> list[tuple]:
    last = max(plan.round for plan in run.measured_plans.values())
    title = f"Mean of measured rounds 2..{last} ({run.execution_mode or ''}), aligned on plan boundaries"
    return [(f"memory/mean_rounds_2-{last}.png", trace_data(run, mean_trace(run), title))]


def prepare_stacked(run: MemoryRun, memory: dict) -> list[tuple]:
    title = f"All rounds ({run.execution_mode or ''})"
    return [("memory/all_rounds.png", trace_data(run, all_rounds_trace(run), title, stacked=True))]


def plan_metrics(run: MemoryRun) -> dict:
    # Median over the measured rounds of footprint (retained outputs of all operators) and peak allocation per query,
    # in MiB.
    per_query = {}
    for plan_id, plan in run.measured_plans.items():
        curve = run.plan_curves.get(plan_id)
        if curve is not None:
            values = per_query.setdefault(plan.query, {"retained": [], "peak": []})
            values["retained"].append(curve.retained / MIB)
            values["peak"].append(curve.allocation.max() / MIB)
    return {query: {key: statistics.median(values) for key, values in metrics.items()}
            for query, metrics in per_query.items()}


def prepare_overview(runs: list[MemoryRun], memory: dict) -> list[tuple]:
    # Metrics per execution mode and scale factor: {mode: {scale factor: {query: metrics}}}.
    by_mode = {}
    for run in runs:
        by_mode.setdefault(run.execution_mode, {})[int(run.scale_factor)] = plan_metrics(run)

    # One figure per mode; growth ratios between the two largest scale factors, NaN without a positive base.
    figures = []
    for mode, scales in sorted(by_mode.items()):
        scale_factors = sorted(scales)
        queries = sorted({query for metrics in scales.values() for query in metrics}, key=natural_key)
        ratios = {}
        if len(scale_factors) >= 2:
            low, high = scale_factors[-2], scale_factors[-1]
            for key in ("retained", "peak"):
                ratios[key] = [scales[high].get(query, {}).get(key, np.nan) / scales[low][query][key]
                               if scales[low].get(query, {}).get(key) else np.nan for query in queries]
        figures.append((f"overview_{mode}.png", {"mode": mode, "runs": scales, "scale_factors": scale_factors,
                                                 "queries": queries, "ratios": ratios}))
    return figures


def window_metrics(times: np.ndarray, levels: np.ndarray, start_ns: int, end_ns: int) -> tuple[float, float, float]:
    # Peak, integral and average of an estimate curve; MiB, MiB*s, MiB. The integral covers the window only.
    # The curve's own points inside the window (both points of a jump, so it stays vertical) plus the line's
    # values at both window edges, integrated by the trapezoid rule. Points on an edge are kept: the extra edge
    # point only adds a zero-width trapezoid. Times relative to the window start keep nanosecond precision.
    times = times - start_ns
    duration_ns = end_ns - start_ns
    inside = (times >= 0) & (times <= duration_ns)
    grid = np.concatenate(([0], times[inside], [duration_ns])).astype(float)
    grid_levels = np.concatenate(([np.interp(0, times, levels, left=0.0)], levels[inside],
                                  [np.interp(duration_ns, times, levels, left=0.0)]))
    integral = float(np.trapz(grid_levels, grid)) / 1e9 / MIB
    return levels.max() / MIB, integral, integral / (duration_ns / 1e9)


def plan_cross_metrics(run: MemoryRun, operator_kinds: set[OperatorName] | None) -> pd.DataFrame:
    # Long table of one run, columns CROSS_COLUMNS: one row per measured plan and metric, over the plan window.
    # operator_kinds None: the plan's own estimate; else the summed estimates of its operators of these kinds.
    rows = []
    for plan_id, plan in run.measured_plans.items():
        # The plan curve, or the sum of the selected operators' curves; plans without any are left out.
        if operator_kinds is None:
            curve = run.plan_curves.get(plan_id)
            if curve is None:
                continue
            times, levels = curve.estimate_t, curve.estimate
        else:
            operator_keys = [OperatorKey(plan_id, item) for item, operator in plan.operators.items()
                             if operator.name in operator_kinds]
            curves = [run.operator_curves[key] for key in operator_keys if key in run.operator_curves]
            if not curves:
                continue
            times, levels = summed_estimate(curves)

        # Metrics of this round, one row each.
        peak, integral, average = window_metrics(times, levels, plan.start_ns, plan.end_ns)
        for metric, value in (("peak", peak), ("integral", integral), ("average", average)):
            rows.append((run.execution_mode, run.merged_into_join, int(run.scale_factor), plan.query, metric,
                         plan.round, value))

    # astype: keeps merged boolean even without rows, so ~ negates it in the cell functions.
    return pd.DataFrame(rows, columns=CROSS_COLUMNS).astype({"merged": bool})


def merging_medians(cell_rows: pd.DataFrame) -> tuple[float, float]:
    # Median over the rounds of the non-merged and of the merged rows of one cell; NaN for a side without rows.
    # df.loc[mask, "value"]: the value column of the rows where the boolean mask is True; ~ negates the mask.
    non_merged = cell_rows.loc[~cell_rows["merged"], "value"].median()
    merged = cell_rows.loc[cell_rows["merged"], "value"].median()
    return non_merged, merged


def relative_change(cell_rows: pd.DataFrame) -> float:
    # 100 * (median merged / median non-merged - 1); NaN without a positive non-merged median.
    non_merged, merged = merging_medians(cell_rows)
    return 100 * (merged / non_merged - 1) if non_merged > 0 else np.nan


def absolute_change(cell_rows: pd.DataFrame) -> float:
    # Median merged - median non-merged, in the metric's unit.
    non_merged, merged = merging_medians(cell_rows)
    return merged - non_merged


def round_spread(cell_rows: pd.DataFrame) -> float:
    # (max - min) / median over the rounds of one run, in percent; NaN without a positive median.
    values = cell_rows["value"]
    median = values.median()
    return 100 * (values.max() - values.min()) / median if median > 0 else np.nan


# view -> (cell_func, compares merged with non-merged). A cell_func turns the rows of one cell into one number.
CROSS_VIEWS = {
    "relative": (relative_change, True),
    "absolute": (absolute_change, True),
    "spread": (round_spread, False),
}


def view_matrix(metrics_per_round: pd.DataFrame, panel_runs: list[tuple[str, bool]], metric: str, cell_func,
                queries: list[str], scale_factors: list[int]) -> pd.DataFrame:
    # Rows of the panel's runs and this metric; apply(tuple, axis=1) builds one (mode, merged) tuple per row,
    # df[boolean Series] keeps the rows where it is True.
    in_panel = metrics_per_round[["mode", "merged"]].apply(tuple, axis=1).isin(panel_runs)
    panel_rows = metrics_per_round[in_panel & (metrics_per_round["metric"] == metric)]
    if panel_rows.empty:
        return pd.DataFrame(np.nan, index=queries, columns=scale_factors)

    # groupby + apply: one cell_func call per (query, scale) group -> Series indexed by (query, scale);
    # unstack("scale"): moves the scale index level into the columns;
    # reindex: fixes row/column order, missing combinations become NaN.
    cells = panel_rows.groupby(["query", "scale"]).apply(cell_func)
    return cells.unstack("scale").reindex(index=queries, columns=scale_factors)


def cross_scale_limits(configured: list | None, panels: list[tuple], compares: bool) -> tuple[float, float]:
    # Configured colour limits, else from the data: symmetric around 0 for comparisons, from 0 for spreads.
    if configured:
        return tuple(configured)

    # abs().max().max(): largest magnitude per column, then over the columns; NaN cells are skipped.
    magnitudes = [matrix.abs().max().max() for _, matrix in panels]
    finite = [magnitude for magnitude in magnitudes if np.isfinite(magnitude)]
    largest = max(finite) if finite else 0.0
    if largest == 0:
        largest = 1.0  # all cells 0 or NaN: any nonempty range
    return (-largest, largest) if compares else (0.0, largest)


def prepare_cross_scale(runs: list[MemoryRun], memory_settings: dict) -> list[tuple]:
    # Per-round metrics of the plans or of the configured operator kinds of all runs, in one long table.
    cross_scale_settings = memory_settings["cross_scale"]
    operator_names = cross_scale_settings.get("operators")
    operator_kinds = {OperatorName[name] for name in operator_names} if operator_names else None
    metrics_table = pd.concat([plan_cross_metrics(run, operator_kinds) for run in runs], ignore_index=True)

    # Queries: union over all runs, in natural order; modes in a fixed order.
    queries = sorted(metrics_table["query"].unique(), key=natural_key)
    modes = [mode for mode in ("sequential", "concurrent") if mode in set(metrics_table["mode"])]

    # One figure per (metric, view). Comparison views: one panel per mode; spread: one per mode and mat_merging.
    figures = []
    for metric, view in cross_scale_figures(cross_scale_settings):
        cell_func, compares = CROSS_VIEWS[view]
        panels = []
        for mode in modes:
            mode_rows = metrics_table[metrics_table["mode"] == mode]
            scale_factors = sorted(mode_rows["scale"].unique())
            if compares:
                matrix = view_matrix(metrics_table, [(mode, False), (mode, True)], metric, cell_func, queries,
                                     scale_factors)
                panels.append((mode.capitalize(), matrix))
                continue

            # Spread: n in the title; groupby(...).size(): rows per group, i.e. measured rounds of each cell.
            for merged in (False, True):
                run_rows = mode_rows[(mode_rows["merged"] == merged) & (mode_rows["metric"] == metric)]
                round_counts = sorted(run_rows.groupby(["query", "scale"]).size().unique())
                round_count_label = "/".join(str(count) for count in round_counts)
                title = f"{mode.capitalize()}, {'merged' if merged else 'non-merged'} (n={round_count_label})"
                panels.append((title, view_matrix(metrics_table, [(mode, merged)], metric, cell_func, queries,
                                                  scale_factors)))

        # Figure data; operator kinds in OperatorName order for the title.
        limits = cross_scale_limits((cross_scale_settings.get("limits") or {}).get(view), panels, compares)
        operator_kind_names = [kind.name for kind in OperatorName if kind in operator_kinds] if operator_kinds else None
        figures.append((f"memory/cross_scale_{metric}_{view}.png",
                        {"metric": metric, "view": view, "panels": panels, "limits": limits,
                         "operator_kinds": operator_kind_names}))
    return figures
