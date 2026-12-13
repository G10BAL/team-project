"""Render the two checked-in evaluation reports (optional: matplotlib)."""

import csv
from pathlib import Path

import matplotlib.pyplot as plt


ROOT = Path(__file__).resolve().parents[1] / "experiments"
MODELS = {"popularity": "Popularity", "content_based": "TF-IDF",
          "collaborative": "User kNN", "hybrid": "Hybrid"}


def plot(filename, title):
    with (ROOT / filename).open(encoding="utf-8", newline="") as stream:
        rows = {(r["scenario"], r["algorithm"]): r for r in csv.DictReader(stream)
                if r["k"] == "5"}
    fig, axes = plt.subplots(2, 2, figsize=(11, 6), layout="constrained")
    fig.suptitle(f"{title} · K = 5", fontsize=16)
    for ax, (metric, label) in zip(axes.flat, [
        ("precision_at_k", "Precision"), ("recall_at_k", "Recall"),
        ("diversity", "Diversity"), ("execution_time_ms", "Mean request time (ms, top 10)"),
    ]):
        for i, scenario in enumerate(("normal", "cold_user", "cold_item")):
            values = [float(rows[scenario, model][metric]) for model in MODELS]
            bars = ax.bar([j + (i - 1) * .26 for j in range(len(MODELS))],
                          values, width=.25, label=scenario.replace("_", " ").title(),
                          color=("#226e9c", "#e08731", "#288567")[i])
            ax.bar_label(bars, fmt="%.2g", fontsize=7, padding=2)
        ax.set_xticks(range(len(MODELS)), MODELS.values())
        ax.set_title(label)
        ax.margins(y=.22)
        ax.spines[["top", "right"]].set_visible(False)
    axes[0, 0].legend(loc="upper center", ncols=3, fontsize=8, frameon=False)
    fig.savefig((ROOT / filename).with_suffix(".png"), dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    plot("experiments_report.csv", "Synthetic tracks")
    plot("lastfm_report.csv", "Last.fm artist proxy")
