"""Memory figures: prepared arrays in, matplotlib figure out. No computation, no file I/O."""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LogNorm, Normalize, SymLogNorm, TwoSlopeNorm
import numpy as np

from helpers.naming import query_label

# All figures of a batch are kept open until they are published.
plt.rcParams["figure.max_open_warning"] = 0

OVERVIEW_METRICS = (("retained", "Footprint (sum of retained output bytes)", "C2"),
                    ("peak", "Peak requested capacity (upper bound)", "C3"))
CROSS_UNITS = {"peak": "MiB", "integral": "MiB·s", "average": "MiB"}
CROSS_TITLES = {
    "peak": ("Peak estimated memory", "peak of the plan"),
    "integral": ("Estimated memory integral", "integral over the plan window"),
    "average": ("Average estimated memory", "integral / plan duration"),
}
# view -> colormap; colour scaling (norm class, extra options); light point of the colormap (0..1, where dark text
# stays readable); cell text formats for values below and from 10; colour-bar label; figure title; colour-bar extension.
CROSS_VIEW_STYLES = {
    "relative": {"cmap": "RdBu_r", "norm": (TwoSlopeNorm, {"vcenter": 0}), "light": 0.5,
                 "formats": ("{:+.1f}%", "{:+.1f}%"), "colorbar_label": "Deviation (%) · colors clipped at limits",
                 "title": "{title}: merged vs non-merged materialization (median over rounds; {definition})\n"
                          "Negative (blue) = merged uses less; positive (red) = merged uses more",
                 "extend": "both"},
    "absolute": {"cmap": "RdBu_r", "norm": (SymLogNorm, {"linthresh": 1.0}), "light": 0.5,
                 "formats": ("{:+.1f}", "{:+,.0f}"), "colorbar_label": "Merged − non-merged ({unit}) · symmetric log scale",
                 "title": "{title}: merged − non-merged materialization, absolute (median over rounds; {definition})\n"
                          "Values in {unit}. Negative (blue) = merged uses less; positive (red) = merged uses more",
                 "extend": "neither"},
    "spread": {"cmap": "Reds", "norm": (Normalize, {}), "light": 0.0,
               "formats": ("{:.1f}%", "{:.1f}%"), "colorbar_label": "Spread (%) · colors clipped at limit",
               "title": "{title}: spread over the measured rounds, (max − min) / median ({definition})\n"
                        "n = measured rounds per run; the range grows with n",
               "extend": "max"},
}


def render_memory(data: dict):
    # Top: RSS above baseline, allocation and estimate, in one panel or (stacked) one panel each; bottom: plans per query.
    trace, stacked = data["trace"], data["stacked"]
    queries = list(dict.fromkeys(bar.query for bar in trace.plans))
    lane_by_query = {query: lane for lane, query in enumerate(queries)}
    series = [("CU RSS above session baseline", "C0", trace.rss, "default"),
              ("Allocation (requested capacity; outputs + temporaries, all plans)", "C3", trace.allocation,
               "steps-post"),
              ("Estimate (outputs ramp from alloc to final size; temporaries + frees as steps)", "C2",
               trace.estimate, "default")]
    present = [serie for serie in series if serie[2] is not None]
    panels = len(present) if stacked else 1
    figure, axes = plt.subplots(panels + 1, 1, sharex=True, figsize=(14, 4 + 2.5 * panels),
                                gridspec_kw={"height_ratios": [2] * panels + [1 if panels == 1 else 2]})
    *tops, lanes = axes
    for extra in tops[1:]:
        extra.sharey(tops[0])

    # Break the curves where the sampling had a gap.
    t = trace.t
    cut = np.where(np.diff(t) > data["max_gap_s"])[0] + 1
    for index, (label, color, values, drawstyle) in enumerate(present):
        top = tops[index if stacked else 0]
        if values is trace.rss:
            top.plot(np.insert(t, cut, np.nan), np.insert(values, cut, np.nan), color=color, linewidth=0.8,
                     label=label)
            if trace.rss_band is not None:
                top.fill_between(t, *trace.rss_band, color=color, alpha=0.15, label="RSS min to max over rounds")
        else:
            top.plot(t, values, drawstyle=drawstyle, color=color, linewidth=0.8, label=label)
    for top in tops:
        top.set(ylabel="MiB")
        top.legend(loc="upper left")
    tops[0].set_title(data["title"])

    # Lanes: one bar per plan (faded for warmup), black segments for operators.
    for query, start, end, warmup in trace.plans:
        lane = lane_by_query[query]
        lanes.broken_barh([(start, end - start)], (lane - 0.35, 0.7), facecolors=f"C{lane % 10}",
                          alpha=0.3 if warmup else 0.7)
    for query, start, end in trace.operators:
        if query in lane_by_query:
            lanes.plot([start, end], [lane_by_query[query]] * 2, color="black", linewidth=0.6, alpha=0.5)
    lanes.set_yticks(range(len(queries)), queries, fontsize=7)
    lanes.set(xlabel="Seconds", title="Plans by query; black segments: operators")
    if not trace.plans:
        lanes.text(0.5, 0.5, "No completed plan intervals", transform=lanes.transAxes, ha="center")
    figure.tight_layout()
    return figure


def render_overview(data: dict):
    # Three panels: absolute footprint heatmap, both metrics at the largest scale factor, scaling ratio.
    runs, scale_factors, queries = data["runs"], data["scale_factors"], data["queries"]
    labels = [query_label(query) for query in queries]
    y = np.arange(len(queries))
    figure, (heat, absolute, scaling) = plt.subplots(1, 3, figsize=(22, 0.6 * len(queries) + 3.5), sharey=True,
                                                      gridspec_kw={"width_ratios": [1.1, 1.3, 1.3]})

    # Panel 1: footprint per query and scale factor, with the absolute value in every cell.
    grid = np.array([[runs[scale].get(query, {}).get("retained", np.nan) for scale in scale_factors]
                     for query in queries]) / 1024
    image = heat.imshow(grid, aspect="auto", cmap="Blues", norm=LogNorm(
        vmin=np.nanmin(grid[grid > 0]) if (grid > 0).any() else 1e-3, vmax=np.nanmax(grid)))
    for row in range(len(queries)):
        for column in range(len(scale_factors)):
            value = grid[row, column]
            if np.isfinite(value):
                dark = image.norm(value) > 0.55
                heat.text(column, row, f"{value:.2f} GiB" if value >= 0.01 else f"{value * 1024:.1f} MiB",
                          ha="center", va="center", fontsize=9, color="white" if dark else "black")
    heat.set_xticks(range(len(scale_factors)), [f"SF {scale}" for scale in scale_factors])
    heat.set_yticks(y, labels)
    heat.set_title("Footprint of a plan (absolute)", loc="left", fontweight="bold")
    heat.set_xlabel("Sum of the bytes the operators retain (median over rounds)")

    # Panel 2: both metrics side by side at the largest scale factor (absolute, log axis).
    largest = scale_factors[-1]
    offsets = np.linspace(-0.15, 0.15, len(OVERVIEW_METRICS))
    for offset, (key, label, color) in zip(offsets, OVERVIEW_METRICS):
        values = [runs[largest].get(query, {}).get(key, np.nan) / 1024 for query in queries]
        absolute.scatter(values, y + offset, color=color, s=40, label=label, zorder=3)
    absolute.set_xscale("log")
    absolute.grid(axis="x", alpha=0.3)
    absolute.set_title(f"Metrics compared at SF {largest} (absolute)", loc="left", fontweight="bold")
    absolute.set_xlabel("GiB (log scale)")
    absolute.legend(loc="lower left", fontsize=8)

    # Panel 3: growth between the two largest scale factors; a ratio equal to the scale ratio is linear.
    if data["ratios"]:
        low, high = scale_factors[-2], scale_factors[-1]
        for offset, (key, label, color) in zip(offsets, OVERVIEW_METRICS):
            scaling.scatter(data["ratios"][key], y + offset, color=color, s=40, zorder=3)
        scaling.axvline(high / low, color="black", linestyle="--", label=f"Linear scaling ({high / low:g}x)")
        scaling.grid(axis="x", alpha=0.3)
        scaling.legend(loc="lower right", fontsize=8)
        scaling.set_title(f"Growth from SF {low} to SF {high} (relative)", loc="left", fontweight="bold")
        scaling.set_xlabel(f"Value at SF {high} / value at SF {low}")
    else:
        scaling.text(0.5, 0.5, "Needs two scale factors", transform=scaling.transAxes, ha="center")
    heat.set_ylim(len(queries) - 0.5, -0.5)  # first query at the top, shared by all panels
    figure.suptitle(f"{data['mode'].capitalize()} execution: memory of a query plan", fontsize=14, fontweight="bold")
    figure.tight_layout()
    return figure


def render_cross_scale(data: dict):
    # One matrix per panel, query by scale factor; everything view-specific comes from CROSS_VIEW_STYLES.
    style = CROSS_VIEW_STYLES[data["view"]]
    title, definition = CROSS_TITLES[data["metric"]]
    unit = CROSS_UNITS[data["metric"]]
    panels = data["panels"]
    queries = list(panels[0][1].index)
    lower, upper = data["limits"]

    # Colours of the view; cells without data stay grey.
    cmap = plt.get_cmap(style["cmap"]).copy()
    cmap.set_bad("#eeeeee")
    norm_class, norm_options = style["norm"]
    norm = norm_class(vmin=lower, vmax=upper, **norm_options)
    small_format, large_format = style["formats"]
    light = style["light"]
    figure, axes = plt.subplots(1, len(panels), figsize=(5.5 * len(panels) + 1.5, max(5, 0.48 * len(queries) + 2.5)),
                                sharey=True, squeeze=False)
    axes = axes[0]

    # Cells with their value; white text where the colour is far from the colormap's light point.
    for axis, (panel_title, matrix) in zip(axes, panels):
        values = matrix.to_numpy(dtype=float)
        image = axis.imshow(np.ma.masked_invalid(values), aspect="auto", cmap=cmap, norm=norm)
        axis.set_xticks(range(len(matrix.columns)), [f"SF {scale}" for scale in matrix.columns])
        axis.set_yticks(range(len(queries)), [query.removesuffix(".pb") for query in queries])
        for row in range(len(queries)):
            for column in range(len(matrix.columns)):
                value = values[row, column]
                text, dark_cell = "N/A", False
                if np.isfinite(value):
                    text = (small_format if abs(value) < 10 else large_format).format(value)
                    dark_cell = abs(float(norm(value)) - light) > 0.6 * max(light, 1 - light)
                axis.text(column, row, text, ha="center", va="center", color="white" if dark_cell else "#17212b")
        axis.set_title(panel_title)

    # Colour bar and title; the operator line only when selected operators are measured instead of the plan.
    colorbar_label = style["colorbar_label"].format(unit=unit)
    figure_title = style["title"].format(title=title, definition=definition, unit=unit)
    if data["operator_kinds"]:
        figure_title += f"\nOperators: {', '.join(data['operator_kinds'])} (sum of their estimate curves)"
    figure.colorbar(image, ax=list(axes), fraction=0.03, pad=0.02, extend=style["extend"]).set_label(colorbar_label)
    figure.suptitle(figure_title)
    return figure
