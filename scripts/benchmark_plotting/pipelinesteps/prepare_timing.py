"""All timing computation: medians, bootstrap intervals, counts, pagination, cross-scale ratios."""
import hashlib
import json
import math

import numpy as np
import pandas as pd

from helpers.metrics import METRICS
from helpers.naming import natural_key

DURATION_UNITS = ((1e-12, "ps"), (1e-9, "ns"), (1e-6, "µs"), (1e-3, "ms"), (1, "s"), (1e3, "ks"))


def timing_series(run: dict, query: str, metric: str) -> pd.Series:
    # Observations of one query and metric, indexed by round, NaN where the metric is null.
    samples = run["queries"][query]["samples"]
    return pd.Series({sample["round"]: sample.get(metric) for sample in samples}, dtype=float).sort_index()


def median_of(run: dict, query: str, metric: str) -> float:
    return timing_series(run, query, metric).dropna().median()


def percent_change(baseline: float, comparison: float) -> float:
    # Change between two medians in percent; NaN without data or with a zero baseline.
    if not baseline > 0 or not math.isfinite(comparison):
        return float("nan")
    return 100 * (comparison / baseline - 1)


def select_queries(runs: list[dict], timing: dict) -> list[str]:
    # Requested queries (or all of them) in natural order.
    requested = timing.get("queries")
    return sorted(requested or runs[0]["queries"], key=natural_key)


def paginate(queries: list[str], size: int) -> list[list[str]]:
    # Consecutive chunks of at most `size` queries.
    return [queries[start:start + size] for start in range(0, len(queries), size)]


def observation_counts(runs: list[dict], names: list[str], queries: list[str], metrics: list[str]) -> list[dict]:
    # One row per run, query and metric: observation count, expected count and median.
    rows = []
    for run, name in zip(runs, names):
        for query in queries:
            for metric in metrics:
                observed = timing_series(run, query, metric).dropna()
                rows.append({"name": name, "role": run["role"], "query": query, "metric": metric,
                             "n": len(observed), "expected": run["metadata"]["measured_rounds"],
                             "median": observed.median()})
    return rows


def run_descriptions(runs: list[dict]) -> list[str]:
    # Two caption lines per run: recorded settings, then the input directory.
    lines = []
    for run in runs:
        metadata = run["metadata"]
        settings = {key: value for key, value in metadata.items()
                    if key not in ("created_at", "query_order", "config_file", "experiment")}
        experiment = metadata.get("experiment")
        if isinstance(experiment, dict):
            experiment = {key: value for key, value in experiment.items() if key not in ("notes", "reason")}
        if experiment:
            settings["experiment"] = experiment
        encoded = "; ".join(f"{key}={json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'))}"
                            for key, value in sorted(settings.items()))
        lines.append(f"{run['role'].capitalize()} ({run['label']}): {encoded}")
        lines.append(f"Input: {run['directory'].name}")
    return lines


def pair_caption(runs: list[dict], batch_name: str) -> list[str]:
    return [f"Batch: {batch_name} | Configuration from input metadata; full details: manifest.json"] + run_descriptions(runs)


def cross_scale_caption(runs: list[dict], batch_name: str) -> list[str]:
    # One block per scale factor after the batch line.
    lines = [f"Batch: {batch_name} | Cross-scale comparison; full inputs and settings: manifest.json"]
    for baseline, comparison in zip(runs[::2], runs[1::2]):
        lines.append(f"Scale factor {baseline['metadata']['scale_factor']}")
        lines.extend(run_descriptions([baseline, comparison]))
    return lines


def bootstrap_change(baseline: np.ndarray, comparison: np.ndarray, bootstrap: dict, seed: int, min_ci_n: int) -> dict:
    # The dot is always the change of the original medians.
    result = {"baseline_n": len(baseline), "comparison_n": len(comparison), "percent": np.nan,
              "ci_low": np.nan, "ci_high": np.nan, "status": "missing_data"}
    if not len(baseline) or not len(comparison):
        return result
    reference = np.median(baseline)
    if reference <= 0:
        result["status"] = "zero_baseline_median"
        return result
    result["percent"] = float(100 * (np.median(comparison) / reference - 1))
    if min(len(baseline), len(comparison)) < min_ci_n:
        result["status"] = "too_few_observations"
        return result

    # Resample both sides independently, recompute both medians, collect the changes.
    rng = np.random.default_rng(seed)
    changes = []
    for start in range(0, bootstrap["resamples"], 1000):
        count = min(1000, bootstrap["resamples"] - start)
        medians_baseline = np.median(rng.choice(baseline, size=(count, len(baseline)), replace=True), axis=1)
        medians_comparison = np.median(rng.choice(comparison, size=(count, len(comparison)), replace=True), axis=1)
        if np.any(medians_baseline <= 0):
            result["status"] = "zero_resampled_baseline_median"
            return result
        changes.extend(100 * (medians_comparison / medians_baseline - 1))

    # Percentile interval: keep the middle `confidence` share of the changes.
    tail = (1 - bootstrap["confidence"]) / 2
    low, high = np.quantile(changes, [tail, 1 - tail])
    result.update(ci_low=float(low), ci_high=float(high), status="ok")
    return result


def prepare_change_ci(runs: list[dict], timing: dict, queries: list[str]) -> list[tuple[str, dict]]:
    baseline, comparison = runs
    bootstrap = timing["bootstrap"]
    pages = []
    for metric in timing["metrics"]:
        # Bootstrap every query once; the seed depends on seed, metric and query, not on the page.
        rows = {}
        for query in queries:
            identity = f'{bootstrap["seed"]}:{metric}:{query}'.encode("utf-8")
            query_seed = int.from_bytes(hashlib.sha256(identity).digest()[:8], "little")
            rows[query] = bootstrap_change(timing_series(baseline, query, metric).dropna().to_numpy(),
                                           timing_series(comparison, query, metric).dropna().to_numpy(),
                                           bootstrap, query_seed, timing["min_ci_n"])
        table = pd.DataFrame.from_dict(rows, orient="index")

        # One figure per page of queries.
        for number, page in enumerate(paginate(queries, timing["change_queries_per_page"]), 1):
            pages.append((f"change_ci/{metric}_{number:02d}.png", {
                "title": f'{METRICS[metric]["label"]}: {comparison["label"]} vs {baseline["label"]}',
                "queries": page, "table": table.loc[page],
                "confidence": bootstrap["confidence"], "resamples": bootstrap["resamples"]}))
    return pages


def prepare_rounds(runs: list[dict], timing: dict, queries: list[str]) -> list[tuple[str, dict]]:
    pages = []
    for metric in timing["metrics"]:
        for number, page in enumerate(paginate(queries, timing["queries_per_page"]), 1):
            panels = []
            for query in page:
                reference = median_of(runs[0], query, metric)
                series = []
                for run in runs:
                    # Every measured round, with gaps for failures; changes relative to the baseline median.
                    observed = timing_series(run, query, metric).dropna()
                    rounds = list(range(1, run["metadata"]["measured_rounds"] + 1))
                    complete = timing_series(run, query, metric).reindex(rounds)
                    series.append({"label": run["label"], "n": len(observed), "rounds": rounds,
                                   "percent": (100 * (complete / reference - 1)).to_numpy(),
                                   "median_percent": 100 * (observed.median() / reference - 1) if len(observed) else float("nan")})
                panels.append({"query": query, "reference": reference, "baseline_label": runs[0]["label"], "series": series})
            pages.append((f"rounds/{metric}_{number:02d}.png", {
                "title": f'{METRICS[metric]["label"]} · rounds · {runs[0]["label"]} vs {runs[1]["label"]}',
                "panels": panels}))
    return pages


def prepare_metric_comparison(runs: list[dict], timing: dict, queries: list[str]) -> list[tuple[str, dict]]:
    # Percent change of medians for every metric and query.
    percent = {metric: np.array([percent_change(median_of(runs[0], query, metric), median_of(runs[1], query, metric))
                                 for query in queries]) for metric in timing["metrics"]}
    return [("metric_comparison.png", {"queries": queries, "metrics": timing["metrics"], "percent": percent,
                                       "baseline_label": runs[0]["label"], "comparison_label": runs[1]["label"]})]


def duration_label_scale(durations) -> tuple[float, str]:
    # One shared unit for all labels, allowing one leading fractional zero.
    finite = [value for value in durations if math.isfinite(value) and value > 0]
    if not finite:
        return 1, "s"
    candidates = [(scale, unit) for scale, unit in DURATION_UNITS
                  if min(finite) / scale >= .1 and max(finite) / scale < 999.5]
    if candidates:
        return candidates[-1]
    typical = float(np.median(finite))
    return next(((scale, unit) for scale, unit in reversed(DURATION_UNITS) if typical >= scale), DURATION_UNITS[0])


def duration_label(seconds: float, scale: float, unit: str) -> str:
    # Three significant digits in the shared unit.
    if not math.isfinite(seconds) or seconds <= 0:
        return "unavailable"
    rounded = float(f"{seconds / scale:.3g}")
    decimals = max(0, 2 - math.floor(math.log10(abs(rounded))))
    return f"{rounded:.{decimals}f} {unit}"


def prepare_metric_relationships(runs: list[dict], timing: dict, queries: list[str]) -> list[tuple[str, dict]]:
    # Median plan duration per run and query is the reference of each panel.
    references = [[median_of(run, query, "plan_duration") for query in queries] for run in runs]
    scale, unit = duration_label_scale([value for row in references for value in row])
    panels = []
    for run, reference_row in zip(runs, references):
        # Each metric median relative to the run's own median plan duration.
        positions = {}
        for metric in timing["metrics"]:
            positions[metric] = np.array([
                100 * (median_of(run, query, metric) / reference - 1) if math.isfinite(reference) and reference > 0 else float("nan")
                for query, reference in zip(queries, reference_row)])
        labels = [f'{query.removesuffix(".pb")} · {duration_label(reference, scale, unit)}'
                  for query, reference in zip(queries, reference_row)]
        panels.append({"title": run["label"], "labels": labels, "positions": positions})
    return [("metric_relationships.png", {"metrics": timing["metrics"], "panels": panels})]


def prepare_duration_exceedance(runs: list[dict], timing: dict, queries: list[str]) -> list[tuple[str, dict]]:
    panels = []
    for run in runs:
        # Rounds where plan duration is strictly above operator work, among rounds with both metrics.
        counts, totals = [], []
        for query in queries:
            paired = pd.concat([timing_series(run, query, "plan_duration").rename("duration"),
                                timing_series(run, query, "operator_work").rename("work")], axis=1).dropna()
            counts.append(int((paired["duration"] > paired["work"]).sum()))
            totals.append(len(paired))
        panels.append({"title": run["label"], "counts": counts, "totals": totals})
    return [("duration_exceedance.png", {"queries": queries, "panels": panels})]


def prepare_cross_scale(runs: list[dict], timing: dict, queries: list[str]) -> list[tuple[str, dict]]:
    # Pairs by scale factor, in ascending order.
    section = timing["cross_scale"]
    metric = section["metric"]
    pairs = {baseline["metadata"]["scale_factor"]: (baseline, comparison)
             for baseline, comparison in zip(runs[::2], runs[1::2])}
    pairs = dict(sorted(pairs.items()))
    scales = list(pairs)
    interval = section.get("scaling_interval") or scales[-2:]

    # Left panel: percent change between medians per query and scale factor.
    heat = np.array([[percent_change(median_of(baseline, query, metric), median_of(comparison, query, metric))
                      for query in queries] for baseline, comparison in pairs.values()]).T

    # Right panel: median at the higher scale divided by the median at the lower scale, per run.
    low, high = interval
    ratios = []
    for index in range(2):
        row = []
        for query in queries:
            before = median_of(pairs[low][index], query, metric)
            after = median_of(pairs[high][index], query, metric)
            row.append(after / before if math.isfinite(before) and before > 0 and math.isfinite(after) else float("nan"))
        ratios.append(np.array(row))

    first_baseline, first_comparison = pairs[scales[0]]
    labels = [first_baseline["label"], first_comparison["label"]]
    heat_title = "Effect of merging" if [label.lower() for label in labels] == ["unmerged", "merged"] \
        else f"{labels[1]} vs {labels[0]}"
    return [("cross_scale.png", {
        "queries": queries, "scales": scales, "heat": heat, "heat_title": heat_title, "labels": labels,
        "ratios": ratios, "interval": [low, high], "color_limits": section.get("color_limits", [-20, 20]),
        "metric": metric, "mode": first_baseline["metadata"].get("execution_mode", "execution mode not recorded"),
        "workers": first_baseline["metadata"]["workers_per_cu"]})]
