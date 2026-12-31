"""TEST-HRV-10 — HumanReviewPort contract suite (DES-0012 §4.4)."""

from __future__ import annotations

from typing import Callable

import pytest

from adapters.local.fake_human_review import FakeHumanReview
from src.ports.human_review import HumanReviewPort, ReviewError, ReviewHandle, ReviewSpec

AdapterFactory = Callable[[], HumanReviewPort]


def _fake() -> FakeHumanReview:
    return FakeHumanReview()


ADAPTERS: list[tuple[str, AdapterFactory]] = [
    ("fake", _fake),
]


@pytest.fixture(params=[name for name, _ in ADAPTERS])
def adapter(request) -> HumanReviewPort:
    factories = dict(ADAPTERS)
    return factories[request.param]()


def _spec(key: str = "contract-key") -> ReviewSpec:
    return ReviewSpec(
        instructions="please review",
        deadline_s=86400,
        idempotency_key=key,
        traveler_id="trv",
        station="human_review",
        attempt=0,
    )


def test_hrv_10_request_returns_handle_and_is_idempotent(adapter: HumanReviewPort):
    """
    TEST-HRV-10 / AC-HRV-10 / DES-0012 §4.4 request
    Given a HumanReviewPort adapter
    When request is called twice with the same idempotency key
    Then the same handle is returned
    """
    spec = _spec("idem-1")
    first = adapter.request(spec)
    second = adapter.request(spec)
    assert first.review_id == second.review_id
    assert first.idempotency_key == second.idempotency_key
    assert first.adapter == second.adapter


def test_hrv_10_poll_unknown_handle_raises_not_found(adapter: HumanReviewPort):
    """
    TEST-HRV-10 / AC-HRV-10 / DES-0012 §4.4 poll
    Given an unknown handle
    When poll is called
    Then ReviewError(not_found) is raised
    """
    missing = ReviewHandle(adapter="none", review_id="missing", idempotency_key="x")
    with pytest.raises(ReviewError) as exc:
        adapter.poll(missing)
    assert exc.value.code == "not_found"


def test_hrv_10_cancel_is_idempotent_and_terminal_is_absorbing(adapter: HumanReviewPort):
    """
    TEST-HRV-10 / AC-HRV-10 / DES-0012 §4.4 cancel
    Given a pending review
    When cancel is called twice
    Then both results are cancelled and a later poll stays cancelled
    """
    handle = adapter.request(_spec("cancel-1"))
    first = adapter.cancel(handle)
    second = adapter.cancel(handle)
    assert first.state == "cancelled"
    assert second.state == "cancelled"
    polled = adapter.poll(handle)
    assert polled.state == "cancelled"
