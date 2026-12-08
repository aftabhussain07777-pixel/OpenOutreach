# tests/test_pipeline_matrix.py
"""Tests for the funnel model: pure math, transition recording, and the command."""
from io import StringIO

import pytest
from django.core.management import call_command

from linkedin.pipeline.funnel import (
    FUNNEL_CHAIN,
    bottleneck_ranking,
    conversion_rates,
    inverse_funnel,
    outflow_counts,
    transition_counts,
    weakest_link,
)


class TestFunnelMath:
    COUNTS = {
        ("Qualified", "Ready to Connect"): 50,
        ("Qualified", "Failed"): 50,
        ("Ready to Connect", "Pending"): 25,
        ("Ready to Connect", "Failed"): 25,
        ("Pending", "Connected"): 10,
        ("Pending", "Failed"): 15,
        ("Connected", "Completed"): 5,
        ("Connected", "Failed"): 5,
    }

    def test_transition_counts_aggregates(self):
        rows = [("Qualified", "Failed"), ("Qualified", "Failed"), ("", "Qualified")]
        counts = transition_counts(rows)
        assert counts[("Qualified", "Failed")] == 2
        assert counts[("", "Qualified")] == 1

    def test_outflow_counts(self):
        out = outflow_counts(self.COUNTS)
        assert out["Qualified"] == 100
        assert out["Pending"] == 25

    def test_conversion_rates(self):
        rates = conversion_rates(self.COUNTS)
        assert rates[("Qualified", "Ready to Connect")] == pytest.approx(0.5)
        assert rates[("Ready to Connect", "Pending")] == pytest.approx(0.5)
        assert rates[("Pending", "Connected")] == pytest.approx(10 / 25)
        assert rates[("Connected", "Completed")] == pytest.approx(0.5)

    def test_inverse_funnel_exact(self):
        needed = inverse_funnel(conversion_rates(self.COUNTS))
        assert needed["Completed"] == 1
        assert needed["Connected"] == pytest.approx(2)
        assert needed["Pending"] == pytest.approx(5)
        assert needed["Ready to Connect"] == pytest.approx(10)
        assert needed["Qualified"] == pytest.approx(20)

    def test_inverse_funnel_zero_rate_is_infinite(self):
        needed = inverse_funnel(conversion_rates({}))
        assert needed["Qualified"] == float("inf")

    def test_bottleneck_ranking_ranks_something(self):
        ranked = bottleneck_ranking(conversion_rates(self.COUNTS))
        assert len(ranked) == len(FUNNEL_CHAIN) - 1
        # every link has the same relative leverage in a pure chain
        assert all(pct >= 0 for *_pair, pct in ranked)

    def test_weakest_link(self):
        src, dst, rate = weakest_link(conversion_rates(self.COUNTS))
        assert (src, dst) == ("Pending", "Connected")
        assert rate == pytest.approx(10 / 25)


@pytest.mark.django_db
class TestTransitionRecording:
    def test_create_records_entry_transition(self, fake_session):
        from crm.models import Deal, DealStateTransition, Lead
        from linkedin.db.deals import _create_deal
        from linkedin.enums import ProfileState

        lead = Lead.objects.create(public_identifier="p1",
                                   linkedin_url="https://x/in/p1/")
        deal = _create_deal(lead=lead, state=ProfileState.QUALIFIED, session=fake_session)

        tr = DealStateTransition.objects.get(deal=deal)
        assert tr.from_state == ""
        assert tr.to_state == "Qualified"
        assert tr.campaign == fake_session.campaign

    def test_set_profile_state_records_change(self, fake_session):
        from crm.models import DealStateTransition, Lead
        from linkedin.db.deals import set_profile_state
        from linkedin.db.leads import promote_lead_to_deal
        from linkedin.enums import ProfileState

        lead = Lead.objects.create(public_identifier="p2",
                                   linkedin_url="https://x/in/p2/")
        promote_lead_to_deal(fake_session, "p2")
        set_profile_state(fake_session, "p2", ProfileState.READY_TO_CONNECT.value)

        tr = DealStateTransition.objects.filter(deal__lead=lead).order_by("created_at").last()
        assert tr.from_state == "Qualified"
        assert tr.to_state == "Ready to Connect"

    def test_unchanged_state_records_nothing(self, fake_session):
        from crm.models import DealStateTransition, Lead
        from linkedin.db.deals import set_profile_state
        from linkedin.db.leads import promote_lead_to_deal
        from linkedin.enums import ProfileState

        Lead.objects.create(public_identifier="p3", linkedin_url="https://x/in/p3/")
        promote_lead_to_deal(fake_session, "p3")
        before = DealStateTransition.objects.count()
        set_profile_state(fake_session, "p3", ProfileState.QUALIFIED.value)
        assert DealStateTransition.objects.count() == before


@pytest.mark.django_db
class TestPipelineMatrixCommand:
    def _seed(self, fake_session):
        from linkedin.db.deals import set_profile_state
        from linkedin.db.leads import promote_lead_to_deal
        from crm.models import Lead
        from linkedin.enums import ProfileState

        for i, path in enumerate(
            [ProfileState.READY_TO_CONNECT, ProfileState.PENDING,
             ProfileState.CONNECTED, ProfileState.COMPLETED]
        ):
            pid = f"cmd{i}"
            Lead.objects.create(public_identifier=pid, linkedin_url=f"https://x/in/{pid}/")
            promote_lead_to_deal(fake_session, pid)
            set_profile_state(fake_session, pid, path.value)

    def test_command_runs_and_prints_sections(self, fake_session):
        from crm.models import Deal, Outcome
        self._seed(fake_session)

        out = StringIO()
        call_command("pipeline_matrix", stdout=out)
        text = out.getvalue()

        assert "Inverse funnel" in text
        assert "Bottleneck ranking" in text
        assert "Chain conversion rates" in text

    def test_command_empty_db(self, db):
        out = StringIO()
        call_command("pipeline_matrix", stdout=out)
        assert "No state transitions recorded" in out.getvalue()
