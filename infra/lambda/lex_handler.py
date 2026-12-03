"""Lex V2 code hook for Credit-Card-Services-Bot.

Lex calls this on each turn. It runs identify and verify (common/auth.py),
answers CheckBalance, RecentTransactions, and PaymentStatus at Level 1
(common/bank_api.py), sends open-ended requests at Level 1 to the AI
agent (common/agent.py), ends the call on EndCall, tells Lex what to
do next, and sets session attributes that the Connect flow reads:
- verified = "true" once the caller reaches Level 1
- escalate = "true" (with escalate_reason) after 3 failed tries

Agentic mode (on unless AGENTIC_MODE is "off"): at Level 1 the agent
hears every request first, even one Lex matched to a read intent. Lex's
match is the backup, used if the agent fails or cannot tell. After each
answer Lex keeps listening (ElicitIntent) instead of handing the call
back to Connect's "anything else?" step. The agent may answer up to 3
read requests in one turn, and is told which reads were done earlier
(names only) and its last clarifying question.

Rules kept here:
- No LLM before Level 1. Identify and verify are code only.
- Slot values (card last 4, SSN last 4, date of birth) are never put in
  session attributes, messages, or logs.
- A failed verify never says which answer was wrong.

The call ID is the Lex session ID, which Connect sets to its contact ID.
"""

import os

import boto3
from botocore.exceptions import ClientError

from common import agent, audit, auth, bank_api, call_state, escalation, replies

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

# Agent turns (FallbackIntent at Level 1). Fixed text, never from the model.
MAX_MISUNDERSTANDINGS = 2
MSG_UNCLEAR = "Sorry, I didn't catch that. What can I help you with?"
MSG_MISUNDERSTOOD = "I'm sorry, I'm having trouble understanding."
MSG_NOT_AVAILABLE = "I'm sorry, I can't make changes to your account by phone yet."
# Agentic mode: said after each answer while Lex keeps listening.
MSG_FOLLOW_UP = "What else can I help you with?"
# Agentic mode: a blank turn (Lex heard nothing) is not a misunderstanding.
# Ask again; 3 blank turns in a row transfer to a human.
MAX_SILENCES = 3
MSG_NO_INPUT = "Sorry, I didn't hear anything. What can I help you with?"
MSG_NO_INPUT_TRANSFER = "I'm sorry, I'm having trouble hearing you."
MSG_TRANSFER = {
    "caller_request": "Sure.",
    "upset": "I'm sorry for the trouble.",
    "out_of_scope": "I'm sorry, I can only help with your credit card account.",
}

# Off switch for agentic mode: set this Lambda setting to "off" to go back
# to Lex picking the read action and the agent only hearing what Lex missed.
AGENTIC_SETTING = "AGENTIC_MODE"
READ_INTENTS = ("CheckBalance", "RecentTransactions", "PaymentStatus")
# Session attribute holding the agent's last clarifying question (no digits,
# checked by agent.safe_question), so the caller's short answer makes sense.
QUESTION_ATTR = "agent_question"
# Session attribute counting blank turns in a row. Every other response
# drops it (see _attrs), so any real turn resets the count.
SILENCE_ATTR = "silence_count"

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
    if intent_name in READ_INTENTS:
        heard = (event.get("inputTranscript") or "").strip()
        if state["verification_level"] >= 1 and heard and _agentic():
            # The agent hears it first; Lex's match is the backup.
            return _agent_turn(event, tables, call_id, state, backup=intent_name)
        return _lex_read(event, tables, call_id, state, intent_name)
    if intent_name == "FallbackIntent":
        return _agent_turn(event, tables, call_id, state)
    return _delegate(event)


def _agentic():
    return os.environ.get(AGENTIC_SETTING, "on").strip().lower() != "off"


def _lex_read(event, tables, call_id, state, intent_name):
    """Run the read action Lex matched, with the fixed reply."""
    if state["verification_level"] >= 1:
        # Understood, so misunderstandings are no longer "in a row".
        _reset_misunderstandings(tables, call_id, state)
    if intent_name == "CheckBalance":
        return _check_balance(event, tables, call_id, state)
    if intent_name == "RecentTransactions":
        return _recent_transactions(event, tables, call_id, state)
    return _payment_status(event, tables, call_id, state)


def _authentication(event, tables, call_id, state):
    slots = event["sessionState"]["intent"].get("slots") or {}
    card = _slot_value(slots, CARD)
    ssn = _slot_value(slots, SSN)
    dob = _slot_value(slots, DOB)

    if state["verification_level"] >= 1:
        # Already verified, so this is a stray match: Lex read a short or
        # garbled sentence as a card answer (the transcript is hidden, so the
        # agent cannot use it). Never re-verify; ask again, and 2 in a row escalate.
        return _misunderstood(event, tables, call_id, state, None)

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


class _ActionFailed(Exception):
    """A read action could not be completed. Already audited and recorded."""


def _check_balance(event, tables, call_id, state, agent_reply=None):
    """Read action, Level 1. Speaks balance, minimum due, and due date.

    agent_reply: the model's reply with placeholders, used only if it
    passes agent.safe_reply; otherwise the fixed reply is used.
    """
    if state["verification_level"] < 1:
        return _close(event, "Failed", MSG_NOT_VERIFIED)
    return _speak_reads(event, tables, call_id, state, [("get_balance", {"reply": agent_reply})])


def _recent_transactions(event, tables, call_id, state, agent_reply=None, agent_count=None):
    """Read action, Level 1. Speaks up to 5 transactions, newest first."""
    if state["verification_level"] < 1:
        return _close(event, "Failed", MSG_NOT_VERIFIED)
    tool_input = {"reply": agent_reply, "count": agent_count}
    return _speak_reads(
        event, tables, call_id, state, [("get_recent_transactions", tool_input)]
    )


def _payment_status(event, tables, call_id, state, agent_reply=None):
    """Read action, Level 1. Speaks the most recent payment."""
    if state["verification_level"] < 1:
        return _close(event, "Failed", MSG_NOT_VERIFIED)
    return _speak_reads(
        event, tables, call_id, state, [("get_latest_payment", {"reply": agent_reply})]
    )


def _speak_reads(event, tables, call_id, state, steps, extra=None):
    """Run one or more read actions (caller is Level 1) and speak one reply.

    steps: (tool, input) pairs, run in order. If any fails, the call
    escalates (action_failed). extra: a fixed sentence said after the answers.
    """
    builders = {
        "get_balance": _balance_message,
        "get_recent_transactions": _transactions_message,
        "get_latest_payment": _payment_message,
    }
    parts = []
    for tool, tool_input in steps:
        try:
            parts.append(builders[tool](event, tables, call_id, state, tool_input))
        except _ActionFailed:
            return _escalate(event, tables, call_id, "action_failed", MSG_ACTION_FAILED)
    if extra:
        parts.append(extra)
    return _answer(event, " ".join(parts))


def _run_read(tables, call_id, state, name, build):
    """Audit and record one read action around build(), which returns the message."""
    action = {"action": name}
    audit.log_event(tables["audit"], call_id, "action_requested", "requested", details=action)
    try:
        message = build()
    except (bank_api.BankApiError, replies.UnfilledPlaceholder, ClientError):
        audit.log_event(tables["audit"], call_id, "action_result", "error", details=action)
        _record(tables, call_id, state, name, done=False)
        raise _ActionFailed(name)
    audit.log_event(tables["audit"], call_id, "action_result", "success", details=action)
    _record(tables, call_id, state, name, done=True)
    return message


def _balance_message(event, tables, call_id, state, tool_input):
    def build():
        balance = bank_api.get_balance(tables, state["customer_id"], state["account_id"])
        if balance["balance"] <= 0:
            template = MSG_BALANCE_ZERO
        else:
            template = agent.safe_reply("get_balance", tool_input.get("reply")) or MSG_BALANCE
        return replies.fill(template, balance)

    return _run_read(tables, call_id, state, "get_balance", build)


def _transactions_message(event, tables, call_id, state, tool_input):
    slots = event["sessionState"]["intent"].get("slots") or {}
    spoken = tool_input.get("count")
    if spoken is None:
        spoken = _slot_value(slots, COUNT)
    asked = _requested_count(spoken)
    count = min(asked, bank_api.MAX_TRANSACTIONS)

    def build():
        transactions = bank_api.get_recent_transactions(tables, state["account_id"], count)
        template = agent.safe_reply("get_recent_transactions", tool_input.get("reply"))
        if template and transactions:
            return replies.fill(template, _transactions_values(transactions))
        return replies.fill(*_transactions_reply(transactions, capped=asked > count))

    return _run_read(tables, call_id, state, "get_recent_transactions", build)


def _payment_message(event, tables, call_id, state, tool_input):
    def build():
        payment = bank_api.get_latest_payment(tables, state["account_id"])
        template, values = _payment_reply(payment)
        if payment is not None:
            template = agent.safe_reply("get_latest_payment", tool_input.get("reply")) or template
        return replies.fill(template, values)

    return _run_read(tables, call_id, state, "get_latest_payment", build)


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
        "status": payment["status"],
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


def _transactions_values(transactions):
    """Values for a model reply: {count} and {transactions}, the list read by code."""
    items = "".join(MSG_TXN_ITEM % (i, i, i) for i in range(1, len(transactions) + 1))
    _, values = _transactions_reply(transactions, capped=False)
    return {"count": len(transactions), "transactions": replies.fill(items, values).strip()}


def _agent_turn(event, tables, call_id, state, backup=None):
    """Open-ended request at Level 1 or higher.

    Agentic mode: the model may pick several tools (agent.plan), told what
    was done earlier in the call (names only) and its last clarifying
    question. Classic mode: one tool (agent.decide). Either way code checks
    the picks and runs them. Below Level 1 the model is never called (spec:
    no LLM until Level 1).

    backup: the read intent Lex matched, if any. It runs instead when the
    model fails or cannot tell, since Lex already understood the request.
    """
    if state["verification_level"] < 1:
        return _close(event, "Failed", None)

    heard = event.get("inputTranscript", "")
    if _agentic() and not (heard or "").strip():
        return _silence(event, tables, call_id)
    try:
        if _agentic():
            steps = agent.plan(
                heard,
                history=state.get("actions_done") or [],
                last_question=_attrs(event).get(QUESTION_ATTR),
            )
        else:
            steps = [agent.decide(heard)]
    except agent.AgentError:
        if backup:
            return _lex_read(event, tables, call_id, state, backup)
        return _escalate(event, tables, call_id, "agent_error", MSG_ACTION_FAILED)

    for step in steps:
        audit.log_event(tables["audit"], call_id, "intent_detected", step["tool"])

    # agent.plan returns one of: transfer_to_human, end_call, or unclear
    # alone; or read tools, maybe followed by not_available.
    first = steps[0]
    if first["tool"] == "unclear":
        if backup:
            return _lex_read(event, tables, call_id, state, backup)
        return _misunderstood(event, tables, call_id, state, first["input"].get("question"))

    _reset_misunderstandings(tables, call_id, state)
    if first["tool"] == "transfer_to_human":
        reason = first["input"].get("reason")
        reason = reason if reason in agent.ESCALATE_REASONS else "caller_request"
        return _escalate(event, tables, call_id, reason, MSG_TRANSFER[reason])
    if first["tool"] == "end_call":
        return _end_call(event, tables, call_id)

    reads = [(s["tool"], s["input"]) for s in steps if s["tool"] in agent.READ_TOOLS]
    wants_change = any(s["tool"] == "not_available" for s in steps)
    if not reads:
        _record(tables, call_id, state, "not_available", done=False)
        return _answer(event, MSG_NOT_AVAILABLE)
    response = _speak_reads(
        event, tables, call_id, state, reads, extra=MSG_NOT_AVAILABLE if wants_change else None
    )
    if wants_change and "escalate" not in response["sessionState"]["sessionAttributes"]:
        _record(tables, call_id, state, "not_available", done=False)
    return response


def _silence(event, tables, call_id):
    """Agentic mode: Lex heard nothing. Ask again; 3 in a row escalate.

    Not counted as a misunderstanding. The agent's last question, if any,
    is kept so the caller can still answer it.
    """
    audit.log_event(tables["audit"], call_id, "intent_detected", "no_input")
    try:
        count = int(_attrs(event, keep_silence=True).get(SILENCE_ATTR) or 0) + 1
    except (TypeError, ValueError):
        count = 1
    if count >= MAX_SILENCES:
        return _escalate(event, tables, call_id, "no_input", MSG_NO_INPUT_TRANSFER)
    return {
        "sessionState": {
            "sessionAttributes": _attrs(event, **{SILENCE_ATTR: str(count)}),
            "dialogAction": {"type": "ElicitIntent"},
        },
        "messages": [{"contentType": "PlainText", "content": MSG_NO_INPUT}],
    }


def _misunderstood(event, tables, call_id, state, question):
    """Count a misunderstanding. 2 in a row escalates; otherwise ask again."""
    count = state.get("misunderstanding_count", 0) + 1
    call_state.update_call_state(tables["call_state"], call_id, {"misunderstanding_count": count})
    if count >= MAX_MISUNDERSTANDINGS:
        return _escalate(event, tables, call_id, "misunderstood_twice", MSG_MISUNDERSTOOD)
    question = agent.safe_question(question)
    attrs = _attrs(event)
    attrs.pop(QUESTION_ATTR, None)
    if question and _agentic():
        attrs[QUESTION_ATTR] = question
    return {
        "sessionState": {
            "sessionAttributes": attrs,
            "dialogAction": {"type": "ElicitIntent"},
        },
        "messages": [{"contentType": "PlainText", "content": question or MSG_UNCLEAR}],
    }


def _reset_misunderstandings(tables, call_id, state):
    if state.get("misunderstanding_count"):
        call_state.update_call_state(tables["call_state"], call_id, {"misunderstanding_count": 0})


def _end_call(event, tables, call_id):
    """Caller said no to "anything else?". Log call_end and clear call state.

    No message here: the Connect flow says goodbye and hangs up.
    """
    if call_state.get_call_state(tables["call_state"], call_id) is not None:
        audit.log_event(tables["audit"], call_id, "call_end", "ended")
    call_state.clear_call_state(tables["call_state"], call_id)
    # ended tells the Connect flow to say goodbye when the model chose
    # end_call (the intent is then FallbackIntent, not EndCall).
    return _close(event, "Fulfilled", None, ended="true")


def _record(tables, call_id, state, name, done):
    """Remember what the caller asked for, and what succeeded, for escalation."""
    changes = {"last_request": name}
    actions_done = list(state.get("actions_done") or [])
    if done and name not in actions_done:
        changes["actions_done"] = actions_done + [name]
    state.update(call_state.update_call_state(tables["call_state"], call_id, changes))


def _escalate(event, tables, call_id, reason, message=MSG_ESCALATE):
    audit.log_event(
        tables["audit"], call_id, "escalation", "escalated", details={"reason": reason}
    )
    # Summary for the human agent: logged, and passed to Connect, which
    # saves it on the contact and reads the whisper to the agent.
    fields = escalation.build_summary(
        tables, call_state.get_call_state(tables["call_state"], call_id), reason
    )
    escalation.log_summary(call_id, fields)
    summary_attrs = {f"esc_{key}": value for key, value in fields.items() if key != "reason"}
    summary_attrs["esc_whisper"] = escalation.whisper(fields)
    # "Fulfilled", not "Failed": Connect sends a Failed intent down its
    # error branch and would skip the escalate check. escalate="true"
    # carries the decision.
    return _close(
        event, "Fulfilled", message, escalate="true", escalate_reason=reason, **summary_attrs
    )


# Lex responses


def _attrs(event, keep_silence=False, **changes):
    attrs = dict(event["sessionState"].get("sessionAttributes") or {})
    if not keep_silence:
        # Any response except a silence re-prompt resets the blank-turn count.
        attrs.pop(SILENCE_ATTR, None)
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


def _answer(event, message):
    """Speak an answer at Level 1.

    Agentic mode: add a follow-up and keep listening (ElicitIntent), so the
    agent carries the conversation. Connect only gets the call back on
    goodbye or escalation. Otherwise close, and Connect asks "anything else?".
    """
    if not _agentic():
        return _close(event, "Fulfilled", message)
    attrs = _attrs(event)
    attrs.pop(QUESTION_ATTR, None)  # answered, so the question is done
    return {
        "sessionState": {
            "sessionAttributes": attrs,
            "dialogAction": {"type": "ElicitIntent"},
        },
        "messages": [{"contentType": "PlainText", "content": f"{message} {MSG_FOLLOW_UP}"}],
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
