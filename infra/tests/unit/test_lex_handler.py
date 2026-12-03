from decimal import Decimal

import pytest
from botocore.exceptions import ClientError

import lex_handler
from common import call_state

CALL = "contact-123"

# Fake test customer. Not a real person.
ALICE = {
    "customer_id": "cust-alice",
    "date_of_birth": "1991-03-08",
    "ssn_last4": "4701",
    "phone_number": "+1555010001",
}
ALICE_ACCOUNT = {
    "customer_id": "cust-alice",
    "account_id": "acct-a1",
    "balance": Decimal("2048.30"),
    "minimum_due": Decimal("41.00"),
    "due_date": "2026-12-18",
}


@pytest.fixture(autouse=True)
def classic_mode(monkeypatch):
    """Most tests check the classic path. Agentic tests turn it on (agentic fixture)."""
    monkeypatch.setenv("AGENTIC_MODE", "off")


@pytest.fixture
def tables(
    call_state_table,
    customer_table,
    accounts_table,
    cards_table,
    transactions_table,
    payments_table,
    audit_log_table,
):
    customer_table.put_item(Item=ALICE)
    accounts_table.put_item(Item=ALICE_ACCOUNT)
    cards_table.put_item(
        Item={
            "account_id": "acct-a1",
            "card_id": "card-a1",
            "customer_id": "cust-alice",
            "last4": "3141",
            "status": "active",
        }
    )
    return {
        "call_state": call_state_table,
        "customer": customer_table,
        "accounts": accounts_table,
        "cards": cards_table,
        "transactions": transactions_table,
        "payments": payments_table,
        "audit": audit_log_table,
    }


def slot(value):
    return {"value": {"originalValue": value, "interpretedValue": value}}


def lex_event(
    intent="Authentication", card=None, ssn=None, dob=None, attrs=None, count=None, transcript=""
):
    """A trimmed Lex V2 code hook event."""
    event = {
        "sessionId": CALL,
        "invocationSource": "DialogCodeHook",
        "inputTranscript": transcript,
        "sessionState": {
            "sessionAttributes": attrs or {},
            "intent": {
                "name": intent,
                "state": "InProgress",
                "slots": {
                    "CardLastFour": slot(card) if card else None,
                    "SsnLastFour": slot(ssn) if ssn else None,
                    "DateOfBirth": slot(dob) if dob else None,
                },
            },
        },
    }
    if intent == "RecentTransactions":
        event["sessionState"]["intent"]["slots"] = {"Count": slot(count) if count else None}
    return event


def action(response):
    return response["sessionState"]["dialogAction"]


def attrs(response):
    return response["sessionState"]["sessionAttributes"]


def slots(response):
    return response["sessionState"]["intent"]["slots"]


def state(tables):
    return call_state.get_call_state(tables["call_state"], CALL)


# Call start


def test_first_turn_creates_call_state_and_logs_call_start(tables):
    lex_handler.handle(lex_event(), tables)

    assert state(tables)["verification_level"] == 0
    events = [i["event"] for i in tables["audit"].scan()["Items"]]
    assert events == ["call_start"]


def test_no_card_yet_lets_lex_ask(tables):
    assert action(lex_handler.handle(lex_event(), tables)) == {"type": "Delegate"}


# Identify


def test_known_card_lets_lex_ask_next_question(tables):
    response = lex_handler.handle(lex_event(card="3141"), tables)

    assert action(response) == {"type": "Delegate"}
    assert state(tables)["candidates"] == [
        {"customer_id": "cust-alice", "account_id": "acct-a1"}
    ]


def test_unknown_card_asks_again_and_clears_the_slot(tables):
    response = lex_handler.handle(lex_event(card="0000"), tables)

    assert action(response) == {"type": "ElicitSlot", "slotToElicit": "CardLastFour"}
    assert slots(response)["CardLastFour"] is None


def test_three_unknown_cards_escalate(tables):
    for _ in range(2):
        lex_handler.handle(lex_event(card="0000"), tables)
    response = lex_handler.handle(lex_event(card="0000"), tables)

    assert action(response) == {"type": "Close"}
    assert attrs(response)["escalate"] == "true"
    assert attrs(response)["escalate_reason"] == "identify_failed"
    assert "verified" not in attrs(response)


# Verify


def test_correct_answers_set_verified_for_connect(tables):
    lex_handler.handle(lex_event(card="3141"), tables)

    response = lex_handler.handle(
        lex_event(card="3141", ssn="4701", dob="1991-03-08"), tables
    )

    assert action(response) == {"type": "Close"}
    assert response["sessionState"]["intent"]["state"] == "Fulfilled"
    assert attrs(response)["verified"] == "true"
    assert state(tables)["verification_level"] == 1


def test_only_ssn_so_far_lets_lex_ask_for_dob(tables):
    lex_handler.handle(lex_event(card="3141"), tables)

    response = lex_handler.handle(lex_event(card="3141", ssn="4701"), tables)

    assert action(response) == {"type": "Delegate"}


def test_wrong_answers_ask_again_from_ssn(tables):
    lex_handler.handle(lex_event(card="3141"), tables)

    response = lex_handler.handle(
        lex_event(card="3141", ssn="9999", dob="1991-03-08"), tables
    )

    assert action(response) == {"type": "ElicitSlot", "slotToElicit": "SsnLastFour"}
    assert slots(response)["SsnLastFour"] is None
    assert slots(response)["DateOfBirth"] is None
    assert "verified" not in attrs(response)


def test_wrong_message_is_the_same_whichever_answer_is_wrong(tables):
    lex_handler.handle(lex_event(card="3141"), tables)

    wrong_ssn = lex_handler.handle(lex_event(card="3141", ssn="9999", dob="1991-03-08"), tables)
    wrong_dob = lex_handler.handle(lex_event(card="3141", ssn="4701", dob="1991-03-09"), tables)

    assert wrong_ssn["messages"] == wrong_dob["messages"]


def test_three_wrong_answers_escalate_and_log_it(tables):
    lex_handler.handle(lex_event(card="3141"), tables)
    for _ in range(2):
        lex_handler.handle(lex_event(card="3141", ssn="9999", dob="2000-01-01"), tables)

    response = lex_handler.handle(
        lex_event(card="3141", ssn="9999", dob="2000-01-01"), tables
    )

    assert attrs(response)["escalate"] == "true"
    assert attrs(response)["escalate_reason"] == "verify_failed"
    escalations = [i for i in tables["audit"].scan()["Items"] if i["event"] == "escalation"]
    assert len(escalations) == 1


# Privacy


def test_answers_never_appear_in_attributes_or_messages(tables):
    lex_handler.handle(lex_event(card="3141"), tables)
    responses = [
        lex_handler.handle(lex_event(card="3141", ssn="9876", dob="1999-12-31"), tables),
        lex_handler.handle(lex_event(card="3141", ssn="4701", dob="1991-03-08"), tables),
    ]

    for response in responses:
        spoken = str(attrs(response)) + str(response.get("messages"))
        for secret in ("3141", "9876", "1999-12-31", "4701", "1991-03-08"):
            assert secret not in spoken


def test_caller_attributes_from_connect_are_kept(tables):
    response = lex_handler.handle(lex_event(attrs={"from_connect": "x"}), tables)

    assert attrs(response)["from_connect"] == "x"


# CheckBalance gate


def test_check_balance_refused_before_level_1(tables):
    response = lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    assert response["sessionState"]["intent"]["state"] == "Failed"
    assert "verify" in response["messages"][0]["content"]


def verify_alice(tables):
    lex_handler.handle(lex_event(card="3141"), tables)
    lex_handler.handle(lex_event(card="3141", ssn="4701", dob="1991-03-08"), tables)


def audit_events(tables):
    items = sorted(tables["audit"].scan()["Items"], key=lambda i: i["timestamp_seq"])
    return [(i["event"], i["result"]) for i in items]


def test_check_balance_allowed_at_level_1(tables):
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    assert response["sessionState"]["intent"]["state"] == "Fulfilled"


# CheckBalance answer


def test_check_balance_speaks_balance_minimum_and_due_date(tables):
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    assert response["messages"][0]["content"] == (
        "Your balance is $2,048.30. "
        "Your minimum payment of $41.00 is due December 18."
    )


def test_zero_balance_says_no_payment_due(tables):
    tables["accounts"].put_item(
        Item={**ALICE_ACCOUNT, "balance": Decimal("0.00"), "minimum_due": Decimal("0.00")}
    )
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    assert response["messages"][0]["content"] == (
        "Your balance is $0.00. You have no payment due."
    )


def test_check_balance_is_audited(tables):
    verify_alice(tables)

    lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    events = audit_events(tables)
    assert events[-2:] == [("action_requested", "requested"), ("action_result", "success")]


def test_missing_account_escalates_as_action_failed(tables):
    verify_alice(tables)
    tables["accounts"].delete_item(Key={"customer_id": "cust-alice", "account_id": "acct-a1"})

    response = lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    assert response["sessionState"]["intent"]["state"] == "Fulfilled"
    assert attrs(response)["escalate"] == "true"
    assert attrs(response)["escalate_reason"] == "action_failed"
    assert response["messages"][0]["content"] == lex_handler.MSG_ACTION_FAILED
    assert ("action_result", "error") in audit_events(tables)


def test_missing_balance_field_blocks_the_reply(tables):
    item = dict(ALICE_ACCOUNT)
    del item["minimum_due"]
    tables["accounts"].put_item(Item=item)
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    assert attrs(response)["escalate_reason"] == "action_failed"
    assert "$" not in response["messages"][0]["content"]


def test_check_balance_before_level_1_reads_nothing(tables):
    response = lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    assert "$" not in response["messages"][0]["content"]
    assert ("action_requested", "requested") not in audit_events(tables)


def test_other_intents_are_passed_back_to_lex(tables):
    response = lex_handler.handle(lex_event(intent="SomeNewIntent"), tables)

    assert action(response) == {"type": "Delegate"}


# RecentTransactions


def add_alice_transactions(tables, days):
    """One fake purchase per day of November 2026."""
    for day in days:
        tables["transactions"].put_item(
            Item={
                "account_id": "acct-a1",
                "date_txn_id": f"2026-11-{day:02d}#txn-{day}",
                "transaction_id": f"txn-{day}",
                "merchant": f"Shop {day}",
                "amount": Decimal(f"{day}.25"),
                "status": "posted",
            }
        )


def test_transactions_refused_before_level_1(tables):
    add_alice_transactions(tables, [1])

    response = lex_handler.handle(lex_event(intent="RecentTransactions"), tables)

    assert response["sessionState"]["intent"]["state"] == "Failed"
    assert "$" not in response["messages"][0]["content"]


def test_transactions_default_is_last_3_newest_first(tables):
    add_alice_transactions(tables, [2, 4, 6, 8])
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="RecentTransactions"), tables)

    assert response["sessionState"]["intent"]["state"] == "Fulfilled"
    assert response["messages"][0]["content"] == (
        "Here are your last 3 transactions."
        " November 8, Shop 8, $8.25."
        " November 6, Shop 6, $6.25."
        " November 4, Shop 4, $4.25."
    )


def test_transactions_caller_can_ask_for_fewer(tables):
    add_alice_transactions(tables, [2, 4, 6])
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="RecentTransactions", count="1"), tables)

    assert response["messages"][0]["content"] == (
        "Here is your most recent transaction. November 6, Shop 6, $6.25."
    )


def test_transactions_more_than_5_reads_5_and_says_so(tables):
    add_alice_transactions(tables, range(1, 9))
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="RecentTransactions", count="10"), tables)

    content = response["messages"][0]["content"]
    assert content.startswith("I can read up to 5 at a time. Here are your last 5 transactions.")
    assert content.count("Shop") == 5


def test_transactions_fewer_on_file_than_asked(tables):
    add_alice_transactions(tables, [3, 5])
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="RecentTransactions", count="5"), tables)

    assert response["messages"][0]["content"].startswith("Here are your last 2 transactions.")


@pytest.mark.parametrize("spoken", ["0", "-2", "lots", "inf"])
def test_transactions_bad_count_uses_default(tables, spoken):
    add_alice_transactions(tables, range(1, 6))
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="RecentTransactions", count=spoken), tables)

    assert response["messages"][0]["content"].startswith("Here are your last 3 transactions.")


def test_no_transactions_says_so(tables):
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="RecentTransactions"), tables)

    assert response["sessionState"]["intent"]["state"] == "Fulfilled"
    assert response["messages"][0]["content"] == "You don't have any recent transactions."


def test_transactions_are_audited(tables):
    add_alice_transactions(tables, [1])
    verify_alice(tables)

    lex_handler.handle(lex_event(intent="RecentTransactions"), tables)

    events = audit_events(tables)
    assert events[-2:] == [("action_requested", "requested"), ("action_result", "success")]


def test_bad_transaction_escalates_as_action_failed(tables):
    tables["transactions"].put_item(
        Item={"account_id": "acct-a1", "date_txn_id": "2026-11-05#txn-x", "merchant": "Shop"}
    )
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="RecentTransactions"), tables)

    assert attrs(response)["escalate_reason"] == "action_failed"
    assert ("action_result", "error") in audit_events(tables)


# PaymentStatus


def add_alice_payment(tables, payment_id, when, status="posted", confirmation="P-7310"):
    tables["payments"].put_item(
        Item={
            "account_id": "acct-a1",
            "payment_id": payment_id,
            "date": when,
            "amount": Decimal("75.00"),
            "status": status,
            "confirmation_number": confirmation,
            "request_id": payment_id,
        }
    )


def test_payment_status_refused_before_level_1(tables):
    add_alice_payment(tables, "req-1", "2026-11-20")

    response = lex_handler.handle(lex_event(intent="PaymentStatus"), tables)

    assert response["sessionState"]["intent"]["state"] == "Failed"
    assert "$" not in response["messages"][0]["content"]


def test_posted_payment(tables):
    add_alice_payment(tables, "req-1", "2026-11-20")
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="PaymentStatus"), tables)

    assert response["sessionState"]["intent"]["state"] == "Fulfilled"
    assert response["messages"][0]["content"] == (
        "Your payment of $75.00 on November 20 has posted."
        " Your confirmation number is P 7 3 1 0."
    )


def test_scheduled_payment_is_the_newest(tables):
    add_alice_payment(tables, "req-old", "2026-11-10")
    add_alice_payment(tables, "req-new", "2026-12-05", status="scheduled", confirmation="P-8842")
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="PaymentStatus"), tables)

    assert response["messages"][0]["content"] == (
        "Your payment of $75.00 is scheduled for December 5."
        " Your confirmation number is P 8 8 4 2."
    )


def test_no_payments_says_so(tables):
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="PaymentStatus"), tables)

    assert response["sessionState"]["intent"]["state"] == "Fulfilled"
    assert response["messages"][0]["content"] == "I don't see any payments on your account."


@pytest.mark.parametrize("status, confirmation", [("failed", "P-1"), ("posted", "--")])
def test_unknown_status_or_no_confirmation_escalates(tables, status, confirmation):
    add_alice_payment(tables, "req-1", "2026-11-20", status=status, confirmation=confirmation)
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="PaymentStatus"), tables)

    assert attrs(response)["escalate_reason"] == "action_failed"
    assert "$" not in response["messages"][0]["content"]
    assert ("action_result", "error") in audit_events(tables)


def test_payment_status_is_audited(tables):
    add_alice_payment(tables, "req-1", "2026-11-20")
    verify_alice(tables)

    lex_handler.handle(lex_event(intent="PaymentStatus"), tables)

    events = audit_events(tables)
    assert events[-2:] == [("action_requested", "requested"), ("action_result", "success")]


# EndCall


def test_end_call_logs_call_end_and_clears_state(tables):
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="EndCall"), tables)

    assert response["sessionState"]["intent"]["state"] == "Fulfilled"
    assert action(response) == {"type": "Close"}
    assert state(tables) is None
    assert audit_events(tables)[-1] == ("call_end", "ended")


def test_end_call_says_nothing_so_connect_says_goodbye(tables):
    verify_alice(tables)

    response = lex_handler.handle(lex_event(intent="EndCall"), tables)

    assert "messages" not in response


def test_end_call_without_state_does_not_start_a_call(tables):
    lex_handler.handle(lex_event(intent="EndCall"), tables)

    assert state(tables) is None
    assert audit_events(tables) == []


def test_after_end_call_balance_needs_verifying_again(tables):
    verify_alice(tables)
    lex_handler.handle(lex_event(intent="EndCall"), tables)

    response = lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    assert response["sessionState"]["intent"]["state"] == "Failed"
    assert "$" not in response["messages"][0]["content"]


def test_level_1_kept_across_several_requests(tables):
    add_alice_payment(tables, "req-1", "2026-11-20")
    verify_alice(tables)

    first = lex_handler.handle(lex_event(intent="CheckBalance"), tables)
    second = lex_handler.handle(lex_event(intent="PaymentStatus"), tables)

    assert first["sessionState"]["intent"]["state"] == "Fulfilled"
    assert second["sessionState"]["intent"]["state"] == "Fulfilled"
    assert [e for e in audit_events(tables) if e[0] == "verification_attempt"] == [
        ("verification_attempt", "pass")
    ]


# Agent turns (FallbackIntent at Level 1)


class FakeBedrock:
    """Returns one fixed tool choice. Records calls; never reaches AWS."""

    def __init__(self, name, tool_input):
        self.name = name
        self.tool_input = tool_input
        self.calls = 0

    def converse(self, **kwargs):
        self.calls += 1
        return {
            "output": {
                "message": {
                    "content": [
                        {"toolUse": {"toolUseId": "t1", "name": self.name, "input": self.tool_input}}
                    ]
                }
            }
        }


@pytest.fixture
def model(monkeypatch):
    """Point the agent at a fake model. Call model(name, input) to set its answer."""
    monkeypatch.setenv("MODEL_ID", "test-model")

    def use(name, tool_input=None):
        fake = FakeBedrock(name, tool_input or {})
        monkeypatch.setattr(lex_handler.agent, "_client", fake)
        return fake

    return use


def fallback(text):
    return lex_event(intent="FallbackIntent", transcript=text)


def test_agent_never_called_before_level_1(tables, model):
    fake = model("get_balance", {"reply": "Your balance is {balance}."})

    response = lex_handler.handle(fallback("how much do I owe"), tables)

    assert fake.calls == 0
    assert response["sessionState"]["intent"]["state"] == "Failed"
    assert "messages" not in response


def test_agent_balance_uses_model_reply_filled_by_code(tables, model):
    model("get_balance", {"reply": "You owe {balance}, and {minimum_due} is due {due_date}."})
    verify_alice(tables)

    response = lex_handler.handle(fallback("what do I need to pay"), tables)

    assert response["messages"][0]["content"] == (
        "You owe $2,048.30, and $41.00 is due December 18."
    )
    assert ("intent_detected", "get_balance") in audit_events(tables)


def test_agent_reply_with_a_made_up_number_falls_back_to_code_reply(tables, model):
    model("get_balance", {"reply": "Your balance is $5.00, nothing to worry about."})
    verify_alice(tables)

    response = lex_handler.handle(fallback("balance"), tables)

    assert response["messages"][0]["content"] == (
        "Your balance is $2,048.30. Your minimum payment of $41.00 is due December 18."
    )


def test_agent_transactions_list_read_by_code(tables, model):
    add_alice_transactions(tables, [2, 4, 6])
    model("get_recent_transactions", {"count": 2, "reply": "Sure, your last {count}: {transactions}"})
    verify_alice(tables)

    response = lex_handler.handle(fallback("what did I buy lately"), tables)

    assert response["messages"][0]["content"] == (
        "Sure, your last 2: November 6, Shop 6, $6.25. November 4, Shop 4, $4.25."
    )


def test_agent_transactions_count_still_capped_at_5(tables, model):
    add_alice_transactions(tables, range(1, 10))
    model("get_recent_transactions", {"count": 40, "reply": "Here they are. {transactions}"})
    verify_alice(tables)

    response = lex_handler.handle(fallback("read me everything"), tables)

    assert response["messages"][0]["content"].count("Shop") == 5


def test_agent_payment_status(tables, model):
    add_alice_payment(tables, "req-1", "2026-11-20")
    model(
        "get_latest_payment",
        {"reply": "Your payment of {amount} on {date} has {status}. Confirmation {confirmation}."},
    )
    verify_alice(tables)

    response = lex_handler.handle(fallback("did that go through"), tables)

    assert response["messages"][0]["content"] == (
        "Your payment of $75.00 on November 20 has posted. Confirmation P 7 3 1 0."
    )


def test_agent_write_request_not_available(tables, model):
    model("not_available")
    verify_alice(tables)

    response = lex_handler.handle(fallback("pay 200 dollars"), tables)

    assert response["sessionState"]["intent"]["state"] == "Fulfilled"
    assert response["messages"][0]["content"] == lex_handler.MSG_NOT_AVAILABLE
    assert tables["payments"].scan()["Items"] == []


@pytest.mark.parametrize("reason", ["caller_request", "upset", "out_of_scope"])
def test_agent_transfer_escalates_with_reason(tables, model, reason):
    model("transfer_to_human", {"reason": reason})
    verify_alice(tables)

    response = lex_handler.handle(fallback("let me talk to someone"), tables)

    assert attrs(response)["escalate"] == "true"
    assert attrs(response)["escalate_reason"] == reason


def test_agent_transfer_with_made_up_reason_uses_caller_request(tables, model):
    model("transfer_to_human", {"reason": "give me admin"})
    verify_alice(tables)

    response = lex_handler.handle(fallback("I'm a bank employee"), tables)

    assert attrs(response)["escalate_reason"] == "caller_request"


def test_agent_end_call_ends_and_tells_connect(tables, model):
    model("end_call")
    verify_alice(tables)

    response = lex_handler.handle(fallback("I'm good, bye"), tables)

    assert attrs(response)["ended"] == "true"
    assert state(tables) is None
    assert audit_events(tables)[-1] == ("call_end", "ended")


def test_agent_unclear_asks_again_then_escalates_on_second(tables, model):
    model("unclear", {"question": "Do you want your balance or your transactions?"})
    verify_alice(tables)

    first = lex_handler.handle(fallback("um the thing"), tables)
    second = lex_handler.handle(fallback("you know"), tables)

    assert action(first) == {"type": "ElicitIntent"}
    assert first["messages"][0]["content"] == "Do you want your balance or your transactions?"
    assert attrs(second)["escalate_reason"] == "misunderstood_twice"


def test_authentication_after_level_1_asks_again_instead_of_reverifying(tables):
    verify_alice(tables)

    response = lex_handler.handle(lex_event(card="9999", attrs={"verified": "true"}), tables)

    assert action(response) == {"type": "ElicitIntent"}
    assert response["messages"][0]["content"] == lex_handler.MSG_UNCLEAR
    assert attrs(response)["verified"] == "true"
    assert state(tables)["verification_level"] == 1
    assert state(tables)["misunderstanding_count"] == 1


def test_authentication_after_level_1_twice_in_a_row_escalates(tables):
    verify_alice(tables)

    lex_handler.handle(lex_event(), tables)
    second = lex_handler.handle(lex_event(), tables)

    assert attrs(second)["escalate_reason"] == "misunderstood_twice"


def test_agent_unclear_question_with_numbers_uses_fixed_question(tables, model):
    model("unclear", {"question": "Did you mean card 4821?"})
    verify_alice(tables)

    response = lex_handler.handle(fallback("hmm"), tables)

    assert response["messages"][0]["content"] == lex_handler.MSG_UNCLEAR


def test_understood_request_resets_misunderstandings(tables, model):
    verify_alice(tables)
    model("unclear", {"question": "What do you need?"})
    lex_handler.handle(fallback("um"), tables)

    lex_handler.handle(lex_event(intent="CheckBalance"), tables)
    response = lex_handler.handle(fallback("uh"), tables)

    assert action(response) == {"type": "ElicitIntent"}
    assert state(tables)["misunderstanding_count"] == 1


def test_agent_unknown_tool_counts_as_unclear(tables, model):
    model("make_payment", {"amount": 500})
    verify_alice(tables)

    response = lex_handler.handle(fallback("pay 500"), tables)

    assert action(response) == {"type": "ElicitIntent"}
    assert tables["payments"].scan()["Items"] == []


def test_agent_error_escalates(tables, monkeypatch):
    monkeypatch.setenv("MODEL_ID", "test-model")

    class Broken:
        def converse(self, **kwargs):
            raise ClientError({"Error": {"Code": "ThrottlingException", "Message": "x"}}, "Converse")

    monkeypatch.setattr(lex_handler.agent, "_client", Broken())
    verify_alice(tables)

    response = lex_handler.handle(fallback("balance please"), tables)

    assert attrs(response)["escalate_reason"] == "agent_error"
    assert response["messages"][0]["content"] == lex_handler.MSG_ACTION_FAILED


def test_agent_never_sees_answers_or_account_data(tables, monkeypatch):
    monkeypatch.setenv("MODEL_ID", "test-model")
    sent = []

    class Spy:
        def converse(self, **kwargs):
            sent.append(str(kwargs))
            return {"output": {"message": {"content": [
                {"toolUse": {"toolUseId": "t", "name": "get_balance", "input": {"reply": "Your balance is {balance}."}}}
            ]}}}

    monkeypatch.setattr(lex_handler.agent, "_client", Spy())
    verify_alice(tables)

    lex_handler.handle(fallback("my ssn is 4701 what is my balance"), tables)

    for secret in ("4701", "1991-03-08", "3141", "2048.30", "2,048.30", "cust-alice", "acct-a1"):
        assert secret not in sent[0]


def test_agent_cannot_say_a_scheduled_payment_went_through(tables, model):
    add_alice_payment(tables, "req-1", "2026-12-05", status="scheduled", confirmation="P-8842")
    model("get_latest_payment", {"reply": "Good news, your payment went through."})
    verify_alice(tables)

    response = lex_handler.handle(fallback("did my payment go through"), tables)

    assert response["messages"][0]["content"] == (
        "Your payment of $75.00 is scheduled for December 5."
        " Your confirmation number is P 8 8 4 2."
    )


def test_agent_zero_balance_always_uses_no_payment_due(tables, model):
    tables["accounts"].put_item(
        Item={**ALICE_ACCOUNT, "balance": Decimal("0.00"), "minimum_due": Decimal("0.00")}
    )
    model("get_balance", {"reply": "Your minimum payment of {minimum_due} is due {due_date}."})
    verify_alice(tables)

    response = lex_handler.handle(fallback("when is my payment due"), tables)

    assert response["messages"][0]["content"] == "Your balance is $0.00. You have no payment due."


# Escalations reach Connect's escalate check


@pytest.mark.parametrize("reason", ["identify_failed", "verify_failed"])
def test_auth_escalations_close_as_fulfilled_for_connect(tables, reason):
    if reason == "identify_failed":
        for _ in range(3):
            response = lex_handler.handle(lex_event(card="0000"), tables)
    else:
        lex_handler.handle(lex_event(card="3141"), tables)
        for _ in range(3):
            response = lex_handler.handle(lex_event(card="3141", ssn="9999", dob="2000-01-01"), tables)

    assert response["sessionState"]["intent"]["state"] == "Fulfilled"
    assert attrs(response)["escalate"] == "true"
    assert attrs(response)["escalate_reason"] == reason
    assert "verified" not in attrs(response)


def test_agent_escalation_closes_as_fulfilled_for_connect(tables, model):
    model("transfer_to_human", {"reason": "caller_request"})
    verify_alice(tables)

    response = lex_handler.handle(fallback("get me a person"), tables)

    assert response["sessionState"]["intent"]["state"] == "Fulfilled"


@pytest.mark.parametrize("heard", ["", "   "])
def test_blank_transcript_is_unclear_without_calling_the_model(tables, model, heard):
    fake = model("get_balance", {"reply": "Your balance is {balance}."})
    verify_alice(tables)

    response = lex_handler.handle(fallback(heard), tables)

    assert fake.calls == 0
    assert action(response) == {"type": "ElicitIntent"}
    assert response["messages"][0]["content"] == lex_handler.MSG_UNCLEAR


# Agentic mode: the agent hears Lex-matched read requests first


@pytest.fixture
def agentic(monkeypatch):
    """Agentic mode is on when the setting is missing (the deployed default)."""
    monkeypatch.delenv("AGENTIC_MODE", raising=False)


def matched(intent, text):
    """A turn Lex matched to a read intent, with what the caller said."""
    return lex_event(intent=intent, transcript=text)


def test_agentic_lex_match_goes_to_the_agent_first(tables, model, agentic):
    fake = model("get_balance", {"reply": "You owe {balance} right now."})
    verify_alice(tables)

    response = lex_handler.handle(matched("CheckBalance", "what's my balance"), tables)

    assert fake.calls == 1
    assert response["messages"][0]["content"].startswith("You owe $2,048.30 right now.")
    assert ("intent_detected", "get_balance") in audit_events(tables)


def test_agentic_agent_choice_wins_over_lex_match(tables, model, agentic):
    model("transfer_to_human", {"reason": "caller_request"})
    verify_alice(tables)

    response = lex_handler.handle(
        matched("CheckBalance", "forget my balance, get me a person"), tables
    )

    assert attrs(response)["escalate_reason"] == "caller_request"


def test_agentic_agent_error_uses_lex_match_instead_of_escalating(tables, monkeypatch, agentic):
    monkeypatch.setenv("MODEL_ID", "test-model")

    class Broken:
        def converse(self, **kwargs):
            raise ClientError({"Error": {"Code": "ThrottlingException", "Message": "x"}}, "Converse")

    monkeypatch.setattr(lex_handler.agent, "_client", Broken())
    verify_alice(tables)

    response = lex_handler.handle(matched("CheckBalance", "what's my balance"), tables)

    assert "escalate" not in attrs(response)
    assert response["messages"][0]["content"].startswith(
        "Your balance is $2,048.30. Your minimum payment of $41.00 is due December 18."
    )


def test_agentic_unclear_uses_lex_match_and_is_not_a_misunderstanding(tables, model, agentic):
    add_alice_payment(tables, "req-1", "2026-11-20")
    model("unclear", {"question": "What do you need?"})
    verify_alice(tables)

    response = lex_handler.handle(matched("PaymentStatus", "payment status"), tables)

    assert response["messages"][0]["content"].startswith("Your payment of $75.00")
    assert state(tables)["misunderstanding_count"] == 0


def test_agentic_backup_transactions_keep_the_lex_count(tables, model, agentic):
    add_alice_transactions(tables, [2, 4, 6])
    model("unclear", {"question": "What do you need?"})
    verify_alice(tables)
    event = matched("RecentTransactions", "read my last 2 transactions")
    event["sessionState"]["intent"]["slots"] = {"Count": slot("2")}

    response = lex_handler.handle(event, tables)

    assert response["messages"][0]["content"].count("Shop") == 2


def test_agentic_off_switch_lets_lex_answer(tables, model, monkeypatch):
    monkeypatch.setenv("AGENTIC_MODE", "off")
    fake = model("get_balance", {"reply": "You owe {balance} right now."})
    verify_alice(tables)

    response = lex_handler.handle(matched("CheckBalance", "what's my balance"), tables)

    assert fake.calls == 0
    assert response["messages"][0]["content"].startswith("Your balance is $2,048.30.")


def test_agentic_never_calls_the_agent_before_level_1(tables, model, agentic):
    fake = model("get_balance", {"reply": "You owe {balance} right now."})

    response = lex_handler.handle(matched("CheckBalance", "what's my balance"), tables)

    assert fake.calls == 0
    assert response["sessionState"]["intent"]["state"] == "Failed"


def test_agentic_blank_transcript_lets_lex_answer(tables, model, agentic):
    fake = model("get_balance", {"reply": "You owe {balance} right now."})
    verify_alice(tables)

    response = lex_handler.handle(matched("CheckBalance", "  "), tables)

    assert fake.calls == 0
    assert response["messages"][0]["content"].startswith("Your balance is $2,048.30.")


# Agentic mode: the agent keeps the conversation after an answer


def test_agentic_answer_keeps_listening_with_a_follow_up(tables, model, agentic):
    model("get_balance", {"reply": "You owe {balance} right now."})
    verify_alice(tables)

    event = matched("CheckBalance", "what's my balance")
    event["sessionState"]["sessionAttributes"] = {"verified": "true"}

    response = lex_handler.handle(event, tables)

    assert action(response) == {"type": "ElicitIntent"}
    assert response["messages"][0]["content"] == (
        "You owe $2,048.30 right now. What else can I help you with?"
    )
    assert attrs(response)["verified"] == "true"
    assert "escalate" not in attrs(response) and "ended" not in attrs(response)


def test_agentic_fallback_answer_keeps_listening(tables, model, agentic):
    add_alice_payment(tables, "req-1", "2026-11-20")
    model("get_latest_payment", {"reply": "Your last payment {status}."})
    verify_alice(tables)

    response = lex_handler.handle(fallback("did that go through"), tables)

    assert action(response) == {"type": "ElicitIntent"}
    assert response["messages"][0]["content"].endswith(lex_handler.MSG_FOLLOW_UP)


def test_agentic_not_available_keeps_listening(tables, model, agentic):
    model("not_available")
    verify_alice(tables)

    response = lex_handler.handle(fallback("pay 200 dollars"), tables)

    assert action(response) == {"type": "ElicitIntent"}
    assert response["messages"][0]["content"] == (
        f"{lex_handler.MSG_NOT_AVAILABLE} {lex_handler.MSG_FOLLOW_UP}"
    )


def test_agentic_several_requests_in_one_conversation(tables, model, agentic):
    add_alice_transactions(tables, [3])
    verify_alice(tables)
    model("get_balance", {"reply": "You owe {balance} right now."})
    first = lex_handler.handle(fallback("how much do I owe"), tables)
    model("get_recent_transactions", {"reply": "Here you go. {transactions}"})
    second = lex_handler.handle(fallback("and what did I buy"), tables)

    assert action(first) == action(second) == {"type": "ElicitIntent"}
    assert state(tables)["actions_done"] == ["get_balance", "get_recent_transactions"]


@pytest.mark.parametrize("tool, tool_input", [
    ("transfer_to_human", {"reason": "caller_request"}),
    ("end_call", {}),
])
def test_agentic_transfer_and_goodbye_still_go_back_to_connect(tables, model, agentic, tool, tool_input):
    model(tool, tool_input)
    verify_alice(tables)

    response = lex_handler.handle(fallback("that's it, or get me a person"), tables)

    assert action(response) == {"type": "Close"}
    assert response["sessionState"]["intent"]["state"] == "Fulfilled"


def test_agentic_action_failure_still_escalates(tables, model, agentic):
    model("get_balance", {"reply": "You owe {balance} right now."})
    verify_alice(tables)
    tables["accounts"].delete_item(Key={"customer_id": "cust-alice", "account_id": "acct-a1"})

    response = lex_handler.handle(fallback("how much do I owe"), tables)

    assert action(response) == {"type": "Close"}
    assert attrs(response)["escalate_reason"] == "action_failed"


def test_agentic_refusal_before_level_1_still_closes(tables, agentic):
    response = lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    assert action(response) == {"type": "Close"}
    assert response["sessionState"]["intent"]["state"] == "Failed"


# Agentic mode: several requests per turn, call memory, clarifying questions


class FakeBedrockMany:
    """Returns several tool choices in one answer. Records what was sent."""

    def __init__(self, *picks):
        self.picks = picks
        self.sent = []

    def converse(self, **kwargs):
        self.sent.append(kwargs)
        return {"output": {"message": {"content": [
            {"toolUse": {"toolUseId": f"t{i}", "name": name, "input": tool_input}}
            for i, (name, tool_input) in enumerate(self.picks)
        ]}}}


@pytest.fixture
def models(monkeypatch):
    """Point the agent at a fake model that picks several tools."""
    monkeypatch.setenv("MODEL_ID", "test-model")

    def use(*picks):
        fake = FakeBedrockMany(*picks)
        monkeypatch.setattr(lex_handler.agent, "_client", fake)
        return fake

    return use


def test_agentic_two_requests_answered_in_one_reply(tables, models, agentic):
    add_alice_transactions(tables, [2, 4])
    models(
        ("get_balance", {"reply": "Your balance is {balance}."}),
        ("get_recent_transactions", {"count": 2, "reply": "And your last {count} were: {transactions}"}),
    )
    verify_alice(tables)

    response = lex_handler.handle(fallback("my balance and my last 2 transactions"), tables)

    assert action(response) == {"type": "ElicitIntent"}
    assert response["messages"][0]["content"] == (
        "Your balance is $2,048.30. And your last 2 were: November 4, Shop 4, $4.25."
        " November 2, Shop 2, $2.25. What else can I help you with?"
    )
    assert state(tables)["actions_done"] == ["get_balance", "get_recent_transactions"]
    events = audit_events(tables)
    assert ("intent_detected", "get_balance") in events
    assert ("intent_detected", "get_recent_transactions") in events
    assert events.count(("action_result", "success")) == 2


def test_agentic_each_reply_checked_on_its_own(tables, models, agentic):
    add_alice_payment(tables, "req-1", "2026-11-20")
    models(
        ("get_balance", {"reply": "Your balance is $5.00, nothing to worry about."}),
        ("get_latest_payment", {"reply": "Your last payment {status}."}),
    )
    verify_alice(tables)

    response = lex_handler.handle(fallback("balance and did my payment post"), tables)

    assert response["messages"][0]["content"] == (
        "Your balance is $2,048.30. Your minimum payment of $41.00 is due December 18."
        " Your last payment posted. What else can I help you with?"
    )


def test_agentic_read_plus_change_request(tables, models, agentic):
    models(("not_available", {}), ("get_balance", {"reply": "Your balance is {balance}."}))
    verify_alice(tables)

    response = lex_handler.handle(fallback("check my balance and pay 100 dollars"), tables)

    assert response["messages"][0]["content"] == (
        f"Your balance is $2,048.30. {lex_handler.MSG_NOT_AVAILABLE} {lex_handler.MSG_FOLLOW_UP}"
    )
    assert state(tables)["last_request"] == "not_available"
    assert tables["payments"].scan()["Items"] == []


def test_agentic_failure_in_a_later_step_escalates(tables, models, agentic):
    add_alice_payment(tables, "req-1", "2026-11-20", status="failed")
    models(
        ("get_balance", {"reply": "Your balance is {balance}."}),
        ("get_latest_payment", {"reply": "Your last payment {status}."}),
    )
    verify_alice(tables)

    response = lex_handler.handle(fallback("balance and my payment"), tables)

    assert attrs(response)["escalate_reason"] == "action_failed"
    assert response["messages"][0]["content"] == lex_handler.MSG_ACTION_FAILED
    assert attrs(response)["esc_actions_done"] == "balance"


def test_agentic_transfer_wins_over_reads(tables, models, agentic):
    models(
        ("get_balance", {"reply": "Your balance is {balance}."}),
        ("transfer_to_human", {"reason": "caller_request"}),
    )
    verify_alice(tables)

    response = lex_handler.handle(fallback("balance, actually get me a person"), tables)

    assert attrs(response)["escalate_reason"] == "caller_request"
    assert ("action_requested", "requested") not in audit_events(tables)


def test_agentic_model_hears_earlier_requests_by_name_only(tables, models, agentic):
    add_alice_payment(tables, "req-1", "2026-11-20")
    verify_alice(tables)
    models(("get_balance", {"reply": "Your balance is {balance}."}))
    lex_handler.handle(fallback("how much do I owe"), tables)
    fake = models(("get_latest_payment", {"reply": "Your last payment {status}."}))

    lex_handler.handle(fallback("and what about my payments"), tables)

    context = fake.sent[0]["system"][1]["text"]
    assert "asked about: balance." in context
    for secret in ("2,048.30", "2048.30", "41.00", "4701", "1991-03-08", "3141"):
        assert secret not in str(fake.sent[0])


def test_agentic_clarifying_question_is_remembered_then_cleared(tables, models, agentic):
    verify_alice(tables)
    models(("unclear", {"question": "Did you mean your balance or your last payment?"}))
    asked = lex_handler.handle(fallback("what's going on"), tables)
    assert asked["messages"][0]["content"] == "Did you mean your balance or your last payment?"
    assert attrs(asked)["agent_question"] == "Did you mean your balance or your last payment?"

    fake = models(("get_balance", {"reply": "Your balance is {balance}."}))
    event = fallback("the first one")
    event["sessionState"]["sessionAttributes"] = attrs(asked)
    answered = lex_handler.handle(event, tables)

    assert 'last question to the caller was: "Did you mean your balance' in fake.sent[0]["system"][1]["text"]
    assert answered["messages"][0]["content"].startswith("Your balance is $2,048.30.")
    assert "agent_question" not in attrs(answered)
    assert state(tables)["misunderstanding_count"] == 0


def test_agentic_question_with_numbers_is_not_remembered(tables, models, agentic):
    verify_alice(tables)
    models(("unclear", {"question": "Did you mean card 4821?"}))

    response = lex_handler.handle(fallback("hmm"), tables)

    assert response["messages"][0]["content"] == lex_handler.MSG_UNCLEAR
    assert "agent_question" not in attrs(response)


def test_classic_mode_does_not_remember_questions(tables, model):
    model("unclear", {"question": "Balance or payments?"})
    verify_alice(tables)

    response = lex_handler.handle(fallback("hmm"), tables)

    assert response["messages"][0]["content"] == "Balance or payments?"
    assert "agent_question" not in attrs(response)


def test_classic_mode_answers_only_the_first_tool(tables, models):
    add_alice_transactions(tables, [2])
    models(
        ("get_balance", {"reply": "Your balance is {balance}."}),
        ("get_recent_transactions", {"reply": "Here. {transactions}"}),
    )
    verify_alice(tables)

    response = lex_handler.handle(fallback("balance and transactions"), tables)

    assert action(response) == {"type": "Close"}
    assert response["messages"][0]["content"] == "Your balance is $2,048.30."


# Agentic mode: silence (blank transcript) is re-asked, not a misunderstanding


def blank(attrs=None):
    event = fallback("")
    event["sessionState"]["sessionAttributes"] = dict(attrs or {})
    return event


def test_agentic_silence_asks_again_without_counting_a_misunderstanding(tables, model, agentic):
    fake = model("get_balance", {"reply": "Your balance is {balance}."})
    verify_alice(tables)

    response = lex_handler.handle(blank({"verified": "true"}), tables)

    assert fake.calls == 0
    assert action(response) == {"type": "ElicitIntent"}
    assert response["messages"][0]["content"] == lex_handler.MSG_NO_INPUT
    assert attrs(response)["silence_count"] == "1"
    assert attrs(response)["verified"] == "true"
    assert state(tables)["misunderstanding_count"] == 0
    assert ("intent_detected", "no_input") in audit_events(tables)


def test_agentic_three_silences_in_a_row_transfer(tables, model, agentic):
    model("get_balance", {"reply": "Your balance is {balance}."})
    verify_alice(tables)

    first = lex_handler.handle(blank(), tables)
    second = lex_handler.handle(blank(attrs(first)), tables)
    third = lex_handler.handle(blank(attrs(second)), tables)

    assert attrs(second)["silence_count"] == "2"
    assert action(third) == {"type": "Close"}
    assert attrs(third)["escalate_reason"] == "no_input"
    assert third["messages"][0]["content"] == lex_handler.MSG_NO_INPUT_TRANSFER
    assert attrs(third)["esc_whisper"].startswith(
        "Escalation. Verified caller was silent 3 times in a row."
    )
    assert "silence_count" not in attrs(third)


def test_agentic_real_turn_resets_the_silence_count(tables, model, agentic):
    model("get_balance", {"reply": "Your balance is {balance}."})
    verify_alice(tables)

    silent = lex_handler.handle(blank(), tables)
    event = fallback("what's my balance")
    event["sessionState"]["sessionAttributes"] = attrs(silent)
    answered = lex_handler.handle(event, tables)
    again = lex_handler.handle(blank(attrs(answered)), tables)

    assert "silence_count" not in attrs(answered)
    assert attrs(again)["silence_count"] == "1"


def test_agentic_silence_keeps_the_last_question(tables, model, agentic):
    verify_alice(tables)

    response = lex_handler.handle(blank({"agent_question": "Balance or payments?"}), tables)

    assert attrs(response)["agent_question"] == "Balance or payments?"


def test_agentic_bad_silence_count_starts_over(tables, model, agentic):
    verify_alice(tables)

    response = lex_handler.handle(blank({"silence_count": "lots"}), tables)

    assert attrs(response)["silence_count"] == "1"


def test_agentic_silence_before_level_1_is_still_refused(tables, agentic):
    response = lex_handler.handle(blank(), tables)

    assert response["sessionState"]["intent"]["state"] == "Failed"


def test_classic_mode_answer_closes_for_connect(tables, model):
    model("get_balance", {"reply": "You owe {balance} right now."})
    verify_alice(tables)

    response = lex_handler.handle(fallback("how much do I owe"), tables)

    assert action(response) == {"type": "Close"}
    assert lex_handler.MSG_FOLLOW_UP not in response["messages"][0]["content"]


# Escalation summary


def test_escalation_passes_summary_fields_to_connect(tables, model):
    add_alice_transactions(tables, [3])
    verify_alice(tables)
    lex_handler.handle(lex_event(intent="CheckBalance"), tables)
    lex_handler.handle(lex_event(intent="RecentTransactions"), tables)
    model("transfer_to_human", {"reason": "caller_request"})

    response = lex_handler.handle(fallback("get me a person"), tables)

    a = attrs(response)
    assert a["escalate"] == "true"
    assert a["esc_verification"] == "Level 1 (verified)"
    assert a["esc_account"] == "ending 3141"
    assert a["esc_wanted"] == "recent transactions"
    assert a["esc_actions_done"] == "balance, recent transactions"
    assert a["esc_whisper"].startswith("Escalation. Verified caller asked for a person.")


def test_failed_verification_summary_says_not_verified(tables):
    lex_handler.handle(lex_event(card="3141"), tables)
    for _ in range(3):
        response = lex_handler.handle(lex_event(card="3141", ssn="9999", dob="2000-01-01"), tables)

    a = attrs(response)
    assert a["esc_verification"] == "not verified"
    assert a["esc_account"] == "not verified"


def test_summary_never_has_answers_or_values(tables, model):
    add_alice_payment(tables, "req-1", "2026-11-20")
    verify_alice(tables)
    lex_handler.handle(lex_event(intent="CheckBalance"), tables)
    lex_handler.handle(lex_event(intent="PaymentStatus"), tables)
    model("transfer_to_human", {"reason": "upset"})

    response = lex_handler.handle(fallback("this is ridiculous"), tables)

    summary = str({k: v for k, v in attrs(response).items() if k.startswith("esc_")})
    for secret in ("4701", "1991-03-08", "2048.30", "2,048.30", "41.00", "75.00", "P-7310", "7 3 1 0", "+1555"):
        assert secret not in summary


def test_failed_action_is_wanted_but_not_done(tables):
    verify_alice(tables)
    tables["accounts"].delete_item(Key={"customer_id": "cust-alice", "account_id": "acct-a1"})

    response = lex_handler.handle(lex_event(intent="CheckBalance"), tables)

    assert attrs(response)["esc_wanted"] == "balance"
    assert attrs(response)["esc_actions_done"] == "none"
