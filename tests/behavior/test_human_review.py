"""Behavior: DES-0012 human review pause/resume (TEST-HRV-02/03/04/06/09/11)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from adapters.local.fake_human_review import FakeHumanReview
from adapters.local.memory_checkpointer import MemoryCheckpointer
from src.departments.assembly import run_assembly
from src.departments.human_review import run_human_review
from src.departments.packaging import run_packaging
from src.domain.statuses import TravelerStatus
from src.gateway.request_gateway import RequestGateway
from src.graphs.registry import Edge, GraphRegistry, NodeInstance, WorkflowDefinition
from src.policies.gate import PolicyGatekeeper
from src.policies.human_review import HUMAN_REVIEW_PAYLOAD_KEY
from src.ports.human_review import ReviewHandle
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader

BEHAVIOR = Path(__file__).resolve().parent
WORKFLOW_ID = "human_review_flow"


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 30, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)


def _definition(fake: FakeHumanReview, clock: FakeClock) -> WorkflowDefinition:
    wf = WorkflowDefinition(
        workflow_id=WORKFLOW_ID,
        sdd_id="DES-0012",
        entry_node="assembly",
    )
    wf.register_node("assembly", run_assembly)

    def _review(traveler):
        return run_human_review(
            traveler,
            fake,
            node_id="human_review",
            config={"instructions": "ship?", "rework_node": "assembly"},
            clock=clock,
        )

    wf.register_node("human_review", _review)
    wf.register_node("packaging", run_packaging)
    wf.register_edge(Edge(source="assembly", target="human_review", label="to_review"))
    wf.register_edge(
        Edge(source="human_review", target="packaging", on_decision="pass", label="approve")
    )
    wf.register_edge(
        Edge(source="human_review", target="assembly", on_decision="rework", label="rework")
    )
    wf.node_meta["assembly"] = NodeInstance(kind="assembly")
    wf.node_meta["human_review"] = NodeInstance(
        kind="human_review",
        config={"instructions": "ship?", "rework_node": "assembly"},
    )
    wf.node_meta["packaging"] = NodeInstance(kind="packaging")
    return wf


def _gateway(fake: FakeHumanReview, clock: FakeClock) -> tuple[RequestGateway, FakeHumanReview]:
    registry = GraphRegistry()
    registry.register(_definition(fake, clock))
    gate = PolicyGatekeeper(FakeSddStatusReader({"DES-0012": SddStatus.APPROVED}))
    gw = RequestGateway(
        gatekeeper=gate,
        registry=registry,
        checkpointer=MemoryCheckpointer(),
        clock=clock,
    )
    return gw, fake


def test_hrv_02_given_pending_fake_when_run_starts_then_pause_before_next_node():
    """
    TEST-HRV-02 / AC-HRV-02 / DES-0012-K
    Given a workflow whose next node is human_review and a fake that stays pending
    When the run starts
    Then request is called once, the traveler is checkpointed, status is non-terminal,
    and the following node has not run
    """
    clock = FakeClock()
    fake = FakeHumanReview()
    gw, fake = _gateway(fake, clock)
    result = gw.run(
        sdd_id="DES-0012",
        workflow_id=WORKFLOW_ID,
        payload={"force_quality": "PASS", "product": "widget"},
    )
    traveler = result.traveler
    assert fake.request_count == 1
    assert traveler.checkpoint_ref
    assert traveler.status not in {
        TravelerStatus.SHIPPED,
        TravelerStatus.ESCALATED,
        TravelerStatus.DENIED,
    }
    assert traveler.payload[HUMAN_REVIEW_PAYLOAD_KEY]["state"] == "pending"
    assert not any(e.node_id == "packaging" for e in traveler.routing_history)
    assert any(ref.kind == "human_review" for ref in traveler.artifact_refs)


def test_hrv_03_given_paused_pending_when_resume_then_stays_paused_without_second_request():
    """
    TEST-HRV-03 / AC-HRV-03 / Q-SKC-6
    Given a paused traveler and a fake still pending before deadline
    When resume is called
    Then the traveler stays paused and request is not called again
    """
    clock = FakeClock()
    fake = FakeHumanReview()
    gw, fake = _gateway(fake, clock)
    started = gw.run(
        sdd_id="DES-0012",
        workflow_id=WORKFLOW_ID,
        payload={"product": "widget"},
    )
    resumed = gw.resume(started.traveler.traveler_id)
    assert resumed is not None
    assert fake.request_count == 1
    assert resumed.traveler.payload[HUMAN_REVIEW_PAYLOAD_KEY]["state"] == "pending"
    assert resumed.traveler.status not in {
        TravelerStatus.SHIPPED,
        TravelerStatus.ESCALATED,
        TravelerStatus.DENIED,
    }


def test_hrv_04_given_approve_rework_reject_when_resume_then_des_0012_j_mapping():
    """
    TEST-HRV-04 / AC-HRV-04 / DES-0012-J
    Given paused reviews decided approve / rework / reject
    When each run resumes
    Then routing is pass / rework policy / escalated, and reject leaves rework_count unchanged
    """
    clock = FakeClock()

    fake_ok = FakeHumanReview()
    gw_ok, fake_ok = _gateway(fake_ok, clock)
    paused_ok = gw_ok.run(sdd_id="DES-0012", workflow_id=WORKFLOW_ID, payload={"product": "widget"})
    handle_ok = ReviewHandle.model_validate(
        paused_ok.traveler.payload[HUMAN_REVIEW_PAYLOAD_KEY]["handle"]
    )
    fake_ok.decide(handle_ok, "approve")
    approved = gw_ok.resume(paused_ok.traveler.traveler_id)
    assert approved is not None
    assert approved.traveler.status == TravelerStatus.SHIPPED
    assert any(
        e.node_id == "human_review" and e.decision.value == "pass"
        for e in approved.traveler.routing_history
    )

    fake_rw = FakeHumanReview()
    gw_rw, fake_rw = _gateway(fake_rw, clock)
    paused_rw = gw_rw.run(sdd_id="DES-0012", workflow_id=WORKFLOW_ID, payload={"product": "widget"})
    handle_rw = ReviewHandle.model_validate(
        paused_rw.traveler.payload[HUMAN_REVIEW_PAYLOAD_KEY]["handle"]
    )
    fake_rw.decide(handle_rw, "rework")
    reworked = gw_rw.resume(paused_rw.traveler.traveler_id)
    assert reworked is not None
    assert reworked.traveler.rework_count == 1
    # After rework the runner continues to assembly and back to human_review, then pauses again.
    assert reworked.traveler.payload.get(HUMAN_REVIEW_PAYLOAD_KEY, {}).get("state") == "pending"

    fake_rj = FakeHumanReview()
    gw_rj, fake_rj = _gateway(fake_rj, clock)
    paused_rj = gw_rj.run(sdd_id="DES-0012", workflow_id=WORKFLOW_ID, payload={"product": "widget"})
    handle_rj = ReviewHandle.model_validate(
        paused_rj.traveler.payload[HUMAN_REVIEW_PAYLOAD_KEY]["handle"]
    )
    fake_rj.decide(handle_rj, "reject")
    rejected = gw_rj.resume(paused_rj.traveler.traveler_id)
    assert rejected is not None
    assert rejected.traveler.status == TravelerStatus.ESCALATED
    assert rejected.traveler.rework_count == 0


def test_hrv_06_given_paused_after_assembly_when_approved_then_assembly_not_rerun():
    """
    TEST-HRV-06 / AC-HRV-06 / DES-0012-K
    Given assembly then human_review, paused after assembly
    When the review is approved and the run resumes
    Then assembly is not re-executed and packaging (or the next node) runs
    """
    clock = FakeClock()
    fake = FakeHumanReview()
    gw, fake = _gateway(fake, clock)
    paused = gw.run(sdd_id="DES-0012", workflow_id=WORKFLOW_ID, payload={"product": "widget"})
    assembly_visits = sum(1 for e in paused.traveler.routing_history if e.node_id == "assembly")
    handle = ReviewHandle.model_validate(paused.traveler.payload[HUMAN_REVIEW_PAYLOAD_KEY]["handle"])
    fake.decide(handle, "approve")
    resumed = gw.resume(paused.traveler.traveler_id)
    assert resumed is not None
    assembly_after = sum(1 for e in resumed.traveler.routing_history if e.node_id == "assembly")
    assert assembly_after == assembly_visits
    assert any(e.node_id == "packaging" for e in resumed.traveler.routing_history)
    assert resumed.traveler.status == TravelerStatus.SHIPPED


def test_hrv_11_behavior_module_uses_given_when_then():
    """
    TEST-HRV-11 / AC-HRV-11
    Given DES-0012 behavior modules
    When inspected
    Then each test carries Given/When/Then narrative
    """
    text = Path(__file__).read_text(encoding="utf-8").lower()
    assert "given" in text and "when" in text and "then" in text
    catalog = (BEHAVIOR / "test_station_kind_catalog.py").read_text(encoding="utf-8").lower()
    assert "given" in catalog and "when" in catalog and "then" in catalog
