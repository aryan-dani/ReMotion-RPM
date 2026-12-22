from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


def render_evaluation_charts(report: Dict[str, Any], out_dir: Path) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    generated: List[Path] = []

    plt.rcParams.update(
        {
            "figure.facecolor": "#ffffff",
            "axes.facecolor": "#f8fafc",
            "axes.edgecolor": "#cbd5e1",
            "axes.grid": True,
            "grid.color": "#e2e8f0",
            "grid.linestyle": "--",
            "grid.alpha": 0.8,
            "font.size": 9.5,
        }
    )

    # 1. Three-Way Ablation (Raw ticks + Post-cooldown false alerts + Precision/Recall)
    ab = report["ablation"]
    labels = ["Activity-Aware\n(ReMotion Context)", "Adaptive Blind\n(Global p95)", "Naive Static\n(Resting Only)"]
    keys = ["activity_aware", "adaptive_global_p95", "naive_static"]
    colors = ["#0f766e", "#d97706", "#dc2626"]

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(13.2, 4.3), dpi=150)

    raw_vals = [ab[k]["false_ticks_mean"] for k in keys]
    raw_errs = [ab[k]["false_ticks_std"] for k in keys]
    b1 = ax1.bar(labels, raw_vals, yerr=raw_errs, capsize=3, color=colors, width=0.58)
    ax1.set_title("Raw False Trigger Ticks / Seed")
    ax1.set_ylabel("Ticks (lower is better)")
    for b in b1:
        ax1.text(b.get_x() + b.get_width() / 2.0, b.get_height() + max(10.0, max(raw_vals) * 0.03), f"{b.get_height():.1f}", ha="center", va="bottom", fontsize=8.5, fontweight="bold")

    cd_vals = [ab[k]["post_cooldown_false_alerts_mean"] for k in keys]
    cd_errs = [ab[k]["post_cooldown_false_alerts_std"] for k in keys]
    b2 = ax2.bar(labels, cd_vals, yerr=cd_errs, capsize=3, color=colors, width=0.58)
    ax2.set_title("Post-Cooldown False Alerts / Seed")
    ax2.set_ylabel("Alerts (45s cooldown applied to all)")
    for b in b2:
        ax2.text(b.get_x() + b.get_width() / 2.0, b.get_height() + max(0.8, max(cd_vals) * 0.03), f"{b.get_height():.1f}", ha="center", va="bottom", fontsize=8.5, fontweight="bold")

    x = np.arange(len(labels))
    w = 0.34
    prec = [ab[k]["tick_precision_mean"] * 100 for k in keys]
    rec = [ab[k]["event_recall_mean"] * 100 for k in keys]
    bp = ax3.bar(x - w / 2, prec, width=w, label="Precision (%)", color="#0284c7")
    br = ax3.bar(x + w / 2, rec, width=w, label="Event Recall (%)", color="#059669")
    ax3.set_xticks(x)
    ax3.set_xticklabels(labels, fontsize=8.5)
    ax3.set_ylim(0, 128)
    ax3.set_title("Precision vs Event Recall")
    ax3.legend(loc="upper center", ncol=2, fontsize=8, frameon=True)
    for b in list(bp) + list(br):
        ax3.text(b.get_x() + b.get_width() / 2.0, b.get_height() + 1.5, f"{b.get_height():.0f}%", ha="center", va="bottom", fontsize=7.8, fontweight="bold")

    fig.suptitle("5-Seed Three-Way Ablation: Value of ReMotion Activity Context", fontsize=12, fontweight="bold")
    fig.tight_layout()
    p1 = out_dir / "ablation_false_alerts.png"
    fig.savefig(p1)
    plt.close(fig)
    generated.append(p1)

    # 2. Per-Scenario Detection Metrics with 5-seed std error bars
    events = report["per_event_metrics"]
    names = [e["scenario"].replace("_", "\n") for e in events]
    ep = [e["tick_precision_mean"] * 100 for e in events]
    ep_s = [e["tick_precision_std"] * 100 for e in events]
    er = [e["tick_recall_mean"] * 100 for e in events]
    er_s = [e["tick_recall_std"] * 100 for e in events]
    ef = [e["tick_f1_mean"] * 100 for e in events]
    ef_s = [e["tick_f1_std"] * 100 for e in events]

    fig, ax = plt.subplots(figsize=(12.2, 4.6), dpi=150)
    idx = np.arange(len(names))
    w = 0.26
    ax.bar(idx - w, ep, yerr=ep_s, capsize=2, width=w, label="Precision (%)", color="#0284c7")
    ax.bar(idx, er, yerr=er_s, capsize=2, width=w, label="Tick Recall (%)", color="#0f766e")
    ax.bar(idx + w, ef, yerr=ef_s, capsize=2, width=w, label="F1 Score (%)", color="#0f172a")
    ax.set_xticks(idx)
    ax.set_xticklabels(names, fontsize=8)
    ax.set_ylim(0, 124)
    ax.set_ylabel("Percentage (%)")
    ax.set_title("Per-Scenario Tick-Level Detection Metrics (Mean +/- Std across 5 Seeds)")
    ax.legend(loc="upper center", ncol=3, fontsize=9, frameon=True)
    fig.tight_layout()
    p2 = out_dir / "per_event_metrics.png"
    fig.savefig(p2)
    plt.close(fig)
    generated.append(p2)

    # 3. Early Warning Lead Time with dual static breach lines (resting-only vs naive any-state)
    trace = report["early_warning"]["trace"]
    if trace:
        steps = [t["step"] for t in trace]
        spo2 = [t["spo2"] for t in trace]
        ews = [t["ews"] for t in trace]
        ew_step = report["early_warning"]["early_warning_step_mean"]
        naive_step = report["early_warning"]["naive_static_step_mean"]
        rest_step = report["early_warning"]["resting_static_step_mean"]

        fig, ax1 = plt.subplots(figsize=(10.5, 4.4), dpi=150)
        ax1.plot(steps, spo2, color="#0284c7", linewidth=2.0, label="Resting SpO2 (%)")
        ax1.axhline(91.5, color="#dc2626", linestyle=":", linewidth=1.3, label="Static SpO2 Alert (91.5%)")
        ax1.set_xlabel("Simulation Step (seed 42 trace)")
        ax1.set_ylabel("SpO2 (%)", color="#0284c7")
        ax1.set_ylim(88.5, 97.0)

        ax2 = ax1.twinx()
        ax2.plot(steps, ews, color="#d97706", linewidth=1.9, label="Holt EWS (0-100)")
        ax2.axhline(48, color="#d97706", linestyle="--", linewidth=1.0, alpha=0.75)
        ax2.set_ylabel("Early Warning Score", color="#d97706")
        ax2.set_ylim(0, 105)

        if ew_step is not None:
            ax1.axvline(ew_step, color="#0f766e", linestyle="--", linewidth=1.8, label=f"Early Alert (Step {ew_step:.1f})")
        if naive_step is not None:
            ax1.axvline(naive_step, color="#ea580c", linestyle="-.", linewidth=1.6, label=f"Naive Any-State Breach ({naive_step:.1f})")
        if rest_step is not None:
            ax1.axvline(rest_step, color="#dc2626", linestyle="-.", linewidth=1.8, label=f"Resting SpO2/Temp Breach ({rest_step:.1f})")

        h1, l1 = ax1.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax1.legend(h1 + h2, l1 + l2, loc="lower left", fontsize=7.8, frameon=True)
        ax1.set_title("Slow Multi-Day Deterioration (Patient-05): Early Alert vs Both Static Baselines")
        fig.tight_layout()
        p3 = out_dir / "early_warning_deterioration.png"
        fig.savefig(p3)
        plt.close(fig)
        generated.append(p3)

    return generated
