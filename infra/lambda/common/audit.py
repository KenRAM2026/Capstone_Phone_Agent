"""Audit log: one item per important event in a call.

Rules (spec, Logging and audit):
- Verification attempts record pass or fail only, never the values given.
- The account is recorded by its last 4 only.
- No full card number or verification value is ever stored.
"""

import re
import uuid
from datetime import datetime, timezone

EVENTS = {
    "call_start",
    "verification_attempt",
    "intent_detected",
    "action_requested",
    "confirmation",
    "action_result",
    "escalation",
    "call_end",
}

# Events whose result must come from a fixed list.
ALLOWED_RESULTS = {
    "verification_attempt": {"pass", "fail"},
    "confirmation": {"yes", "no"},
    "action_result": {"success", "blocked", "error"},
}

# Events that may not carry details, so no caller answer can slip in.
NO_DETAILS = {"verification_attempt", "confirmation"}

# Detail keys that would hold sensitive values. Their values are replaced.
SENSITIVE_KEYS = {
    "dob",
    "date_of_birth",
    "ssn",
    "ssn_last4",
    "otp",
    "otp_code",
    "code",
    "answer",
    "answers",
    "pin",
    "card_number",
}

REDACTED = "[redacted]"

# 12 to 19 digits, allowing spaces or dashes between them: a card number.
_CARD_NUMBER = re.compile(r"\b\d(?:[ -]?\d){11,18}\b")


def log_event(table, call_id, event, result, details=None, account_last4=None, now=None):
    """Write one audit item and return it.

    Raises ValueError for an unknown event, a result outside the allowed
    list, details on an event that may not have them, or an account value
    that is not exactly 4 digits.
    """
    if event not in EVENTS:
        raise ValueError(f"unknown event: {event}")
    allowed = ALLOWED_RESULTS.get(event)
    if allowed is not None and result not in allowed:
        raise ValueError(f"result for {event} must be one of {sorted(allowed)}")
    if details and event in NO_DETAILS:
        raise ValueError(f"{event} may not have details")
    if account_last4 is not None and not re.fullmatch(r"\d{4}", str(account_last4)):
        raise ValueError("account_last4 must be exactly 4 digits")

    now = now or datetime.now(timezone.utc)
    timestamp = now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    item = {
        "call_id": call_id,
        # Time first so a Query returns events in order; the random suffix
        # keeps two events at the same moment distinct.
        "timestamp_seq": f"{timestamp}#{uuid.uuid4().hex[:8]}",
        "timestamp": timestamp,
        "event": event,
        "result": str(result),
    }
    if account_last4 is not None:
        item["account_last4"] = str(account_last4)
    if details:
        item["details"] = mask_details(details)

    table.put_item(Item=item)
    return item


def mask_details(details):
    """Return a copy of details that is safe to store.

    Sensitive keys get "[redacted]". Any card number inside a text value
    is cut down to its last 4.
    """
    safe = {}
    for key, value in details.items():
        if str(key).lower() in SENSITIVE_KEYS:
            safe[key] = REDACTED
        elif isinstance(value, str):
            safe[key] = _CARD_NUMBER.sub(_last4_only, value)
        else:
            safe[key] = value
    return safe


def _last4_only(match):
    digits = re.sub(r"\D", "", match.group(0))
    return f"ending {digits[-4:]}"
