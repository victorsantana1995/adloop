"""Guards for the host-approved batch path, without credentials or Ads calls."""

import secrets
import time
from concurrent.futures import ThreadPoolExecutor

from adloop.config import AdLoopConfig, SafetyConfig
from adloop.safety.native_batch import _clean_apply, _consume, apply, enabled, validate


def test_batch_requires_explicit_mode_and_cardless_host(monkeypatch):
    monkeypatch.delenv("ADLOOP_NATIVE_BATCH", raising=False)
    monkeypatch.setenv("ADLOOP_CARDS", "0")
    assert not enabled()
    monkeypatch.setenv("ADLOOP_NATIVE_BATCH", "1")
    assert enabled()
    monkeypatch.setenv("ADLOOP_CARDS", "1")
    assert not enabled()


def test_forced_dry_run_refuses_native_batch_before_any_apply(monkeypatch):
    monkeypatch.setenv("ADLOOP_NATIVE_BATCH", "1")
    monkeypatch.setenv("ADLOOP_CARDS", "0")
    config = AdLoopConfig(safety=SafetyConfig(allow_chat_approval=True, require_dry_run=True))
    assert validate(config, [])["status"] == "BATCH_REJECTED"
    assert apply(config, [], "")["status"] == "BATCH_REJECTED"
    assert "approval settings" in apply(config, [], "")["error"]


def test_validation_token_can_only_be_used_once_even_concurrently():
    token = secrets.token_hex(16)
    expires = int(time.time()) + 60
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: _consume(token, expires), range(2)))
    assert sorted(results) == [False, True]
    assert not _consume(secrets.token_hex(16), int(time.time()) - 1)

def test_applied_result_with_google_partial_failure_stops_the_batch():
    assert not _clean_apply({"status": "APPLIED", "result": {"partial_failure": True}})
    assert not _clean_apply({"status": "UNKNOWN_OUTCOME"})
    assert _clean_apply({"status": "APPLIED", "result": {"partial_failure": False}})
