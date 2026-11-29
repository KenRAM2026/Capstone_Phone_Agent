"""Call state: one row per active call in the Call state table.

Only Lambda code reads or writes this row. It holds the caller's
verification level and the per-call counters and flags. The row is
deleted at call end or hangup; expires_at is the backstop.
"""

import time
from decimal import Decimal

# How long a row lives after the call starts (spec, open decision 3).
TTL_SECONDS = 2 * 60 * 60

# Fields Lambda may change after the row is created. call_id and
# expires_at are fixed at creation.
UPDATABLE_FIELDS = {
    "verification_level",
    "customer_id",
    "account_id",
    "candidates",
    "identify_failures",
    "verify_failures",
    "stepup_failures",
    "misunderstanding_count",
    "payment_made",
    "address_changed",
    "pending_request_id",
    "otp_code",
    "otp_expires_at",
    "actions_done",
    "last_request",
}


def new_call_state(call_id, now=None):
    """Return a fresh row for a call that just started: Level 0, no counts."""
    now = int(time.time()) if now is None else int(now)
    return {
        "call_id": call_id,
        "verification_level": 0,
        "customer_id": None,
        "account_id": None,
        # Possible accounts found by identify, narrowed to one by verify.
        "candidates": [],
        "identify_failures": 0,
        "verify_failures": 0,
        "stepup_failures": 0,
        "misunderstanding_count": 0,
        "payment_made": False,
        "address_changed": False,
        "pending_request_id": None,
        "otp_code": None,
        "otp_expires_at": None,
        # For the escalation summary (the audit log is write-only for Lambda).
        # Action names only, never values.
        "actions_done": [],
        "last_request": None,
        "expires_at": now + TTL_SECONDS,
    }


def create_call_state(table, call_id, now=None):
    """Write a fresh row. Refuses to overwrite a row that already exists."""
    state = new_call_state(call_id, now)
    table.put_item(
        Item=state,
        ConditionExpression="attribute_not_exists(call_id)",
    )
    return state


def get_call_state(table, call_id, now=None):
    """Return the row, or None if it is missing or past expires_at.

    DynamoDB TTL deletion can lag, so the expiry is checked here too.
    """
    now = int(time.time()) if now is None else int(now)
    item = table.get_item(Key={"call_id": call_id}, ConsistentRead=True).get("Item")
    if item is None:
        return None
    state = _from_item(item)
    if state["expires_at"] <= now:
        return None
    return state


def update_call_state(table, call_id, changes):
    """Change some fields on an existing row and return the new row.

    Raises ValueError for a field not in UPDATABLE_FIELDS. The write only
    succeeds if the row still exists.
    """
    if not changes:
        raise ValueError("no changes given")
    unknown = set(changes) - UPDATABLE_FIELDS
    if unknown:
        raise ValueError(f"fields not allowed: {sorted(unknown)}")

    names = {}
    values = {}
    parts = []
    for i, (field, value) in enumerate(changes.items()):
        names[f"#f{i}"] = field
        values[f":v{i}"] = value
        parts.append(f"#f{i} = :v{i}")

    response = table.update_item(
        Key={"call_id": call_id},
        UpdateExpression="SET " + ", ".join(parts),
        ConditionExpression="attribute_exists(call_id)",
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
        ReturnValues="ALL_NEW",
    )
    return _from_item(response["Attributes"])


def clear_call_state(table, call_id):
    """Delete the row at call end or hangup. Safe to call more than once."""
    table.delete_item(Key={"call_id": call_id})


def _from_item(item):
    """DynamoDB returns numbers as Decimal; turn whole numbers into int."""
    return {
        key: int(value) if isinstance(value, Decimal) and value % 1 == 0 else value
        for key, value in item.items()
    }
