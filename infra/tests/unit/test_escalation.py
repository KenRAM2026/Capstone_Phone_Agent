import json
import logging

import pytest

from common import escalation


@pytest.fixture
def tables(cards_table):
    # Fake cards. Not real people.
    cards_table.put_item(
        Item={"account_id": "acct-z1", "card_id": "c-old", "customer_id": "cust-z", "last4": "6060", "status": "replaced"}
    )
    cards_table.put_item(
        Item={"account_id": "acct-z1", "card_id": "c-new", "customer_id": "cust-z", "last4": "7171", "status": "active"}
    )
    return {"cards": cards_table}


def verified_state(**changes):
    state = {
        "verification_level": 1,
        "account_id": "acct-z1",
        "actions_done": ["get_balance", "get_recent_transactions"],
        "last_request": "get_latest_payment",
    }
    state.update(changes)
    return state


def test_summary_for_a_verified_caller(tables):
    fields = escalation.build_summary(tables, verified_state(), "caller_request")

    assert fields == {
        "reason": "caller_request",
        "verification": "Level 1 (verified)",
        "account": "ending 7171",
        "wanted": "payment status",
        "actions_done": "balance, recent transactions",
        "summary": "Verified caller asked for a person. "
        "Wanted: payment status. Done: balance, recent transactions.",
    }


def test_not_verified_caller_gets_no_account(tables):
    state = {"verification_level": 0, "account_id": None, "actions_done": [], "last_request": None}

    fields = escalation.build_summary(tables, state, "verify_failed")

    assert fields["verification"] == "not verified"
    assert fields["account"] == "not verified"
    assert fields["wanted"] == "nothing yet"
    assert fields["actions_done"] == "none"
    assert fields["summary"].startswith("Caller failed verification 3 times.")


def test_missing_call_state_still_builds_a_summary(tables):
    fields = escalation.build_summary(tables, None, "agent_error")

    assert fields["verification"] == "not verified"
    assert fields["summary"].startswith("Caller hit a system error.")


def test_replaced_card_is_never_named(tables):
    tables["cards"].delete_item(Key={"account_id": "acct-z1", "card_id": "c-new"})

    assert escalation.build_summary(tables, verified_state(), "upset")["account"] == "unknown"


def test_whisper_reads_card_digits_one_at_a_time(tables):
    fields = escalation.build_summary(tables, verified_state(), "caller_request")

    assert escalation.whisper(fields) == (
        "Escalation. Verified caller asked for a person. "
        "Wanted: payment status. Done: balance, recent transactions. Account ending 7 1 7 1."
    )


def test_log_summary_is_one_json_line(tables, caplog):
    caplog.set_level(logging.INFO)
    fields = escalation.build_summary(tables, verified_state(), "caller_request")

    escalation.log_summary("call-9", fields)

    logged = json.loads(caplog.records[-1].getMessage())
    assert logged["event"] == "escalation_summary"
    assert logged["call_id"] == "call-9"
    assert logged["account"] == "ending 7171"
