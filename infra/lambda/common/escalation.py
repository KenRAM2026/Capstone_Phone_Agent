"""Escalation summary: what the human agent gets so the caller doesn't start over.

Built by code from call state and the Cards table, never by the LLM
(spec, Escalation). Fixed fields, all short text:

- reason: why the call escalated
- verification: "Level 1 (verified)", "Level 2 (stepped up)", or "not verified"
- account: card ending, only for a verified caller (looked up, never what
  the caller said)
- wanted: what the caller last asked for
- actions_done: read or write actions that succeeded on this call
- summary: one sentence made from the fields above

Never included: verification answers, codes, phone number, full card
numbers, balances, or other account values.
"""

import json
import logging

from boto3.dynamodb.conditions import Key

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

REASONS = {
    "caller_request": "asked for a person",
    "upset": "was upset",
    "out_of_scope": "asked about something we can't help with by phone",
    "misunderstood_twice": "was not understood twice in a row",
    "no_input": "was silent 3 times in a row",
    "identify_failed": "could not be identified after 3 tries",
    "verify_failed": "failed verification 3 times",
    "action_failed": "hit a system error",
    "agent_error": "hit a system error",
}

ACTIONS = {
    "get_balance": "balance",
    "get_recent_transactions": "recent transactions",
    "get_latest_payment": "payment status",
    "not_available": "a change to the account",
}


def build_summary(tables, state, reason):
    """Return the summary fields as a dict of short strings."""
    state = state or {}
    level = int(state.get("verification_level") or 0)
    verification = {1: "Level 1 (verified)", 2: "Level 2 (stepped up)"}.get(level, "not verified")
    account = _account(tables, state) if level >= 1 else "not verified"
    wanted = _action_name(state.get("last_request")) or "nothing yet"
    done = [_action_name(a) for a in state.get("actions_done") or []]
    actions_done = ", ".join(a for a in done if a) or "none"

    who = "Verified caller" if level >= 1 else "Caller"
    summary = (
        f"{who} {REASONS.get(reason, 'needs help')}. "
        f"Wanted: {wanted}. Done: {actions_done}."
    )
    return {
        "reason": reason,
        "verification": verification,
        "account": account,
        "wanted": wanted,
        "actions_done": actions_done,
        "summary": summary,
    }


def whisper(fields):
    """The short line read to the human agent before the call connects."""
    account = fields["account"]
    if account.startswith("ending "):
        # Read the digits one at a time: "ending 3 3 3 3".
        account = "ending " + " ".join(account[len("ending "):])
    return f"Escalation. {fields['summary']} Account {account}."


def log_summary(call_id, fields):
    """Print the summary to the log (spec: for now, log it at transfer)."""
    logger.info(json.dumps({"event": "escalation_summary", "call_id": call_id, **fields}))


def _account(tables, state):
    """Card ending for the verified account, from the Cards table."""
    account_id = state.get("account_id")
    if not account_id:
        return "unknown"
    try:
        items = tables["cards"].query(KeyConditionExpression=Key("account_id").eq(account_id))["Items"]
    except Exception:
        # The summary must never block the transfer.
        return "unknown"
    # Prefer an active card; a locked card still names the account.
    for status in ("active", "locked"):
        for card in items:
            last4 = str(card.get("last4", ""))
            if card.get("status") == status and len(last4) == 4 and last4.isdigit():
                return f"ending {last4}"
    return "unknown"


def _action_name(name):
    if not name:
        return None
    return ACTIONS.get(name, name.replace("_", " "))
