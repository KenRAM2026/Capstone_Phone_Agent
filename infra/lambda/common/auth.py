"""Authentication: identify the account, then verify the caller (Level 0 to 1).

Runs on code only, no LLM (spec, Authentication). Rules kept here:
- Caller answers are compared in code and never returned, logged, or saved.
- A failed attempt never says which answer was wrong.
- 3 failed identify attempts or 3 failed verify attempts means escalate.
- Audit records verification as pass or fail only.

`tables` is a dict of DynamoDB Table objects with the keys "call_state",
"customer", "accounts", "cards", and "audit".

Identify can find more than one possible account (phone numbers and card
last 4 are not unique). These are saved in call state as "candidates",
pairs of customer_id and account_id. Verify then narrows them to one.
"""

import hmac
import re

from boto3.dynamodb.conditions import Key

from common import audit, call_state

MAX_FAILURES = 3

# Card statuses that can identify an account. A replaced card cannot.
IDENTIFY_CARD_STATUSES = {"active", "locked"}


def identify_by_phone(tables, call_id, phone_number):
    """Look up the caller ID. Never counts as a failure.

    Returns {"status": ...}:
    - "identified": candidates saved, go to verify.
    - "need_last4": no match, or a matching customer has more than one
      account, so ask for the card's last 4.
    """
    candidates = _candidates_from_phone(tables, phone_number)
    if not candidates or _has_customer_with_several_accounts(candidates):
        return {"status": "need_last4"}

    call_state.update_call_state(tables["call_state"], call_id, {"candidates": candidates})
    return {"status": "identified"}


def identify_by_last4(tables, call_id, card_last4):
    """Look up the card last 4 the caller said.

    Returns {"status": ...}:
    - "identified": candidates saved, go to verify.
    - "retry": no account found, ask again.
    - "escalate": the 3rd failed attempt.
    """
    candidates = []
    if re.fullmatch(r"\d{4}", str(card_last4 or "").strip()):
        candidates = _candidates_from_last4(tables, str(card_last4).strip())

    if candidates:
        call_state.update_call_state(tables["call_state"], call_id, {"candidates": candidates})
        return {"status": "identified"}

    state = _require_state(tables, call_id)
    failures = state["identify_failures"] + 1
    call_state.update_call_state(tables["call_state"], call_id, {"identify_failures": failures})
    return {"status": "escalate" if failures >= MAX_FAILURES else "retry"}


def verify_caller(tables, call_id, date_of_birth, ssn_last4):
    """Check date of birth (YYYY-MM-DD) and SSN last 4 against the candidates.

    Returns {"status": ...}:
    - "verified": exactly one account matched; caller is now Level 1.
    - "need_last4": the answers matched but more than one account fits.
    - "retry": no match, ask again (without saying which answer was wrong).
    - "escalate": the 3rd failed attempt.
    - "not_identified": identify has not found an account yet.
    """
    state = _require_state(tables, call_id)
    if state["verification_level"] >= 1:
        return {"status": "verified"}
    candidates = state.get("candidates") or []
    if not candidates:
        return {"status": "not_identified"}

    matched_customers = {
        customer_id
        for customer_id in {c["customer_id"] for c in candidates}
        if _answers_match(tables, customer_id, date_of_birth, ssn_last4)
    }
    matches = [c for c in candidates if c["customer_id"] in matched_customers]

    if len(matches) == 1:
        call_state.update_call_state(
            tables["call_state"],
            call_id,
            {
                "verification_level": 1,
                "customer_id": matches[0]["customer_id"],
                "account_id": matches[0]["account_id"],
                "candidates": [],
            },
        )
        audit.log_event(tables["audit"], call_id, "verification_attempt", "pass")
        return {"status": "verified"}

    if len(matches) > 1:
        # Right answers, but they fit more than one account. Not a failure.
        return {"status": "need_last4"}

    failures = state["verify_failures"] + 1
    call_state.update_call_state(tables["call_state"], call_id, {"verify_failures": failures})
    audit.log_event(tables["audit"], call_id, "verification_attempt", "fail")
    return {"status": "escalate" if failures >= MAX_FAILURES else "retry"}


def _require_state(tables, call_id):
    """Return the call's row, or raise if the call has no live row."""
    state = call_state.get_call_state(tables["call_state"], call_id)
    if state is None:
        raise ValueError("no active call state for this call")
    return state


def _answers_match(tables, customer_id, date_of_birth, ssn_last4):
    """True only if both answers match the customer on file."""
    customer = tables["customer"].get_item(Key={"customer_id": customer_id}).get("Item")
    if customer is None:
        return False
    # Check both every time so the result never hints which one was wrong.
    dob_ok = _same(customer.get("date_of_birth"), date_of_birth)
    ssn_ok = _same(customer.get("ssn_last4"), ssn_last4)
    return dob_ok and ssn_ok


def _same(on_file, given):
    """Constant-time compare of two values as trimmed text."""
    if on_file is None or given is None:
        return False
    return hmac.compare_digest(str(on_file).strip(), str(given).strip())


def _candidates_from_phone(tables, phone_number):
    if not phone_number:
        return []
    response = tables["customer"].query(
        IndexName="phone_number-index",
        KeyConditionExpression=Key("phone_number").eq(str(phone_number)),
    )
    candidates = []
    for customer_id in {item["customer_id"] for item in response["Items"]}:
        accounts = tables["accounts"].query(
            KeyConditionExpression=Key("customer_id").eq(customer_id),
        )["Items"]
        for account in accounts:
            candidates.append(
                {"customer_id": customer_id, "account_id": account["account_id"]}
            )
    return _sorted_unique(candidates)


def _candidates_from_last4(tables, card_last4):
    response = tables["cards"].query(
        IndexName="last4-index",
        KeyConditionExpression=Key("last4").eq(card_last4),
    )
    candidates = []
    for key in response["Items"]:
        card = tables["cards"].get_item(
            Key={"account_id": key["account_id"], "card_id": key["card_id"]}
        ).get("Item")
        if card and card.get("status") in IDENTIFY_CARD_STATUSES and card.get("customer_id"):
            candidates.append(
                {"customer_id": card["customer_id"], "account_id": card["account_id"]}
            )
    return _sorted_unique(candidates)


def _has_customer_with_several_accounts(candidates):
    customer_ids = [c["customer_id"] for c in candidates]
    return len(customer_ids) != len(set(customer_ids))


def _sorted_unique(candidates):
    unique = {(c["customer_id"], c["account_id"]) for c in candidates}
    return [{"customer_id": cu, "account_id": ac} for cu, ac in sorted(unique)]
