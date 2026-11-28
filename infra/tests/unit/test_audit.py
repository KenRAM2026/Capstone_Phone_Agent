from datetime import datetime, timedelta, timezone

import pytest

from common import audit


def all_items(table):
    return table.scan()["Items"]


def test_verification_attempt_stores_pass_or_fail_only(audit_log_table):
    audit.log_event(audit_log_table, "call-1", "verification_attempt", "fail")

    [item] = all_items(audit_log_table)
    assert item["event"] == "verification_attempt"
    assert item["result"] == "fail"
    assert "details" not in item


def test_verification_attempt_rejects_details(audit_log_table):
    with pytest.raises(ValueError):
        audit.log_event(
            audit_log_table, "call-1", "verification_attempt", "pass",
            details={"note": "dob 1990-01-01"},
        )
    assert all_items(audit_log_table) == []


def test_result_must_be_from_allowed_list(audit_log_table):
    with pytest.raises(ValueError):
        audit.log_event(audit_log_table, "call-1", "verification_attempt", "1990-01-01")
    with pytest.raises(ValueError):
        audit.log_event(audit_log_table, "call-1", "confirmation", "maybe")


def test_unknown_event_is_rejected(audit_log_table):
    with pytest.raises(ValueError):
        audit.log_event(audit_log_table, "call-1", "made_up_event", "ok")


def test_account_must_be_last4_only(audit_log_table):
    with pytest.raises(ValueError):
        audit.log_event(
            audit_log_table, "call-1", "call_start", "ok",
            account_last4="4111111111111111",
        )

    audit.log_event(audit_log_table, "call-1", "call_start", "ok", account_last4="3141")
    [item] = all_items(audit_log_table)
    assert item["account_last4"] == "3141"


def test_sensitive_detail_keys_are_redacted(audit_log_table):
    audit.log_event(
        audit_log_table, "call-1", "action_requested", "requested",
        details={"action": "make_payment", "ssn_last4": "1234", "otp_code": "555123"},
    )

    [item] = all_items(audit_log_table)
    assert item["details"]["action"] == "make_payment"
    assert item["details"]["ssn_last4"] == "[redacted]"
    assert item["details"]["otp_code"] == "[redacted]"


def test_card_numbers_in_text_are_cut_to_last4(audit_log_table):
    audit.log_event(
        audit_log_table, "call-1", "escalation", "transferred",
        details={"note": "caller read 4111 1111 1111 3141 aloud"},
    )

    [item] = all_items(audit_log_table)
    assert item["details"]["note"] == "caller read ending 3141 aloud"


def test_events_come_back_in_order(audit_log_table):
    start = datetime(2026, 11, 11, 10, 42, 5, tzinfo=timezone.utc)
    for i, event in enumerate(["call_start", "intent_detected", "call_end"]):
        audit.log_event(
            audit_log_table, "call-1", event, "ok", now=start + timedelta(seconds=i)
        )

    items = audit_log_table.query(
        KeyConditionExpression="call_id = :c",
        ExpressionAttributeValues={":c": "call-1"},
    )["Items"]
    assert [i["event"] for i in items] == ["call_start", "intent_detected", "call_end"]
