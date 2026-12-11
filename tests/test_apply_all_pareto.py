"""Pareto fork: "Apply all" on the approval card."""

import adloop.safety.approval as approval
import adloop.safety.preview as preview
from adloop.safety.preview import ChangePlan, store_plan
from adloop.server import _apply_all


class FakeImpl:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def __call__(self, config, *, plan_id, dry_run):
        self.calls.append((plan_id, dry_run))
        if plan_id == self.fail_on and not dry_run:
            return {"status": "ERROR", "error": "boom"}
        if dry_run:
            plan = preview.get_plan(plan_id)
            plan.dry_run_result = {"ok": True}
            return {"status": "DRY_RUN_SUCCESS"}
        preview.remove_plan(plan_id)
        return {"status": "APPLIED"}


def _setup(monkeypatch, origin="s1|a@x"):
    preview.set_plan_store(preview.InMemoryPlanStore())
    monkeypatch.setattr(approval, "current_origin", lambda: origin)


def _plan(pid, origin, created, **kw):
    p = ChangePlan(plan_id=pid, operation="op_" + pid, created_at=created, origin=origin, **kw)
    store_plan(p)
    return p


def test_applies_only_same_origin_in_order_with_test_first(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "s1|a@x", "1")
    _plan("b", "s1|a@x", "2")
    _plan("other", "s2|b@x", "0")
    impl = FakeImpl()
    r = _apply_all(None, a, impl)
    assert r["status"] == "APPLIED_ALL"
    assert impl.calls == [("a", True), ("a", False), ("b", True), ("b", False)]
    assert preview.get_plan("other") is not None


def test_stops_at_first_failure(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "s1|a@x", "1")
    _plan("b", "s1|a@x", "2")
    _plan("c", "s1|a@x", "3")
    r = _apply_all(None, a, FakeImpl(fail_on="b"))
    assert r["status"] == "APPLY_ALL_STOPPED"
    assert [x["plan_id"] for x in r["applied"]] == ["a"]
    assert preview.get_plan("c") is not None


def test_skips_double_confirm(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "s1|a@x", "1")
    _plan("d", "s1|a@x", "2", requires_double_confirm=True)
    r = _apply_all(None, a, FakeImpl())
    assert [x["plan_id"] for x in r["skipped"]] == ["d"]
    assert preview.get_plan("d") is not None


def test_refuses_other_caller_or_unknown_origin(monkeypatch):
    _setup(monkeypatch, origin="s9|z@x")
    a = _plan("a", "s1|a@x", "1")
    impl = FakeImpl()
    assert "error" in _apply_all(None, a, impl)
    a.origin = ""
    assert "error" in _apply_all(None, a, impl)
    assert impl.calls == []
