"""Metrics shared by validation, preparation and rendering: timing metrics and the memory cross-scale figures."""

METRICS = {
    "total_response_time": {"label": "Response time", "unit": "s"},
    "plan_duration": {"label": "Plan duration", "unit": "s"},
    "operator_work": {"label": "Operator work", "unit": "s"},
}

# Memory cross-scale: metrics of a plan's estimate curve per round, and views that turn them into matrix cells.
CROSS_SCALE_METRICS = ("peak", "integral", "average")
CROSS_SCALE_VIEWS = ("relative", "absolute", "spread")


def cross_scale_figures(cross_scale_settings: dict) -> list[tuple[str, str]]:
    # (metric, view) of every figure: the cross product of the configured metrics and views.
    return [(metric, view) for metric in cross_scale_settings["metrics"] for view in cross_scale_settings["views"]]
