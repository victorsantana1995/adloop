"""Pareto fork: "Aplicar todos" on the approval card applies only the shown list."""

import adloop.safety.approval as approval
import adloop.safety.preview as preview
from adloop.safety.preview import ChangePlan, store_plan
from adloop.server import _apply_all, _batch, _mark_seen


class FakeImpl:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def __call__(self, config, *, plan_id, dry_run):
        self.calls.append((plan_id, dry_run))
        if plan_id == self.fail_on and not dry_run:
            return {"status": "ERROR", "error": "boom"}
        if dry_run:
            preview.get_plan(plan_id).dry_run_result = {"ok": True}
            return {"status": "DRY_RUN_SUCCESS"}
        preview.remove_plan(plan_id)
        return {"status": "APPLIED"}


def _setup(monkeypatch, who="a@x"):
    preview.set_plan_store(preview.InMemoryPlanStore())
    monkeypatch.setattr(approval, "current_origin", lambda: who)


def _plan(pid, origin, created, seen=True, **kw):
    p = ChangePlan(plan_id=pid, operation="op_" + pid, created_at=created, origin=origin, seen=seen, **kw)
    store_plan(p)
    return p


def test_applies_listed_in_order_with_test_first(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "a@x", "1")
    _plan("b", "a@x", "2")
    impl = FakeImpl()
    r = _apply_all(None, a, impl, ["b", "a"])
    assert r["status"] == "APPLIED_ALL"
    assert impl.calls == [("a", True), ("a", False), ("b", True), ("b", False)]


def test_unseen_plan_is_not_listed_nor_applied(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "a@x", "1")
    _plan("z", "a@x", "2", seen=False)
    assert [p["plan_id"] for p in _batch(a)["plans"]] == ["a"]
    impl = FakeImpl()
    r = _apply_all(None, a, impl, ["a", "z"])
    assert "error" in r and impl.calls == []
    assert preview.get_plan("z") is not None


def test_mark_seen_adds_to_batch(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "a@x", "1")
    z = _plan("z", "a@x", "2", seen=False)
    _mark_seen(z)
    assert [p["plan_id"] for p in _batch(a)["plans"]] == ["a", "z"]


def test_other_person_plans_excluded_and_refused(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "a@x", "1")
    _plan("o", "b@x", "0")
    assert [p["plan_id"] for p in _batch(a)["plans"]] == ["a"]
    impl = FakeImpl()
    assert "error" in _apply_all(None, a, impl, ["a", "o"])
    monkeypatch.setattr(approval, "current_origin", lambda: "b@x")
    assert "error" in _apply_all(None, a, impl, ["a"])
    assert impl.calls == []


def test_stops_at_first_failure(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "a@x", "1")
    _plan("b", "a@x", "2")
    _plan("c", "a@x", "3")
    r = _apply_all(None, a, FakeImpl(fail_on="b"), ["a", "b", "c"])
    assert r["status"] == "APPLY_ALL_STOPPED"
    assert [x["plan_id"] for x in r["applied"]] == ["a"]
    assert "Already applied: op_a (a)" in r["error"]
    assert preview.get_plan("c") is not None


def test_seen_does_not_revive_claimed_plan(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "a@x", "1", seen=False)
    preview.remove_plan("a")  # an apply in flight claimed it
    _mark_seen(a)
    assert preview.get_plan("a") is None


def test_skips_double_confirm(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "a@x", "1")
    _plan("d", "a@x", "2", requires_double_confirm=True)
    r = _apply_all(None, a, FakeImpl(), ["a", "d"])
    assert [x["plan_id"] for x in r["skipped"]] == ["d"]


def test_cards_off_by_env(monkeypatch):
    monkeypatch.setenv("ADLOOP_CARDS", "0")
    assert approval.cards_enabled() is False
    assert approval.client_shows_cards() is False
    monkeypatch.setenv("ADLOOP_CARDS", "1")
    assert approval.cards_enabled() is True


def test_store_without_list_refuses(monkeypatch):
    _setup(monkeypatch)
    a = _plan("a", "a@x", "1")

    class NoList(preview.InMemoryPlanStore):
        list = None

    store = NoList()
    store.store("local", a)
    preview.set_plan_store(store)
    impl = FakeImpl()
    assert "error" in _apply_all(None, a, impl, ["a"])
    assert impl.calls == []
