"""Critical checks. Structural problem -> raise; statistical gap -> notice."""
import json
import math

from helpers.metrics import CROSS_SCALE_METRICS, CROSS_SCALE_VIEWS, METRICS, cross_scale_figures
from helpers.notices import warn
from helpers.structures import MemoryRun, OperatorName, TimingRun

COMPARED_METADATA = ("warmup_rounds", "query_order", "mat_merging", "plan_source", "cu_restarted_between_runs")


def is_number(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def check_structure(run: TimingRun) -> None:
    # results.json needs metadata.benchmark.setup and a nonempty queries object.
    name = f"{run.results_path}"
    benchmark, queries = run.benchmark, run.queries
    if not isinstance(benchmark, dict) or not isinstance(benchmark.get("setup"), dict) \
            or not isinstance(queries, dict) or not queries:
        raise ValueError(f"{name}: expected metadata.benchmark.setup and nonempty queries objects")

    # Required setup fields are positive numbers; the round count is an integer.
    for field in ("workers_per_cu", "scale_factor", "measured_rounds"):
        if not is_number(run.setup.get(field)) or run.setup[field] <= 0:
            raise ValueError(f"{name}: invalid metadata.benchmark.setup.{field}")
    rounds = run.measured_rounds
    if not isinstance(rounds, int):
        raise ValueError(f"{name}: measured_rounds must be an integer")

    # Every query has samples and failures with unique, in-range round numbers.
    for query, result in queries.items():
        samples = result.get("samples") if isinstance(result, dict) else None
        failures = result.get("failures", []) if isinstance(result, dict) else None
        if not isinstance(samples, list) or not isinstance(failures, list):
            raise ValueError(f"{name}: {query}: expected samples and failures lists")
        seen = set()
        for kind, records in (("sample", samples), ("failure", failures)):
            for record in records:
                round_number = record.get("round") if isinstance(record, dict) else None
                if type(round_number) is not int or not 1 <= round_number <= rounds or round_number in seen:
                    raise ValueError(f"{name}: {query}: invalid or duplicate round {round_number}")
                seen.add(round_number)
                if kind == "failure":
                    continue
                for metric in METRICS:
                    value = record.get(metric)
                    if value is not None and (not is_number(value) or value < 0):
                        raise ValueError(f"{name}: {query}, round {round_number}: invalid {metric}")


def comparable_settings(run_settings: dict, ignored: tuple = ()) -> dict:
    # Settings that must match; provenance (session id, creation time) is left out.
    return {key: value for key, value in run_settings.items()
            if key not in ("session_id", "created_at") and key not in ignored}


def require_same_settings(first: dict, second: dict, context: str, ignored: tuple = ()) -> None:
    # Raise with the names of all settings that differ.
    a, b = comparable_settings(first, ignored), comparable_settings(second, ignored)
    different = [key for key in sorted(a.keys() | b.keys())
                 if json.dumps(a.get(key), sort_keys=True) != json.dumps(b.get(key), sort_keys=True)]
    if different:
        raise ValueError(f"{context}: incompatible metadata: {', '.join(different)}")


def check_pair(baseline: TimingRun, comparison: TimingRun, prefix: str = "") -> None:
    # Same query set and compatible workload; other metadata differences are notices.
    if baseline.queries.keys() != comparison.queries.keys():
        raise ValueError(f"{prefix}Experiment query sets differ")
    for field in ("workers_per_cu", "scale_factor"):
        if baseline.setup[field] != comparison.setup[field]:
            raise ValueError(f"{prefix}Incompatible {field}: {baseline.setup[field]} vs {comparison.setup[field]}")
    for field in COMPARED_METADATA:
        if baseline.settings.get(field) != comparison.settings.get(field):
            warn(f"{prefix}Metadata differs: {field}: {baseline.settings.get(field)!r} "
                 f"vs {comparison.settings.get(field)!r}")


def check_cross_scale(runs: list[TimingRun], timing: dict) -> None:
    # Pairs per scale factor: each pair valid, scale factors unique, settings equal across scales.
    pairs = {}
    for first, second in zip(runs[::2], runs[1::2]):
        scale = first.scale_factor
        check_pair(first, second, prefix=f"SF {scale}: ")
        require_same_settings(first.settings, second.settings, f"SF {scale}, baseline vs comparison",
                              ignored=("optimizer_config", "mat_merging"))
        if scale in pairs:
            raise ValueError(f"Duplicate cross_scale scale factor: {scale}")
        pairs[scale] = (first, second)
    if len(pairs) < 2:
        raise ValueError("cross_scale needs at least two input pairs")
    reference = next(iter(pairs.values()))
    for scale, pair in pairs.items():
        for role, run, original in zip(("baseline", "comparison"), pair, reference):
            if run.queries.keys() != original.queries.keys():
                raise ValueError(f"SF {scale}, {role}: query sets differ across scale factors")
            require_same_settings(original.settings, run.settings,
                                  f"SF {scale}, {role} across scale factors", ignored=("scale_factor",))
    interval = timing["cross_scale"].get("scaling_interval")
    if interval is not None and any(scale not in pairs for scale in interval):
        raise ValueError("cross_scale.scaling_interval must reference scale factors present in the input pairs")


def validate_loaded(runs: list[TimingRun], timing: dict, kind: str = "pair") -> None:
    # Labels differ, metrics are known; every file has the expected structure.
    if timing["baseline"]["label"] == timing["comparison"]["label"]:
        raise ValueError("Experiment labels must differ")
    unknown = set(timing["metrics"]) - set(METRICS)
    if unknown:
        raise ValueError(f"Unknown metrics: {sorted(unknown)}")
    for run in runs:
        check_structure(run)

    # Pair compatibility (or the cross-scale rules) and requested queries.
    if kind == "cross_scale":
        check_cross_scale(runs, timing)
    else:
        if runs[0].directory == runs[1].directory:
            raise ValueError("Select two different experiment directories")
        check_pair(*runs)
    missing = set(timing.get("queries") or []) - runs[0].queries.keys()
    if missing:
        raise ValueError(f"Unknown queries: {sorted(missing)}")


def check_memory_run(run: MemoryRun) -> None:
    # Summary needs metadata.benchmark.setup, metadata.memory and plans; the baseline is nonnegative and finite,
    # or null.
    name = run.directory.name
    if not isinstance(run.benchmark, dict) or not isinstance(run.benchmark.get("setup"), dict) \
            or not isinstance(run.memory, dict) or run.plans is None:
        raise ValueError(f"{name}: invalid memory summary: "
                         "expected metadata.benchmark.setup, metadata.memory and plans")
    baseline = run.baseline_bytes
    if baseline is not None and (not is_number(baseline) or baseline < 0):
        raise ValueError(f"{name}: baseline_bytes must be nonnegative and finite, or null")

    # RSS samples: required columns, nonempty, nonnegative, strictly increasing times.
    samples = run.rss_samples
    if not {"timestamp_ns", "rss_bytes"} <= set(samples.columns):
        raise ValueError(f"{name}: memory_samples.csv is missing required columns")
    if samples.empty:
        raise ValueError(f"{name}: memory trace contains no RSS samples")
    if (samples["rss_bytes"] < 0).any():
        raise ValueError(f"{name}: invalid RSS in memory_samples.csv")
    if (samples["timestamp_ns"].diff().dropna() <= 0).any():
        raise ValueError(f"{name}: memory sample timestamps must increase strictly")

    # Events: required columns, known kinds, every alloc has a buffer id; dropped events are a notice.
    events = run.events
    if not {"t_ns", "plan", "item", "value", "kind", "alloc_id"} <= set(events.columns):
        raise ValueError(f"{name}: memtrack_events.csv is missing required columns")
    if not events["kind"].isin([0, 1, 2, 3, 4]).all():
        raise ValueError(f"{name}: unknown event kind in memtrack_events.csv")
    if ((events["kind"] == 0) & (events["alloc_id"] == 0)).any():
        raise ValueError(f"{name}: alloc event without buffer id in memtrack_events.csv")
    dropped = int(events.loc[events["kind"] == 4, "value"].sum())
    if dropped:
        warn(f"{name}: {dropped} memory events were dropped; levels are incomplete")


def check_cross_scale_settings(runs: list[MemoryRun], cross_scale_settings: dict) -> None:
    # Every figure needs a known metric and view; limits only for known views; operator names must be known.
    figures = cross_scale_figures(cross_scale_settings)
    for metric, view in figures:
        if metric not in CROSS_SCALE_METRICS:
            raise ValueError(f"cross_scale: unknown metric {metric}; use {', '.join(CROSS_SCALE_METRICS)}")
        if view not in CROSS_SCALE_VIEWS:
            raise ValueError(f"cross_scale: unknown view {view}; use {', '.join(CROSS_SCALE_VIEWS)}")
    unknown_limits = sorted(set(cross_scale_settings.get("limits") or {}) - set(CROSS_SCALE_VIEWS))
    if unknown_limits:
        raise ValueError(f"cross_scale: limits for unknown views {unknown_limits}")
    operator_names = cross_scale_settings.get("operators") or []
    unknown_operators = [name for name in operator_names if name not in OperatorName.__members__]
    if unknown_operators:
        raise ValueError(f"cross_scale: unknown operators {unknown_operators}; use names of OperatorName")

    # Selected operators need the plan structure of every measured plan; a spread needs two rounds.
    spread_requested = any(view == "spread" for _, view in figures)
    for run in runs:
        run_name = run.directory.name
        if operator_names and any(plan.operators is None for plan in run.measured_plans.values()):
            raise ValueError(f"{run_name}: cross_scale.operators needs plan_structure.json covering every query")
        if spread_requested and len({plan.round for plan in run.measured_plans.values()}) < 2:
            warn(f"{run_name}: spread over fewer than two measured rounds is 0 by definition")


def validate_memory_loaded(runs: list[MemoryRun], plots: list[str], cross_scale_settings: dict | None = None) -> None:
    for run in runs:
        check_memory_run(run)
    if "cross_scale" in plots and cross_scale_settings is not None:
        check_cross_scale_settings(runs, cross_scale_settings)

    # Overview and cross-scale need mode and scale factor.
    if not {"overview", "cross_scale"} & set(plots):
        return
    overview_keys, cross_keys = set(), set()
    for run in runs:
        name = run.directory.name
        mode, scale = run.execution_mode, run.scale_factor
        if mode is None or scale is None:
            raise ValueError(f"{name}: benchmark.execution_mode and scale_factor are required")

        # Overview: one run per mode and scale factor.
        if "overview" in plots:
            if (mode, scale) in overview_keys:
                raise ValueError(f"overview: two {mode} runs for SF {scale}; pass one run per mode and scale factor")
            overview_keys.add((mode, scale))

        # Cross-scale: one run per mode, mat_merging.into_join and scale factor.
        if "cross_scale" in plots:
            merged = run.merged_into_join
            if not isinstance(merged, bool):
                raise ValueError(f"{name}: mat_merging.into_join is not recorded")
            if (mode, scale, merged) in cross_keys:
                raise ValueError(f"cross_scale: two {mode} runs for SF {scale} and the same mat_merging; "
                                 "pass one run per mode, mat_merging and scale factor")
            cross_keys.add((mode, scale, merged))

    # Cross-scale: merged and non-merged cover the same scale factors in every mode.
    for mode in {key[0] for key in cross_keys}:
        merged_scales = {scale for key_mode, scale, merged in cross_keys if key_mode == mode and merged}
        unmerged_scales = {scale for key_mode, scale, merged in cross_keys if key_mode == mode and not merged}
        if merged_scales != unmerged_scales:
            raise ValueError(f"{mode}: merged and non-merged runs must cover the same scale factors")


def validate_memory_prepared(run: MemoryRun, plots: list[str]) -> list[str]:
    # Plans per measured round, and measured plans without a curve (no memtrack events for them).
    name = run.directory.name
    rounds, uncovered = {}, []
    for plan in run.measured_plans.values():
        rounds[plan.round] = rounds.get(plan.round, 0) + 1
        if plan.plan_id not in run.plan_curves:
            uncovered.append(f"{plan.query} round {plan.round}")

    # Uncovered plans drop out of allocation, estimate and the medians over rounds.
    if uncovered:
        warn(f"{name}: no memtrack events for {len(uncovered)} measured plan(s), left out of allocation, "
             f"estimate and medians: {', '.join(uncovered)}")

    # Drop views that need rounds or plans the run does not have; one notice each.
    kept = list(plots)
    if "mean" in kept and len([number for number in rounds if number >= 2]) < 1:
        warn(f"{name}: mean view skipped: needs measured rounds from round 2")
        kept.remove("mean")
    elif "mean" in kept and len({count for number, count in rounds.items() if number >= 2}) > 1:
        warn(f"{name}: mean view skipped: rounds have different numbers of plans")
        kept.remove("mean")
    if "timeline" in kept and not {1, 2} <= set(rounds):
        warn(f"{name}: timeline shows only the measured rounds present (rounds {sorted(rounds)[:2]})")
    return kept


def validate_prepared(counts: list[dict], min_ci_n: int, ci_requested: bool) -> None:
    # Collect the queries concerned, per run, metric and kind of problem.
    problems = {}
    for row in counts:
        where = f"{row['name']}, {row['metric']}"
        if row["n"] != row["expected"]:
            problems.setdefault((where, "unexpected observation count"), []).append(
                f"{row['query']} ({row['n']}/{row['expected']})")
        if row["role"] == "baseline" and not row["median"] > 0:
            problems.setdefault((where, "zero or missing baseline median"), []).append(row["query"])
        if ci_requested and row["n"] < min_ci_n:
            problems.setdefault((where, f"fewer than {min_ci_n} observations, CI omitted"), []).append(row["query"])

    # One notice per group.
    for (where, issue), queries in problems.items():
        warn(f"{where}: {issue}: {', '.join(queries)}")
