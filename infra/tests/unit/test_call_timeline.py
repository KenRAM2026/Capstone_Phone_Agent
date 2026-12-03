"""Tests for scripts/call_timeline.py with fake log data. Never reaches AWS."""

import json
import os
import sys

import pytest

SCRIPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "scripts")
sys.path.insert(0, os.path.abspath(SCRIPTS_DIR))

import call_timeline as ct  # noqa: E402

CALL = "call-abc"
OTHER = "call-other"


def ms(clock_time):
    return ct.to_ms(f"2026-12-01T{clock_time}Z")


def connect_raw(clock_time, kind, block, params=None, results=None, call=CALL):
    data = {
        "ContactId": call,
        "ContactFlowModuleType": kind,
        "Identifier": block,
        "Timestamp": f"2026-12-01T{clock_time}Z",
    }
    if params is not None:
        data["Parameters"] = params
    if results is not None:
        data["Results"] = results
    return {"timestamp": ms(clock_time), "message": json.dumps(data)}


def lex_raw(clock_time, heard, said, intent=None, attrs=None, call=CALL):
    data = {
        "sessionId": call,
        "inputTranscript": heard,
        "messages": [{"content": said}],
        "sessionState": {"sessionAttributes": attrs or {}},
    }
    if intent:
        data["sessionState"]["intent"] = {"name": intent}
    return {"timestamp": ms(clock_time), "message": json.dumps(data)}


def audit(clock_time, event, result, details=None):
    item = {"call_id": CALL, "timestamp": f"2026-12-01T{clock_time}Z", "event": event, "result": result}
    if details:
        item["details"] = details
    return item


@pytest.fixture
def call():
    """A short verified call: balance, then a transfer with no agent available."""
    connect = ct.connect_events([
        connect_raw("14:10:50.800", "PlayPrompt", "Greeting", {"Text": "You are speaking with an automated agent."}),
        connect_raw("14:10:58.700", "GetUserInput", "Authenticate", {"Text": "What are the last 4 digits of your card?"}),
        connect_raw("14:11:39.300", "GetUserInput", "Authenticate", results="Authentication"),
        connect_raw("14:11:39.320", "CheckAttribute", "Check verified", {"Value": "true"}, results="true"),
        connect_raw("14:13:11.120", "SetAttributes", "Save summary", {"Key": "esc_summary", "Value": "x"}),
        connect_raw("14:13:11.130", "SetAttributes", "Save summary", {"Key": "esc_wanted", "Value": "x"}),
        connect_raw("14:13:11.140", "SetQueue", "Set queue", {"Queue": "arn:aws:connect:us-west-2:123456789012:instance/x"}),
        connect_raw("14:13:11.230", "CheckStaffing", "Check agents", {}, results="false"),
        connect_raw("14:13:11.290", "PlayPrompt", "Not verified", {"Text": "Please call back. Goodbye."}),
        connect_raw("14:13:15.100", "Disconnect", "end", {}),
        connect_raw("14:20:00.000", "PlayPrompt", "Greeting", {"Text": "other call"}, call=OTHER),
    ], CALL)
    turns = ct.lex_turns([
        lex_raw("14:11:15", "{CardLastFour}", "And what are the last 4 of your SSN?", "Authentication"),
        # Lex logged this turn 8 s before the audit event (seen on a real call).
        lex_raw("14:11:29", "{DateOfBirth}", "Thank you, you're verified.", "Authentication", {"verified": "true"}),
        lex_raw("14:11:49", "", "Sorry, I didn't hear anything.", None, {"verified": "true", "silence_count": "1"}),
        lex_raw("14:11:59", "check my balance", "Your balance is $200.00.", None, {"verified": "true"}),
        lex_raw("14:13:10", "can i speak to a human", "Sure.", "FallbackIntent",
                {"verified": "true", "escalate": "true"}),
        lex_raw("14:11:59", "not this call", "nope", call=OTHER),
    ], CALL)
    audits = ct.audit_rows([
        audit("14:11:14.800", "call_start", "started"),
        audit("14:11:37.800", "verification_attempt", "pass"),
        audit("14:11:49.100", "intent_detected", "no_input"),
        audit("14:11:59.100", "intent_detected", "get_balance"),
        audit("14:11:59.200", "action_requested", "requested", {"action": "get_balance"}),
        audit("14:11:59.300", "action_result", "success", {"action": "get_balance"}),
        audit("14:13:09.900", "intent_detected", "transfer_to_human"),
        audit("14:13:09.950", "escalation", "escalated", {"reason": "caller_request"}),
    ])
    return connect, turns, audits


def texts(rows):
    return [(service, text) for _, _, service, text in rows]


def position(rows, needle):
    for i, (_, _, _, text) in enumerate(rows):
        if needle in text:
            return i
    raise AssertionError(f"{needle!r} not in timeline")


def test_only_this_calls_records_are_used(call):
    connect, turns, _ = call

    assert all(d["ContactId"] == CALL for _, d in connect)
    assert len(turns) == 5
    assert "not this call" not in str(turns)


def test_latest_call_is_the_newest_connect_event():
    parsed = ct.connect_events([
        connect_raw("14:10:00", "PlayPrompt", "Greeting", {"Text": "a"}, call="old"),
        connect_raw("14:20:00", "PlayPrompt", "Greeting", {"Text": "b"}, call="new"),
    ])

    assert ct.latest_call_id(parsed) == "new"
    assert ct.latest_call_id([]) is None


def test_each_turn_reads_caller_then_ai_then_code_then_agent(call):
    rows = ct.build_rows(*call)

    caller = position(rows, '"check my balance"')
    picked = position(rows, "AI picked: get_balance")
    action = position(rows, "get_balance: success")
    agent = position(rows, "Your balance is $200.00.")
    assert caller < picked < action < agent


def test_audit_event_logged_after_lex_still_joins_its_own_turn(call):
    rows = ct.build_rows(*call)

    verified_caller = position(rows, "(date of birth, hidden)")
    verified = position(rows, "verification PASS")
    verified_agent = position(rows, "Thank you, you're verified.")
    silence_caller = position(rows, "(nothing heard)")
    assert verified_caller < verified < verified_agent < silence_caller


def test_verification_values_stay_hidden(call):
    rows = ct.build_rows(*call)

    assert ("Caller", "(card last 4, hidden)   [Lex intent: Authentication]") in texts(rows)
    assert ("Caller", "(date of birth, hidden)   [Lex intent: Authentication]") in texts(rows)


def test_call_state_changes_are_shown(call):
    joined = str(texts(ct.build_rows(*call)))

    assert "Level 0 > 1 (verified)" in joined
    assert "silence count 1" in joined
    assert "escalate = true" in joined


def test_services_are_named(call):
    services = {service for _, _, service, _ in ct.build_rows(*call)}

    assert {"Connect", "Connect > Lex", "Caller", "Bedrock", "Lambda", "Lambda > DynamoDB",
            "Agent (Lex voice)", "Call state"} <= services


def test_connect_steps_are_described(call):
    joined = str(texts(ct.build_rows(*call)))

    assert 'played: "You are speaking with an automated agent."' in joined
    assert "Check verified: true" in joined
    assert "summary saved on the contact" in joined
    assert "agents available: no" in joined
    assert "call ended" in joined
    assert joined.count("summary saved") == 1  # other SetAttributes rows are skipped


def test_result_when_no_agent_is_available(call):
    connect, _, audits = call

    assert ct.call_result(connect, audits) == (
        "escalated (caller_request), no agent available: call-back message played"
    )


@pytest.mark.parametrize("connect, audits, expected", [
    ([(1, {"ContactFlowModuleType": "TransferContactToQueue"})],
     [(1, "escalation", "escalated", {"reason": "upset"})], "transferred to a human (upset)"),
    ([], [(1, "call_end", "ended", {})], "caller finished, goodbye"),
    ([], [(1, "call_start", "started", {})], "caller hung up or call still in progress"),
])
def test_other_results(connect, audits, expected):
    assert ct.call_result(connect, audits) == expected


def test_render_has_header_and_redacts_account_ids(call):
    connect, turns, audits = call
    rows = ct.build_rows(connect, turns, audits)
    rows.append((rows[-1][0], 999, "Connect", "arn:aws:connect:us-west-2:123456789012:x"))

    text = ct.render(CALL, rows, "done")

    assert text.startswith(f"CALL {CALL}\n2026-12-01 14:10 UTC")
    assert "result: done" in text
    assert "123456789012" not in text
    assert "<ACCOUNT_ID>" in text
    assert "\033[" not in text  # no color unless asked


def test_render_warns_when_words_are_missing(call):
    connect, _, audits = call

    text = ct.render(CALL, ct.build_rows(connect, [], audits), "x", has_words=False)

    assert "no Lex conversation log" in text
    assert "verification PASS" in text


def test_render_with_no_records():
    assert "No records found" in ct.render(CALL, [], "x")


def test_bad_log_lines_are_skipped():
    assert ct.connect_events([{"message": "not json"}, {"timestamp": 1}]) == []
    assert ct.lex_turns([{"message": "START RequestId"}], CALL) == []
