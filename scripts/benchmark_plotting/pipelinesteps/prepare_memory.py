"""Memory computation: curves from memtrack events, traces, overview and cross-scale metrics.

Pure functions: loaded tables in, arrays out. Event values are bytes; figure data is in MiB.
"""
import statistics

import numpy as np
import pandas as pd

from helpers.naming import natural_key

ALLOC, SHRINK, FREE, TEMP, DROPPED = 0, 1, 2, 3, 4
MIB = 1024 ** 2
GRID_S = 0.02  # RSS sampling interval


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


def memory_curves(events: pd.DataFrame, plan_ids: list[int]) -> dict:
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
    operators, alloc_steps, plan_steps, plan_ramps = {}, {}, {}, {}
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
        operators[(plan, item)] = {"t": np.array([step[0] for step in alloc_steps_owner]),
                                   "allocation": np.array([step[1] for step in alloc_steps_owner], dtype=float),
                                   "estimate_t": estimate_t, "estimate": estimate,
                                   "start_ns": start_ns, "end_ns": end_ns, "retained": retained}
        plan_ramps.setdefault(plan, []).extend(ramps)
        plan_steps.setdefault(plan, []).append(steps)
        alloc_steps.setdefault(plan, []).append(alloc_steps_owner)

    # Plan curves: allocation and estimate each on the time axis of their own points.
    plans = {}
    for plan, steps_per_operator in alloc_steps.items():
        t, allocation = plan_timeline(steps_per_operator)
        step_t, step_levels = plan_timeline(plan_steps[plan])
        estimate_t, estimate = estimate_curve(step_t, step_levels, plan_ramps[plan])
        plans[plan] = {"t": t, "allocation": allocation, "estimate_t": estimate_t, "estimate": estimate}
    return {"operators": operators, "plans": plans}


def prepare_curves(run: dict) -> dict:
    # Curves of every completed plan, warmup included; the views select the plans they show.
    plan_ids = [plan["plan_id"] for plan in run["summary"]["plans"] if "end_ns" in plan]
    return {**run, "curves": memory_curves(run["events"], plan_ids)}


def measured_plans(summary: dict) -> dict:
    # Completed plan windows of measured (non-warmup) rounds, by plan id.
    return {plan["plan_id"]: plan for plan in summary["plans"] if not plan["warmup"] and "end_ns" in plan}


def step_sum(curves: list[dict], grid: np.ndarray) -> np.ndarray:
    # Add step curves on a common grid: each level holds until the next point.
    total = np.zeros(len(grid))
    for curve in curves:
        index = np.searchsorted(curve["t"], grid, side="right") - 1
        total += np.where(index >= 0, curve["allocation"][np.clip(index, 0, None)], 0.0)
    return total


def line_sum(curves: list[dict], grid: np.ndarray) -> np.ndarray:
    # Add estimate curves on a common grid: straight lines between points, zero before the first point.
    total = np.zeros(len(grid))
    for curve in curves:
        total += np.interp(grid, curve["estimate_t"], curve["estimate"], left=0.0)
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

    # Points come out in time order; a step time gets its before point first.
    point_t, point_values = [], []
    for t, before, after, ramp_level in zip(times, befores, afters, ramp_levels):
        if before != after:
            point_t.append(t)
            point_values.append(before + ramp_level)
        point_t.append(t)
        point_values.append(after + ramp_level)
    return np.array(point_t), np.array(point_values, dtype=float)


def build_trace(run: dict, plans: dict, start_ns: int, end_ns: int, pad_ns: int = int(0.5e9)) -> dict:
    # RSS above baseline, allocation and estimate on the sample times of [start_ns - pad, end_ns + pad], in s and MiB.
    times = run["samples"]["timestamp_ns"].to_numpy()
    rss = run["samples"]["rss_bytes"].to_numpy(dtype=float)
    baseline = run["summary"]["metadata"].get("baseline_bytes") or rss[0]
    keep = (times >= start_ns - pad_ns) & (times <= end_ns + pad_ns)
    grid = times[keep]
    plan_curves = [run["curves"]["plans"][plan] for plan in plans if plan in run["curves"]["plans"]]

    # Plan windows and operator segments relative to the trace start.
    plan_bars = [(plan["query"], (plan["start_ns"] - start_ns) / 1e9, (plan["end_ns"] - start_ns) / 1e9,
                  plan["warmup"]) for plan in plans.values()]
    operator_segments = [(plans[plan]["query"], (operator["start_ns"] - start_ns) / 1e9,
                          (operator["end_ns"] - start_ns) / 1e9)
                         for (plan, _), operator in run["curves"]["operators"].items() if plan in plans]
    return {"t": (grid - start_ns) / 1e9, "rss": (rss[keep] - baseline) / MIB,
            "allocation": step_sum(plan_curves, grid) / MIB if plan_curves else None,
            "estimate": line_sum(plan_curves, grid) / MIB if plan_curves else None,
            "plans": plan_bars, "operators": operator_segments}


def round_trace(run: dict, round_number: int) -> dict:
    plans = {plan_id: plan for plan_id, plan in measured_plans(run["summary"]).items()
             if plan["round"] == round_number}
    return build_trace(run, plans, min(plan["start_ns"] for plan in plans.values()),
                       max(plan["end_ns"] for plan in plans.values()))


def all_rounds_trace(run: dict) -> dict:
    plans = {plan["plan_id"]: plan for plan in run["summary"]["plans"] if "end_ns" in plan}
    times = run["samples"]["timestamp_ns"]
    return build_trace(run, plans, int(times.iloc[0]), int(times.iloc[-1]), 0)


def mean_trace(run: dict, first_round: int = 2) -> dict:
    # Rounds first_round..N, each as its own trace with plan boundaries as anchors.
    plans = measured_plans(run["summary"])
    rounds = sorted({plan["round"] for plan in plans.values() if plan["round"] >= first_round})
    sequential = run["summary"]["metadata"].get("benchmark", {}).get("execution_mode") == "sequential"
    traces, anchors = [], []
    for number in rounds:
        trace = round_trace(run, number)

        # Plans overlap in concurrent mode, so only the round boundaries are anchors there.
        edges = sorted(t for _, start, end, _ in trace["plans"] for t in (start, end)) if sequential else []
        anchors.append([trace["t"][0], *edges, trace["t"][-1]])
        traces.append(trace)

    # Warp each round onto the mean anchors and average RSS, allocation and estimate on one axis.
    mean_anchors = np.mean(anchors, axis=0)
    axis = np.arange(mean_anchors[0], mean_anchors[-1], GRID_S)
    rss, allocation, estimate = [], [], []
    for trace, own in zip(traces, anchors):
        warped = np.interp(trace["t"], own, mean_anchors)
        rss.append(np.interp(axis, warped, trace["rss"]))
        if trace["allocation"] is not None:
            allocation.append(np.interp(axis, warped, trace["allocation"]))
            estimate.append(np.interp(axis, warped, trace["estimate"]))
    rss = np.array(rss)

    # Plan bars sit between the mean anchors; sorting by start pairs them with the sorted anchors.
    queries = [query for query, *_ in sorted(traces[0]["plans"], key=lambda plan: plan[1])] if sequential else []
    edges = mean_anchors[1:-1].reshape(-1, 2) if sequential else np.empty((0, 2))
    return {"t": axis, "rss": rss.mean(axis=0), "rss_band": (rss.min(axis=0), rss.max(axis=0)),
            "allocation": np.mean(allocation, axis=0) if allocation else None,
            "estimate": np.mean(estimate, axis=0) if estimate else None,
            "plans": [(query, start, end, False) for query, (start, end) in zip(queries, edges)], "operators": []}


def trace_data(run: dict, trace: dict, title: str, stacked: bool = False) -> dict:
    # Everything render_memory needs for one figure.
    return {"trace": trace, "title": title, "stacked": stacked,
            "max_gap_s": run["summary"]["metadata"].get("max_gap_ms", float("inf")) / 1e3}


def execution_mode(run: dict) -> str:
    return run["summary"]["metadata"].get("benchmark", {}).get("execution_mode", "")


def prepare_timeline(run: dict, memory: dict) -> list[tuple]:
    # Measured rounds 1 and 2, those present in the run.
    present = {plan["round"] for plan in measured_plans(run["summary"]).values()}
    return [(f"memory/round_{number}.png",
             trace_data(run, round_trace(run, number), f"Measured round {number} ({execution_mode(run)})"))
            for number in (1, 2) if number in present]


def prepare_mean(run: dict, memory: dict) -> list[tuple]:
    last = max(plan["round"] for plan in measured_plans(run["summary"]).values())
    title = f"Mean of measured rounds 2..{last} ({execution_mode(run)}), aligned on plan boundaries"
    return [(f"memory/mean_rounds_2-{last}.png", trace_data(run, mean_trace(run), title))]


def prepare_stacked(run: dict, memory: dict) -> list[tuple]:
    title = f"All rounds ({execution_mode(run)})"
    return [("memory/all_rounds.png", trace_data(run, all_rounds_trace(run), title, stacked=True))]


def plan_metrics(run: dict) -> dict:
    # Retained bytes per plan: outputs of all its operators at their end.
    curves = run["curves"]
    retained = {}
    for (plan, _), operator in curves["operators"].items():
        retained[plan] = retained.get(plan, 0) + operator["retained"]

    # Median over the measured rounds of footprint (retained) and peak allocation per query, in MiB.
    per_query = {}
    for plan_id, plan in measured_plans(run["summary"]).items():
        if plan_id in curves["plans"]:
            values = per_query.setdefault(plan["query"], {"retained": [], "peak": []})
            values["retained"].append(retained[plan_id] / MIB)
            values["peak"].append(curves["plans"][plan_id]["allocation"].max() / MIB)
    return {query: {key: statistics.median(values) for key, values in metrics.items()}
            for query, metrics in per_query.items()}


def prepare_overview(runs: list[dict], memory: dict) -> list[tuple]:
    # Metrics per execution mode and scale factor: {mode: {scale factor: {query: metrics}}}.
    by_mode = {}
    for run in runs:
        benchmark = run["summary"]["metadata"]["benchmark"]
        by_mode.setdefault(benchmark["execution_mode"], {})[int(benchmark["scale_factor"])] = plan_metrics(run)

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


def plan_cross_metrics(run: dict) -> dict:
    # Median over the measured rounds of peak, integral and average of the estimate curve, per query.
    # Units: MiB, MiB*s, MiB. The integral covers the plan window only.
    per_query = {}
    for plan_id, window in measured_plans(run["summary"]).items():
        curve = run["curves"]["plans"].get(plan_id)
        if curve is None:
            continue

        # The curve's own points inside the window (both points of a jump, so it stays vertical) plus the line's
        # values at both window edges, integrated by the trapezoid rule. Points on an edge are kept: the extra edge
        # point only adds a zero-width trapezoid. Times relative to the window start keep nanosecond precision.
        times, levels = curve["estimate_t"] - window["start_ns"], curve["estimate"]
        duration_ns = window["end_ns"] - window["start_ns"]
        inside = (times >= 0) & (times <= duration_ns)
        grid = np.concatenate(([0], times[inside], [duration_ns])).astype(float)
        grid_levels = np.concatenate(([np.interp(0, times, levels, left=0.0)], levels[inside],
                                      [np.interp(duration_ns, times, levels, left=0.0)]))
        integral = float(np.trapz(grid_levels, grid)) / 1e9 / MIB
        values = per_query.setdefault(window["query"], {"peak": [], "integral": [], "average": []})
        values["peak"].append(levels.max() / MIB)
        values["integral"].append(integral)
        values["average"].append(integral / (duration_ns / 1e9))
    return {query: {key: statistics.median(values) for key, values in metrics.items()}
            for query, metrics in per_query.items()}


def deviation_matrix(runs: dict, queries: list[str], scale_factors: list[int], key: str) -> np.ndarray:
    # 100 * (merged / non-merged - 1) per query (rows) and scale factor (columns); NaN without a positive baseline.
    matrix = np.full((len(queries), len(scale_factors)), np.nan)
    for column, scale in enumerate(scale_factors):
        for row, query in enumerate(queries):
            base = runs[False][scale].get(query, {}).get(key)
            merged = runs[True][scale].get(query, {}).get(key)
            if base and merged is not None:
                matrix[row, column] = 100 * (merged / base - 1)
    return matrix


def prepare_cross_scale(runs: list[dict], memory: dict) -> list[tuple]:
    # Metrics per mode, variant and scale factor.
    runs_by_mode = {}
    for run in runs:
        benchmark = run["summary"]["metadata"]["benchmark"]
        by_variant = runs_by_mode.setdefault(benchmark["execution_mode"], {False: {}, True: {}})
        by_variant[benchmark["variant"]["materialize_into_join"]][int(benchmark["scale_factor"])] = plan_cross_metrics(run)

    # Queries: union over all runs, in natural order.
    queries = sorted({query for by_variant in runs_by_mode.values() for scales in by_variant.values()
                      for metrics in scales.values() for query in metrics}, key=natural_key)

    # One figure per metric, with one deviation matrix per execution mode.
    figures = []
    for key in ("peak", "integral", "average"):
        matrices = {}
        for mode, by_variant in runs_by_mode.items():
            scale_factors = sorted(by_variant[False])
            matrices[mode] = (scale_factors, deviation_matrix(by_variant, queries, scale_factors, key))
        figures.append((f"memory/cross_scale_{key}.png",
                        {"key": key, "matrices": matrices, "queries": queries,
                         "limits": tuple(memory["color_limits"])}))
    return figures
