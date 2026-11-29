"""Lex V2 code hook for Credit-Card-Services-Bot.

Lex calls this on each turn. It runs identify and verify (common/auth.py),
answers CheckBalance, RecentTransactions, and PaymentStatus at Level 1
(common/bank_api.py), ends the call on EndCall, tells Lex what to
do next, and sets session attributes that the Connect flow reads:
- verified = "true" once the caller reaches Level 1
- escalate = "true" (with escalate_reason) after 3 failed tries

Rules kept here:
- No LLM is used. This is code only.
- Slot values (card last 4, SSN last 4, date of birth) are never put in
  session attributes, messages, or logs.
- A failed verify never says which answer was wrong.

The call ID is the Lex session ID, which Connect sets to its contact ID.
"""

import os

import boto3
from botocore.exceptions import ClientError

from common import audit, auth, bank_api, call_state, replies

CARD = "CardLastFour"
SSN = "SsnLastFour"
DOB = "DateOfBirth"

MSG_CARD_RETRY = (
    "I couldn't find an account with that card. "
    "What are the last 4 digits of your card?"
)
MSG_CARD_AGAIN = (
    "To find the right account, what are the last 4 digits of the card "
    "you're calling about?"
)
MSG_VERIFY_RETRY = (
    "Sorry, that doesn't match our records. Let's try again. "
    "What are the last 4 digits of your Social Security number?"
)
MSG_VERIFIED = "Thank you, you're verified."
MSG_ESCALATE = "I'm sorry, I wasn't able to verify your account."
MSG_NOT_VERIFIED = "I need to verify your identity before I can help with that."
MSG_ACTION_FAILED = "I'm sorry, I can't get that information right now."

# Numbers are never written here. Code fills each {placeholder} from the
# Accounts table (common/replies.py).
MSG_BALANCE = (
    "Your balance is {balance}. "
    "Your minimum payment of {minimum_due} is due {due_date}."
)
MSG_BALANCE_ZERO = "Your balance is {balance}. You have no payment due."

COUNT = "Count"
DEFAULT_TRANSACTIONS = 3
MSG_TXN_ONE = "Here is your most recent transaction."
MSG_TXN_SOME = "Here are your last {count} transactions."
MSG_TXN_CAPPED = "I can read up to {max} at a time. "
MSG_TXN_ITEM = " {date_%d}, {merchant_%d}, {amount_%d}."
MSG_TXN_NONE = "You don't have any recent transactions."

# One sentence per payment status. Any other status blocks the reply.
MSG_PAYMENT = {
    "posted": "Your payment of {amount} on {date} has posted.",
    "scheduled": "Your payment of {amount} is scheduled for {date}.",
}
MSG_PAYMENT_CONFIRMATION = " Your confirmation number is {confirmation}."
MSG_PAYMENT_NONE = "I don't see any payments on your account."

_tables_cache = None


def handler(event, context):
    return handle(event, _tables())


def handle(event, tables):
    """Route one Lex turn. Split from handler() so tests can pass fake tables."""
    call_id = event["sessionId"]
    intent_name = event["sessionState"]["intent"]["name"]
    if intent_name == "EndCall":
        return _end_call(event, tables, call_id)
    state = _get_or_create_state(tables, call_id)

    if intent_name == "Authentication":
        return _authentication(event, tables, call_id, state)
    if intent_name == "CheckBalance":
        return _check_balance(event, tables, call_id, state)
    if intent_name == "RecentTransactions":
        return _recent_transactions(event, tables, call_id, state)
    if intent_name == "PaymentStatus":
        return _payment_status(event, tables, call_id, state)
    return _delegate(event)


def _authentication(event, tables, call_id, state):
    slots = event["sessionState"]["intent"].get("slots") or {}
    card = _slot_value(slots, CARD)
    ssn = _slot_value(slots, SSN)
    dob = _slot_value(slots, DOB)

    if state["verification_level"] >= 1:
        return _close(event, "Fulfilled", MSG_VERIFIED, verified="true")

    # Step 1: identify, once the card last 4 is in.
    if not state.get("candidates"):
        if card is None:
            return _delegate(event)
        result = auth.identify_by_last4(tables, call_id, card)["status"]
        if result == "retry":
            return _elicit(event, CARD, MSG_CARD_RETRY, clear=[CARD, SSN, DOB])
        if result == "escalate":
            return _escalate(event, tables, call_id, "identify_failed")
        # Identified: let Lex ask the next question.
        return _delegate(event)

    # Step 2: verify, once both answers are in.
    if ssn is None or dob is None:
        return _delegate(event)
    result = auth.verify_caller(tables, call_id, dob, ssn)["status"]
    if result == "verified":
        return _close(event, "Fulfilled", MSG_VERIFIED, verified="true")
    if result == "retry":
        return _elicit(event, SSN, MSG_VERIFY_RETRY, clear=[SSN, DOB])
    if result == "escalate":
        return _escalate(event, tables, call_id, "verify_failed")
    # need_last4 or not_identified: start identify again.
    call_state.update_call_state(tables["call_state"], call_id, {"candidates": []})
    return _elicit(event, CARD, MSG_CARD_AGAIN, clear=[CARD, SSN, DOB])


def _check_balance(event, tables, call_id, state):
    """Read action, Level 1. Speaks balance, minimum due, and due date."""
    if state["verification_level"] < 1:
        return _close(event, "Failed", MSG_NOT_VERIFIED)

    action = {"action": "get_balance"}
    audit.log_event(tables["audit"], call_id, "action_requested", "requested", details=action)
    try:
        balance = bank_api.get_balance(tables, state["customer_id"], state["account_id"])
        template = MSG_BALANCE_ZERO if balance["balance"] <= 0 else MSG_BALANCE
        message = replies.fill(template, balance)
    except (bank_api.BankApiError, replies.UnfilledPlaceholder, ClientError):
        audit.log_event(tables["audit"], call_id, "action_result", "error", details=action)
        return _escalate(event, tables, call_id, "action_failed", MSG_ACTION_FAILED)

    audit.log_event(tables["audit"], call_id, "action_result", "success", details=action)
    return _close(event, "Fulfilled", message)


def _recent_transactions(event, tables, call_id, state):
    """Read action, Level 1. Speaks up to 5 transactions, newest first."""
    if state["verification_level"] < 1:
        return _close(event, "Failed", MSG_NOT_VERIFIED)

    slots = event["sessionState"]["intent"].get("slots") or {}
    asked = _requested_count(_slot_value(slots, COUNT))
    count = min(asked, bank_api.MAX_TRANSACTIONS)

    action = {"action": "get_recent_transactions"}
    audit.log_event(tables["audit"], call_id, "action_requested", "requested", details=action)
    try:
        transactions = bank_api.get_recent_transactions(tables, state["account_id"], count)
        message = replies.fill(*_transactions_reply(transactions, capped=asked > count))
    except (bank_api.BankApiError, replies.UnfilledPlaceholder, ClientError):
        audit.log_event(tables["audit"], call_id, "action_result", "error", details=action)
        return _escalate(event, tables, call_id, "action_failed", MSG_ACTION_FAILED)

    audit.log_event(tables["audit"], call_id, "action_result", "success", details=action)
    return _close(event, "Fulfilled", message)


def _payment_status(event, tables, call_id, state):
    """Read action, Level 1. Speaks the most recent payment."""
    if state["verification_level"] < 1:
        return _close(event, "Failed", MSG_NOT_VERIFIED)

    action = {"action": "get_latest_payment"}
    audit.log_event(tables["audit"], call_id, "action_requested", "requested", details=action)
    try:
        payment = bank_api.get_latest_payment(tables, state["account_id"])
        message = replies.fill(*_payment_reply(payment))
    except (bank_api.BankApiError, replies.UnfilledPlaceholder, ClientError):
        audit.log_event(tables["audit"], call_id, "action_result", "error", details=action)
        return _escalate(event, tables, call_id, "action_failed", MSG_ACTION_FAILED)

    audit.log_event(tables["audit"], call_id, "action_result", "success", details=action)
    return _close(event, "Fulfilled", message)


def _payment_reply(payment):
    """Build the reply template and its values. No numbers are written here."""
    if payment is None:
        return MSG_PAYMENT_NONE, {}
    template = MSG_PAYMENT.get(payment["status"])
    if template is None:
        raise bank_api.BankApiError("unknown payment status")
    values = {
        "amount": payment["amount"],
        "date": payment["date"],
        # Spoken one character at a time, e.g. "P 4 8 2 1".
        "confirmation": " ".join(c for c in payment["confirmation_number"] if c.isalnum()),
    }
    if not values["confirmation"]:
        raise bank_api.BankApiError("payment has no confirmation number")
    return template + MSG_PAYMENT_CONFIRMATION, values


def _requested_count(spoken):
    """How many the caller asked for, or the default if not said or not a number."""
    try:
        count = int(float(spoken))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_TRANSACTIONS
    return count if count >= 1 else DEFAULT_TRANSACTIONS


def _transactions_reply(transactions, capped):
    """Build the reply template and its values. No numbers are written here."""
    if not transactions:
        return MSG_TXN_NONE, {}
    template = MSG_TXN_CAPPED if capped else ""
    template += MSG_TXN_ONE if len(transactions) == 1 else MSG_TXN_SOME
    values = {"count": len(transactions), "max": bank_api.MAX_TRANSACTIONS}
    for i, txn in enumerate(transactions, start=1):
        template += MSG_TXN_ITEM % (i, i, i)
        values[f"date_{i}"] = txn["date"]
        values[f"merchant_{i}"] = txn["merchant"]
        values[f"amount_{i}"] = txn["amount"]
    return template, values


def _end_call(event, tables, call_id):
    """Caller said no to "anything else?". Log call_end and clear call state.

    No message here: the Connect flow says goodbye and hangs up.
    """
    if call_state.get_call_state(tables["call_state"], call_id) is not None:
        audit.log_event(tables["audit"], call_id, "call_end", "ended")
    call_state.clear_call_state(tables["call_state"], call_id)
    return _close(event, "Fulfilled", None)


def _escalate(event, tables, call_id, reason, message=MSG_ESCALATE):
    audit.log_event(
        tables["audit"], call_id, "escalation", "escalated", details={"reason": reason}
    )
    return _close(event, "Failed", message, escalate="true", escalate_reason=reason)


# Lex responses


def _attrs(event, **changes):
    attrs = dict(event["sessionState"].get("sessionAttributes") or {})
    attrs.update(changes)
    return attrs


def _intent(event, state=None, clear=()):
    intent = dict(event["sessionState"]["intent"])
    slots = dict(intent.get("slots") or {})
    for name in clear:
        slots[name] = None
    intent["slots"] = slots
    if state:
        intent["state"] = state
    return intent


def _delegate(event):
    return {
        "sessionState": {
            "sessionAttributes": _attrs(event),
            "dialogAction": {"type": "Delegate"},
            "intent": _intent(event),
        }
    }


def _elicit(event, slot, message, clear=()):
    return {
        "sessionState": {
            "sessionAttributes": _attrs(event),
            "dialogAction": {"type": "ElicitSlot", "slotToElicit": slot},
            "intent": _intent(event, "InProgress", clear),
        },
        "messages": [{"contentType": "PlainText", "content": message}],
    }


def _close(event, intent_state, message, **attrs):
    response = {
        "sessionState": {
            "sessionAttributes": _attrs(event, **attrs),
            "dialogAction": {"type": "Close"},
            "intent": _intent(event, intent_state),
        },
    }
    if message is not None:
        response["messages"] = [{"contentType": "PlainText", "content": message}]
    return response


# Helpers


def _slot_value(slots, name):
    """The slot's resolved value (dates come back as YYYY-MM-DD), or None."""
    slot = slots.get(name)
    if not slot or not slot.get("value"):
        return None
    value = slot["value"]
    return value.get("interpretedValue") or value.get("originalValue")


def _get_or_create_state(tables, call_id):
    state = call_state.get_call_state(tables["call_state"], call_id)
    if state is not None:
        return state
    try:
        state = call_state.create_call_state(tables["call_state"], call_id)
        audit.log_event(tables["audit"], call_id, "call_start", "started")
        return state
    except ClientError as err:
        # Another turn created it first.
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return call_state.get_call_state(tables["call_state"], call_id)


def _tables():
    global _tables_cache
    if _tables_cache is None:
        dynamodb = boto3.resource("dynamodb")
        _tables_cache = {
            "call_state": dynamodb.Table(os.environ["CALL_STATE_TABLE"]),
            "customer": dynamodb.Table(os.environ["CUSTOMER_TABLE"]),
            "accounts": dynamodb.Table(os.environ["ACCOUNTS_TABLE"]),
            "cards": dynamodb.Table(os.environ["CARDS_TABLE"]),
            "transactions": dynamodb.Table(os.environ["TRANSACTIONS_TABLE"]),
            "payments": dynamodb.Table(os.environ["PAYMENTS_TABLE"]),
            "audit": dynamodb.Table(os.environ["AUDIT_LOG_TABLE"]),
        }
    return _tables_cache
