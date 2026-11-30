"""Critical checks. Structural problem -> raise; statistical gap -> notice."""
import json
import math

from helpers.metrics import METRICS
from helpers.notices import warn

COMPARED_METADATA = ("host", "warmup_rounds", "query_order", "variant", "plan_source", "cu_restarted_between_runs")


def is_number(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def check_structure(run: dict) -> None:
    # results.json needs metadata and a nonempty queries object.
    name = f"{run['results_path']}"
    metadata, queries = run["metadata"], run["queries"]
    if not isinstance(metadata, dict) or not isinstance(queries, dict) or not queries:
        raise ValueError(f"{name}: expected metadata and nonempty queries objects")

    # Required metadata fields are positive numbers; the round count is an integer.
    for field in ("workers_per_cu", "scale_factor", "measured_rounds"):
        if not is_number(metadata.get(field)) or metadata[field] <= 0:
            raise ValueError(f"{name}: invalid metadata.{field}")
    rounds = metadata["measured_rounds"]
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


def comparable_settings(metadata: dict, ignored: tuple = ()) -> dict:
    # Settings that must match; provenance fields and free-text notes are left out.
    settings = {key: value for key, value in metadata.items()
                if key not in ("created_at", "config_file") and key not in ignored}
    if isinstance(settings.get("experiment"), dict):
        settings["experiment"] = {key: value for key, value in settings["experiment"].items()
                                  if key not in ("notes", "reason")}
    return settings


def require_same_settings(first: dict, second: dict, context: str, ignored: tuple = ()) -> None:
    # Raise with the names of all settings that differ.
    a, b = comparable_settings(first, ignored), comparable_settings(second, ignored)
    different = [key for key in sorted(a.keys() | b.keys())
                 if json.dumps(a.get(key), sort_keys=True) != json.dumps(b.get(key), sort_keys=True)]
    if different:
        raise ValueError(f"{context}: incompatible metadata: {', '.join(different)}")


def check_pair(baseline: dict, comparison: dict, prefix: str = "") -> None:
    # Same query set and compatible workload; other metadata differences are notices.
    if baseline["queries"].keys() != comparison["queries"].keys():
        raise ValueError(f"{prefix}Experiment query sets differ")
    for field in ("workers_per_cu", "scale_factor"):
        if baseline["metadata"][field] != comparison["metadata"][field]:
            raise ValueError(f"{prefix}Incompatible {field}: "
                             f"{baseline['metadata'][field]} vs {comparison['metadata'][field]}")
    for field in COMPARED_METADATA:
        if baseline["metadata"].get(field) != comparison["metadata"].get(field):
            warn(f"{prefix}Metadata differs: {field}: {baseline['metadata'].get(field)!r} "
                 f"vs {comparison['metadata'].get(field)!r}")


def check_cross_scale(runs: list[dict], timing: dict) -> None:
    # Pairs per scale factor: each pair valid, scale factors unique, settings equal across scales.
    pairs = {}
    for first, second in zip(runs[::2], runs[1::2]):
        scale = first["metadata"]["scale_factor"]
        check_pair(first, second, prefix=f"SF {scale}: ")
        require_same_settings(first["metadata"], second["metadata"], f"SF {scale}, baseline vs comparison",
                              ignored=("optimization", "variant"))
        if scale in pairs:
            raise ValueError(f"Duplicate cross_scale scale factor: {scale}")
        pairs[scale] = (first, second)
    if len(pairs) < 2:
        raise ValueError("cross_scale needs at least two input pairs")
    reference = next(iter(pairs.values()))
    for scale, pair in pairs.items():
        for role, run, original in zip(("baseline", "comparison"), pair, reference):
            if run["queries"].keys() != original["queries"].keys():
                raise ValueError(f"SF {scale}, {role}: query sets differ across scale factors")
            require_same_settings(original["metadata"], run["metadata"],
                                  f"SF {scale}, {role} across scale factors", ignored=("scale_factor",))
    interval = timing["cross_scale"].get("scaling_interval")
    if interval is not None and any(scale not in pairs for scale in interval):
        raise ValueError("cross_scale.scaling_interval must reference scale factors present in the input pairs")


def validate_loaded(runs: list[dict], timing: dict, kind: str = "pair") -> None:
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
        if runs[0]["directory"] == runs[1]["directory"]:
            raise ValueError("Select two different experiment directories")
        check_pair(*runs)
    missing = set(timing.get("queries") or []) - runs[0]["queries"].keys()
    if missing:
        raise ValueError(f"Unknown queries: {sorted(missing)}")


def check_memory_run(run: dict) -> None:
    # Summary needs metadata and plans; the baseline is nonnegative and finite, or null.
    name = run["directory"].name
    summary = run["summary"]
    if not isinstance(summary, dict) or not isinstance(summary.get("metadata"), dict) \
            or not isinstance(summary.get("plans"), list):
        raise ValueError(f"{name}: invalid memory summary: expected metadata and plans")
    baseline = summary["metadata"].get("baseline_bytes")
    if baseline is not None and (not is_number(baseline) or baseline < 0):
        raise ValueError(f"{name}: baseline_bytes must be nonnegative and finite, or null")

    # RSS samples: required columns, nonempty, nonnegative, strictly increasing times.
    samples = run["samples"]
    if not {"timestamp_ns", "rss_bytes"} <= set(samples.columns):
        raise ValueError(f"{name}: memory_samples.csv is missing required columns")
    if samples.empty:
        raise ValueError(f"{name}: memory trace contains no RSS samples")
    if (samples["rss_bytes"] < 0).any():
        raise ValueError(f"{name}: invalid RSS in memory_samples.csv")
    if (samples["timestamp_ns"].diff().dropna() <= 0).any():
        raise ValueError(f"{name}: memory sample timestamps must increase strictly")

    # Events: required columns, known kinds, every alloc has a buffer id; dropped events are a notice.
    events = run["events"]
    if not {"t_ns", "plan", "item", "value", "kind", "alloc_id"} <= set(events.columns):
        raise ValueError(f"{name}: memtrack_events.csv is missing required columns")
    if not events["kind"].isin([0, 1, 2, 3, 4]).all():
        raise ValueError(f"{name}: unknown event kind in memtrack_events.csv")
    if ((events["kind"] == 0) & (events["alloc_id"] == 0)).any():
        raise ValueError(f"{name}: alloc event without buffer id in memtrack_events.csv")
    dropped = int(events.loc[events["kind"] == 4, "value"].sum())
    if dropped:
        warn(f"{name}: {dropped} memory events were dropped; levels are incomplete")


def run_key(run: dict) -> tuple:
    # (execution mode, scale factor) of a memory run.
    benchmark = run["summary"]["metadata"].get("benchmark", {})
    return benchmark.get("execution_mode"), benchmark.get("scale_factor")


def validate_memory_loaded(runs: list[dict], plots: list[str]) -> None:
    for run in runs:
        check_memory_run(run)

    # Overview and cross-scale need mode and scale factor.
    if not {"overview", "cross_scale"} & set(plots):
        return
    overview_keys, cross_keys = set(), set()
    for run in runs:
        name = run["directory"].name
        mode, scale = run_key(run)
        if mode is None or scale is None:
            raise ValueError(f"{name}: benchmark.execution_mode and scale_factor are required")

        # Overview: one run per mode and scale factor.
        if "overview" in plots:
            if (mode, scale) in overview_keys:
                raise ValueError(f"overview: two {mode} runs for SF {scale}; pass one run per mode and scale factor")
            overview_keys.add((mode, scale))

        # Cross-scale: one run per mode, variant and scale factor.
        if "cross_scale" in plots:
            merged = run["summary"]["metadata"]["benchmark"].get("variant", {}).get("materialize_into_join")
            if not isinstance(merged, bool):
                raise ValueError(f"{name}: variant materialize_into_join is not recorded")
            if (mode, scale, merged) in cross_keys:
                raise ValueError(f"cross_scale: two {mode} runs for SF {scale} and the same variant; "
                                 "pass one run per mode, variant and scale factor")
            cross_keys.add((mode, scale, merged))

    # Cross-scale: merged and non-merged cover the same scale factors in every mode.
    for mode in {key[0] for key in cross_keys}:
        merged_scales = {scale for key_mode, scale, merged in cross_keys if key_mode == mode and merged}
        unmerged_scales = {scale for key_mode, scale, merged in cross_keys if key_mode == mode and not merged}
        if merged_scales != unmerged_scales:
            raise ValueError(f"{mode}: merged and non-merged runs must cover the same scale factors")


def validate_memory_prepared(run: dict, plots: list[str]) -> list[str]:
    # Plans per measured round, and measured plans without a curve (no memtrack events for them).
    name = run["directory"].name
    rounds, uncovered = {}, []
    for plan in run["summary"]["plans"]:
        if not plan["warmup"] and "end_ns" in plan:
            rounds[plan["round"]] = rounds.get(plan["round"], 0) + 1
            if plan["plan_id"] not in run["curves"]["plans"]:
                uncovered.append(f"{plan['query']} round {plan['round']}")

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
