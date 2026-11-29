from decimal import Decimal

import pytest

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


def lex_event(intent="Authentication", card=None, ssn=None, dob=None, attrs=None, count=None):
    """A trimmed Lex V2 code hook event."""
    event = {
        "sessionId": CALL,
        "invocationSource": "DialogCodeHook",
        "inputTranscript": "",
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

    assert response["sessionState"]["intent"]["state"] == "Failed"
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
    response = lex_handler.handle(lex_event(intent="FallbackIntent"), tables)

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
