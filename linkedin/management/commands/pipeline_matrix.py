# linkedin/management/commands/pipeline_matrix.py
"""Print the funnel model for a campaign (or all campaigns).

Turns the ``DealStateTransition`` log and ``ActionLog`` effort into the linear
funnel view described in ``docs/money_as_illusion_matrix.md``:

* conversion rates between consecutive funnel stages (the transition matrix),
* the inverse funnel — required upstream volume per one completion,
* bottleneck ranking — where a 10% conversion gain pays most,
* cost breakdown — human effort per win.

Usage::

    python manage.py pipeline_matrix [--campaign NAME] [--target N]
"""

from __future__ import annotations

import math
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db.models import Avg, Count, Sum

from linkedin.pipeline.funnel import (
    FUNNEL_CHAIN,
    bottleneck_ranking,
    conversion_rates,
    inverse_funnel,
    outflow_counts,
    transition_counts,
    weakest_link,
)

# Fallback effort (seconds) per action type when ActionLog.effort_seconds is null.
DEFAULT_EFFORT_SECONDS = {"connect": 90, "follow_up": 60}


def _fmt_hours(seconds: float) -> str:
    return f"{seconds / 3600.0:.2f}h"


class Command(BaseCommand):
    help = "Print the funnel transition matrix, inverse funnel, bottleneck and cost per win."

    def add_arguments(self, parser):
        parser.add_argument("--campaign", type=str, default=None,
                            help="Filter to a campaign by name (default: all campaigns).")
        parser.add_argument("--target", type=int, default=1,
                            help="Scale the inverse funnel to N completions (default: 1).")

    # ── data gathering ────────────────────────────────────────────────

    def _resolve_campaign(self, name):
        from linkedin.models import Campaign

        if not name:
            return None
        try:
            return Campaign.objects.get(name=name)
        except Campaign.DoesNotExist:
            self.stderr.write(self.style.ERROR(f"Campaign '{name}' not found."))
            return "MISSING"

    def _transition_rows(self, campaign):
        from crm.models import DealStateTransition

        qs = DealStateTransition.objects.all()
        if campaign is not None:
            qs = qs.filter(campaign=campaign)
        return list(qs.values_list("from_state", "to_state"))

    def _cost_rows(self, campaign):
        from linkedin.models import ActionLog

        qs = ActionLog.objects.all()
        if campaign is not None:
            qs = qs.filter(campaign=campaign)
        return list(
            qs.values("action_type")
            .annotate(n=Count("id"), avg_effort=Avg("effort_seconds"))
        )

    def _deal_value(self, campaign):
        from crm.models import Deal

        qs = Deal.objects.filter(value__isnull=False)
        if campaign is not None:
            qs = qs.filter(campaign=campaign)
        agg = qs.aggregate(n=Count("id"), total=Sum("value"), avg=Avg("value"))
        return agg

    # ── main ──────────────────────────────────────────────────────────

    def handle(self, *args, **options):
        campaign = self._resolve_campaign(options["campaign"])
        if campaign == "MISSING":
            return
        target = max(1, options["target"])

        rows = self._transition_rows(campaign)
        if not rows:
            self.stdout.write(
                "\nNo state transitions recorded yet. They accumulate as Deals move\n"
                "through the pipeline (and one is logged per Deal creation).\n"
            )
            return

        counts = transition_counts(rows)
        rates = conversion_rates(counts)
        needed = inverse_funnel(rates)
        wins = sum(n for (f, t), n in counts.items() if t == "Completed")

        label = campaign.name if campaign is not None else "ALL campaigns"
        self.stdout.write(f"\n  Pipeline matrix — {label}")
        self.stdout.write("  " + "─" * 60)

        # 1. Transition matrix (observed counts + row-normalised rate)
        self.stdout.write("\n  1) Transitions (from → to : count, row-rate)\n")
        out = outflow_counts(counts)
        for (src, dst), n in sorted(counts.items(), key=lambda kv: (-kv[1])):
            rate = n / out[src] if out.get(src) else 0.0
            self.stdout.write(
                f"     {(src or '(entry)'):<16} → {dst:<16} {n:>5}   {rate:6.1%}"
            )

        # 2. Conversion rates along the canonical chain
        self.stdout.write("\n  2) Chain conversion rates\n")
        for src, dst in zip(FUNNEL_CHAIN, FUNNEL_CHAIN[1:]):
            r = rates.get((src, dst), 0.0)
            bar = "OFF" if r == 0 else f"{r:6.1%}"
            self.stdout.write(f"     {src:<16} → {dst:<16} {bar}")

        # 3. Inverse funnel
        self.stdout.write(f"\n  3) Inverse funnel — per {target} completed deal(s)\n")
        for stage in FUNNEL_CHAIN:
            v = needed.get(stage, math.inf)
            shown = "∞ (chain broken)" if not math.isfinite(v) else f"{v * target:,.2f}"
            self.stdout.write(f"     {stage:<16} {shown}")

        # 4. Bottleneck ranking
        self.stdout.write("\n  4) Bottleneck ranking — a 10% gain here cuts top-of-funnel load by\n")
        for src, dst, pct in bottleneck_ranking(rates):
            self.stdout.write(f"     {src:<16} → {dst:<16} {pct:5.1f}%")
        ws, wd, wr = weakest_link(rates)
        self.stdout.write(
            f"     weakest link (lowest absolute rate): {ws} → {wd} @ {wr:.1%}\n"
        )

        # 5. Cost breakdown + money
        self._print_cost(campaign, wins)

    def _print_cost(self, campaign, wins):
        cost_rows = self._cost_rows(campaign)
        self.stdout.write("\n  5) Cost & money\n")
        if wins == 0:
            self.stdout.write("     no completed deals yet — cost per win undefined\n")
        else:
            total_seconds = 0.0
            for row in sorted(cost_rows, key=lambda r: r["action_type"]):
                at = row["action_type"]
                avg = row["avg_effort"] or DEFAULT_EFFORT_SECONDS.get(at, 60)
                per_win = row["n"] / wins
                secs = per_win * avg
                total_seconds += secs
                self.stdout.write(
                    f"     {at:<12} {per_win:7.2f}/win  @ {avg:6.0f}s  = {secs/3600:6.2f}h"
                )
            self.stdout.write(f"     {'TOTAL':<12} {'':>7}  {'':>8}  = {_fmt_hours(total_seconds)} per win")

        agg = self._deal_value(campaign)
        if agg["n"]:
            self.stdout.write(
                f"\n     deal value: n={agg['n']}  avg={agg['avg']:.2f}  "
                f"total={agg['total']:.2f}"
            )
            if wins:
                self.stdout.write(f"     (list value per win ≈ {Decimal(agg['total']) / wins:.2f})")
        else:
            self.stdout.write("     no Deal.value set — set it on closed deals to enable revenue math")
