"""Timing figures: prepared arrays in, matplotlib figure out. No computation, no file I/O."""
import math
import textwrap

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import TwoSlopeNorm
from matplotlib.ticker import EngFormatter, MaxNLocator, MultipleLocator, PercentFormatter
import numpy as np

from helpers.metrics import METRICS

COLORS = ("tab:blue", "tab:orange")
METRIC_STYLES = dict(zip(METRICS, (("tab:blue", "o", 70), ("tab:orange", "D", 38), ("tab:purple", "^", 50))))

# All figures of a batch are kept open until they are published.
plt.rcParams["figure.max_open_warning"] = 0


def add_caption(figure, lines: list[str]) -> None:
    # Wrap the caption and extend the figure below its existing layout.
    width, height = figure.get_size_inches()
    wrapped = [part for line in lines for part in textwrap.wrap(line, width=max(40, int(width * 17)), break_long_words=True)]
    footer_height = .25 + .13 * len(wrapped)
    total_height = height + footer_height
    factor, offset = height / total_height, footer_height / total_height

    # Figure-level legends need their anchors captured before the resize.
    legend_boxes = [(legend, legend.get_bbox_to_anchor().transformed(figure.transFigure.inverted()))
                    for legend in figure.legends]
    figure.set_size_inches(width, total_height)
    for axis in figure.axes:
        x, y, w, h = axis.get_position().bounds
        axis.set_position((x, offset + factor * y, w, factor * h))
    for text in figure.texts:
        x, y = text.get_position()
        text.set_position((x, offset + factor * y))
    for legend, box in legend_boxes:
        legend.set_bbox_to_anchor((box.x0, offset + factor * box.y0, box.width, factor * box.height), transform=figure.transFigure)
    figure.text(.015, .08 / total_height, "\n".join(wrapped), ha="left", va="bottom", fontsize=7, family="monospace", linespacing=1.25)


def render_change_ci(data: dict):
    table, queries = data["table"], data["queries"]
    fig, ax = plt.subplots(figsize=(12, max(5, len(queries) * .52 + 2)))
    ax.axvspan(-2, 2, color="grey", alpha=.12)
    ax.axvline(0, color="black", linewidth=.8)

    # Dot for the observed change; interval and label per query.
    for i, (query, row) in enumerate(table.iterrows()):
        if math.isfinite(row["percent"]):
            ax.plot(row["percent"], i, "o", color="tab:blue", zorder=3)
        if row["status"] == "ok":
            # Percentile intervals need not contain the point estimate, so draw the endpoints directly.
            ax.hlines(i, row["ci_low"], row["ci_high"], color="tab:blue", linewidth=2)
            ax.vlines([row["ci_low"], row["ci_high"]], i - .10, i + .10, color="tab:blue")
            label = f'{row["percent"]:+.2f}% [{row["ci_low"]:+.2f}, {row["ci_high"]:+.2f}]'
        elif row["status"] == "too_few_observations":
            label = f'{row["percent"]:+.2f}% (CI omitted: too few observations)'
        else:
            label = f'CI unavailable: {row["status"].replace("_", " ")}'
        ax.text(1.02, i, label, transform=ax.get_yaxis_transform(), va="center", fontsize=8)
    ax.set_yticks(range(len(queries)), [f'{q.removesuffix(".pb")} (n={int(table.loc[q, "baseline_n"])}/{int(table.loc[q, "comparison_n"])})' for q in queries])
    ax.invert_yaxis()
    ax.set_xlabel("Change between timing medians (%) · negative = faster")
    ax.set_title(data["title"])
    ax.grid(axis="x", alpha=.2)
    ax.margins(x=.1)
    fig.text(.5, .02,
             f'Dot: observed median change · Line: {data["confidence"]:.0%} percentile-bootstrap CI · {data["resamples"]:,} resamples · Shading: ±2% tolerance\n'
             'Exploratory: assumes independent samples; excludes between-session variation and execution-order bias',
             ha="center", fontsize=9)
    fig.tight_layout(rect=(0, .07, .78, 1))
    add_caption(fig, data["caption"])
    return fig


def render_rounds(data: dict):
    panels = data["panels"]
    columns = min(3, len(panels))
    rows = math.ceil(len(panels) / columns)
    fig, axes = plt.subplots(rows, columns, figsize=(5 * columns, 3.5 * rows), squeeze=False)
    for ax, panel in zip(axes.flat, panels):
        reference = panel["reference"]
        ax.set_title(panel["query"].removesuffix(".pb"))
        ax.set_ylabel("Change from baseline median")
        ax.yaxis.set_major_formatter(PercentFormatter(xmax=100))
        if not math.isfinite(reference) or reference <= 0:
            ax.text(.5, .5, "Unavailable: missing or zero baseline median",
                    transform=ax.transAxes, ha="center", va="center", wrap=True)
            continue

        # Shaded tolerance band, one dashed median line and one round-by-round line per run.
        ax.axhspan(-2, 2, color="grey", alpha=.12)
        for i, series in enumerate(panel["series"]):
            if series["n"]:
                ax.axhline(series["median_percent"], color=COLORS[i], linestyle="--", linewidth=1, alpha=.8)
            ax.plot(series["rounds"], series["percent"], marker="o", markersize=3, color=COLORS[i],
                    label=f'{series["label"]} (n={series["n"]})')
            ax.set_xlabel("Measured round")
            ax.xaxis.set_major_locator(MaxNLocator(integer=True))
            ax.legend(fontsize=8)
        ax.set_title(f'{panel["query"].removesuffix(".pb")}\n{panel["baseline_label"]} median: {EngFormatter(unit="s", places=3)(reference)}', fontsize=10)
        ax.grid(axis="y", alpha=.2)
    for ax in list(axes.flat)[len(panels):]:
        ax.set_visible(False)
    fig.suptitle(data["title"])
    fig.text(.5, .02, "Shared reference: baseline median · Dashed lines: plan-type medians · Shading: ±2% relevance threshold (not a confidence interval)", ha="center", fontsize=9)
    fig.tight_layout(rect=(0, .05, 1, .96))
    add_caption(fig, data["caption"])
    return fig


def render_metric_comparison(data: dict):
    queries, metrics, percent = data["queries"], data["metrics"], data["percent"]
    fig, ax = plt.subplots(figsize=(12, max(5, len(queries) * .5 + 2)))
    ax.axvspan(-2, 2, color="grey", alpha=.12)

    # A grey line spans the metrics of each query.
    for i in range(len(queries)):
        finite = [percent[metric][i] for metric in metrics if math.isfinite(percent[metric][i])]
        if finite:
            ax.hlines(i, min(finite), max(finite), color="grey", linewidth=1.5, zorder=2)
        if len(finite) != len(metrics):
            ax.annotate("missing metric(s)", (1, i), xycoords=("axes fraction", "data"), xytext=(5, 0), textcoords="offset points", fontsize=8, va="center")

    # Different shapes and sizes keep nearly identical values visible.
    for metric in metrics:
        color, marker, size = METRIC_STYLES[metric]
        ax.scatter(percent[metric], range(len(queries)), color=color, marker=marker,
                   s=size, label=METRICS[metric]["label"], zorder=3, edgecolors="white", linewidths=.5)
    ax.set_yticks(range(len(queries)), [query.removesuffix(".pb") for query in queries])
    ax.invert_yaxis()
    ax.axvline(0, color="black", linewidth=.8)
    ax.set_xlabel("Change between timing medians (%) · negative = lower / faster")
    ax.set_title(f'Metric comparison: {data["comparison_label"]} vs {data["baseline_label"]}')
    ax.grid(axis="x", alpha=.2)
    ax.grid(axis="y", alpha=.1)
    ax.margins(x=.15)
    ax.legend(loc="upper center", bbox_to_anchor=(.5, -.09), ncol=len(metrics), fontsize=9)
    fig.text(.5, .02, "Dots: percentage changes between timing medians · Lines: span between metrics · Shading: ±2% tolerance", ha="center", fontsize=9)
    fig.tight_layout(rect=(0, .06, 1, 1))
    add_caption(fig, data["caption"])
    return fig


def render_metric_relationships(data: dict):
    metrics, panels = data["metrics"], data["panels"]
    count = len(panels[0]["labels"])
    fig, axes = plt.subplots(1, 2, figsize=(16, max(6, count * .5 + 2)), sharex=True)
    for ax, panel in zip(axes, panels):
        positions = panel["positions"]

        # A grey line spans the metrics of each query.
        for i in range(count):
            finite = [positions[metric][i] for metric in metrics if math.isfinite(positions[metric][i])]
            if finite:
                ax.hlines(i, min(finite), max(finite), color="grey", linewidth=1.5, zorder=2)
            if len(finite) != len(metrics):
                ax.annotate("unavailable metric(s)", (1, i), xycoords=("axes fraction", "data"), xytext=(-4, 0), textcoords="offset points", ha="right", va="center", fontsize=7)
        for metric in metrics:
            color, marker, size = METRIC_STYLES[metric]
            ax.scatter(positions[metric], range(count), color=color, marker=marker,
                       s=size, label=METRICS[metric]["label"], zorder=3, edgecolors="white", linewidths=.5)
        ax.set_yticks(range(count), panel["labels"])
        ax.invert_yaxis()
        ax.axvline(0, color="black", linewidth=.8)
        ax.axvspan(-2, 2, color="grey", alpha=.12)
        ax.grid(axis="x", alpha=.2)
        ax.grid(axis="y", alpha=.1)
        ax.margins(x=.15)
        ax.set_title(panel["title"])
        ax.set_xlabel("Difference from own median plan duration (%)")
        ax.xaxis.set_major_formatter(PercentFormatter(xmax=100))
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", bbox_to_anchor=(.5, .04), ncol=len(metrics))
    fig.suptitle("Metric relationships within each plan type")
    fig.text(.5, .015, "Markers: ratios of metric medians · Query labels: absolute median plan duration · Shading: ±2% tolerance", ha="center", fontsize=9)
    fig.tight_layout(rect=(0, .1, 1, .96))
    add_caption(fig, data["caption"])
    return fig


def render_duration_exceedance(data: dict):
    queries, panels = data["queries"], data["panels"]
    maximum = max(1, *(max(panel["counts"]) for panel in panels))
    fig, axes = plt.subplots(1, 2, figsize=(15, max(5, len(queries) * .45 + 2)), sharex=True)
    for ax, panel, color in zip(axes, panels, COLORS):
        ax.barh(range(len(queries)), panel["counts"], color=color, height=.6)
        for i, (count, total) in enumerate(zip(panel["counts"], panel["totals"])):
            label = f"{count}/{total} ({100 * count / total:.1f}%)" if total else "unavailable (no complete rounds)"
            ax.annotate(label, (count, i), xytext=(5, 0), textcoords="offset points", va="center", fontsize=9)
        ax.set_yticks(range(len(queries)), [q.removesuffix(".pb") for q in queries])
        ax.invert_yaxis()
        ax.set_xlim(0, maximum * 1.35 + 1)
        ax.xaxis.set_major_locator(MultipleLocator(max(1, math.ceil(maximum / 5))))
        ax.set_xlabel("Number of rounds")
        ax.set_title(panel["title"])
        ax.grid(axis="x", alpha=.2)
        ax.set_axisbelow(True)
    fig.suptitle("Rounds where plan duration exceeds operator work")
    fig.text(.5, .025, "Strict comparison within each round · Labels: count / rounds with both metrics (relative frequency) · No 2% tolerance applied", ha="center", fontsize=9)
    fig.tight_layout(rect=(0, .06, 1, .96))
    add_caption(fig, data["caption"])
    return fig


def render_cross_scale(data: dict):
    queries, scales, heat = data["queries"], data["scales"], data["heat"]
    lower, upper = data["color_limits"]
    low, high = data["interval"]
    expected = high / low
    labels = [q.removesuffix(".pb") for q in queries]
    fig, (left, right) = plt.subplots(1, 2, figsize=(14, max(5, .48 * len(queries) + 2)),
                                     gridspec_kw={"width_ratios": [max(1, len(scales) / 3), 1.2]})

    # Left: heatmap of percent changes per query and scale factor.
    cmap = plt.get_cmap("RdBu_r").copy()
    cmap.set_bad("#eeeeee")
    heatmap = left.imshow(np.ma.masked_invalid(heat), aspect="auto", cmap=cmap,
                          norm=TwoSlopeNorm(vmin=lower, vcenter=0, vmax=upper))
    colorbar = fig.colorbar(heatmap, ax=left, fraction=.035, pad=.025, extend="both")
    colorbar.set_label("Change (%) · colors clipped at limits")
    left.set_xticks(range(len(scales)), [f"SF {sf:g}" for sf in scales])
    left.set_yticks(range(len(queries)), labels)
    for row in range(len(queries)):
        for column in range(len(scales)):
            value = heat[row, column]
            text = f"{value:+.1f}%" if np.isfinite(value) else "N/A"
            left.text(column, row, text, ha="center", va="center",
                      color="white" if np.isfinite(value) and (value > .6 * upper or value < .6 * lower) else "#17212b")
    left.set_title(data["heat_title"])
    left.set_xlabel("Percentage change between timing medians\nNegative (blue) = lower; positive (red) = higher")

    # Right: scaling ratios of both runs against the linear-scaling line.
    positions = np.arange(len(queries))
    plotted = [expected]
    for i, offset in enumerate((-.13, .13)):
        ratios = data["ratios"][i]
        for row, ratio in enumerate(ratios):
            if math.isfinite(ratio):
                right.annotate(f"{ratio:.2f}×", (ratio, row + offset), xytext=(6, 0),
                               textcoords="offset points", va="center", fontsize=8, color=COLORS[i])
            else:
                right.text(.99, row + offset, f'{data["labels"][i]}: N/A', transform=right.get_yaxis_transform(),
                           ha="right", va="center", fontsize=8, color=COLORS[i])
        right.scatter(ratios, positions + offset, color=COLORS[i], label=data["labels"][i], s=40)
        plotted.extend(value for value in ratios if math.isfinite(value))
    right.axvline(expected, color="#555555", linestyle="--", linewidth=1.2, label=f"Linear scaling ({expected:g}×)")
    span = max(max(plotted) - min(plotted), .1 * max(plotted), .1)
    right.set_xlim(min(plotted) - .12 * span, max(plotted) + .4 * span)
    right.set_yticks(positions, labels)
    right.set_ylim(len(queries) - .5, -.5)
    right.set_title(f"Scaling from SF {low:g} to SF {high:g}")
    right.set_xlabel(f"Median {METRICS[data['metric']]['label'].lower()}: SF {high:g} / SF {low:g}\n"
                     "Further right = larger runtime multiplier")
    right.grid(axis="x", alpha=.2)
    right.legend(loc="lower center", bbox_to_anchor=(.5, 1.07), ncol=3, fontsize=8)
    fig.suptitle(f"{METRICS[data['metric']]['label']} across scale factors · {data['mode']} · {data['workers']} workers")
    fig.text(.5, .015, "Left: percentage changes between medians · "
             "Right: ratios of medians · N/A: missing data or zero denominator", ha="center", fontsize=9)
    fig.tight_layout(rect=(0, .055, 1, .90))
    add_caption(fig, data["caption"])
    return fig
