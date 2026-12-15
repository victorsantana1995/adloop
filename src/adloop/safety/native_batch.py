"""One host permission prompt for an explicitly validated Google Ads batch."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from threading import Lock

from adloop.config import AdLoopConfig
from adloop.runtime import current_tenant, deployment_mode
from adloop.safety.approval import cards_enabled, current_origin
from adloop.safety.guards import blocked_operation_error
from adloop.safety.preview import ChangePlan, get_plan

_MAX_PLANS = 50
_TOKEN_SECONDS = 900
_SIGNING_KEY = secrets.token_bytes(32)
_used_tokens: dict[str, int] = {}
_token_lock = Lock()


def enabled() -> bool:
    return (
        os.environ.get("ADLOOP_NATIVE_BATCH") == "1"
        and not cards_enabled()
        and deployment_mode() == "local"
    )


def _pending(config: AdLoopConfig, plan_ids: list[str]) -> list[ChangePlan]:
    if not enabled() or not config.safety.allow_chat_approval or config.safety.require_dry_run:
        raise ValueError("Native batch apply is disabled by the server's approval settings.")
    if not 1 <= len(plan_ids) <= _MAX_PLANS or len(set(plan_ids)) != len(plan_ids):
        raise ValueError(f"List between 1 and {_MAX_PLANS} distinct pending plan IDs.")

    origin = current_origin()
    if origin == "local":
        from fastmcp.server.dependencies import get_http_request

        try:
            request = get_http_request()
        except RuntimeError:  # stdio or in-process client
            request = None
        if request is not None:
            raise ValueError("HTTP batch apply requires an authenticated caller.")

    plans: list[ChangePlan] = []
    for plan_id in plan_ids:
        plan = get_plan(plan_id)
        if not origin or plan is None or plan.origin != origin:
            raise ValueError(f"Plan {plan_id} is no longer pending for this caller.")
        if (
            not plan.customer_id
            or plan.platform not in ("", "google")
            or plan.requires_double_confirm
            or plan.apply_only_payload
            or plan.operation.startswith(("remove_", "delete_", "upload_"))
        ):
            raise ValueError(f"Plan {plan_id} requires its individual approval flow.")
        if blocked := blocked_operation_error(plan.operation, config.safety):
            raise ValueError(blocked["error"])
        plans.append(plan)

    if len({plan.customer_id for plan in plans}) != 1:
        raise ValueError("All plans must target the same Google Ads account.")
    return plans


def _sign(plans: list[ChangePlan], expires: int, nonce: str) -> str:
    snapshot = [
        [plan.origin, plan.created_at, plan.to_preview()]
        for plan in plans
    ]
    payload = json.dumps([current_tenant(), expires, nonce, snapshot], sort_keys=True).encode()
    return hmac.new(_SIGNING_KEY, payload, hashlib.sha256).hexdigest()


def _consume(token: str, expires: int) -> bool:
    with _token_lock:
        now = time.time()
        for previous, deadline in list(_used_tokens.items()):
            if deadline <= now:
                del _used_tokens[previous]
        if expires <= now or token in _used_tokens:
            return False
        _used_tokens[token] = expires
        return True


def validate(config: AdLoopConfig, plan_ids: list[str]) -> dict:
    try:
        plans = _pending(config, plan_ids)
    except ValueError as exc:
        return {"status": "BATCH_REJECTED", "error": str(exc)}

    expires = int(time.time()) + _TOKEN_SECONDS
    nonce = secrets.token_hex(16)
    previews = [plan.to_preview() for plan in plans]
    for preview in previews:
        preview.pop("instructions")
    return {
        "status": "BATCH_VALIDATED",
        "plans": previews,
        "validation_token": f"{expires}.{nonce}.{_sign(plans, expires, nonce)}",
        "message": "Present these plans as text. Apply only the reviewed list, in this order.",
    }


def _clean_apply(result: dict) -> bool:
    details = result.get("result") or {}
    return result.get("status") == "APPLIED" and not any(
        details.get(key) for key in ("partial_failure", "row_errors", "error")
    )


def apply(config: AdLoopConfig, plan_ids: list[str], validation_token: str) -> dict:
    from adloop.ads.write import confirm_and_apply

    try:
        plans = _pending(config, plan_ids)
        timestamp, _, rest = validation_token.partition(".")
        nonce, _, signature = rest.partition(".")
        if len(nonce) != 32 or not timestamp.isascii() or not timestamp.isdigit() or len(timestamp) > 12:
            raise ValueError("Validate the exact batch before applying.")
        expires = int(timestamp)
        if not hmac.compare_digest(_sign(plans, expires, nonce).encode(), signature.encode()):
            raise ValueError("The batch changed. Validate it again before asking for approval.")
        if not _consume(signature, expires):
            raise ValueError("The validation expired or was already used. Review and validate a new batch.")
    except ValueError as exc:
        return {"status": "BATCH_REJECTED", "error": str(exc)}

    applied: list[dict] = []
    for index, plan in enumerate(plans):
        try:
            result = confirm_and_apply(
                config, plan_id=plan.plan_id, dry_run=False, validated_batch=True,
            )
        except Exception:
            result = {
                "status": "UNKNOWN_OUTCOME",
                "message": "The apply did not return a result. Verify the entity before retrying.",
            }
        if not _clean_apply(result):
            return {
                "status": "BATCH_STOPPED",
                "applied": applied,
                "failed": {"plan_id": plan.plan_id, "result": result},
                "not_attempted": plan_ids[index + 1:],
                "message": "Read the account back before drafting or applying anything else.",
            }
        applied.append(result)

    return {
        "status": "BATCH_APPLIED",
        "applied": applied,
        "message": "Read the affected entities back to verify their actual state.",
    }
