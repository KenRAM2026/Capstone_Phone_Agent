import pytest
from botocore.exceptions import ClientError

from common import call_state

NOW = 1_800_000_000


def test_new_call_starts_at_level_0_with_no_counts(call_state_table):
    state = call_state.create_call_state(call_state_table, "call-1", now=NOW)

    assert state["verification_level"] == 0
    assert state["verify_failures"] == 0
    assert state["payment_made"] is False
    assert state["expires_at"] == NOW + 2 * 60 * 60


def test_create_refuses_to_overwrite_existing_row(call_state_table):
    call_state.create_call_state(call_state_table, "call-1", now=NOW)
    call_state.update_call_state(call_state_table, "call-1", {"verification_level": 1})

    with pytest.raises(ClientError):
        call_state.create_call_state(call_state_table, "call-1", now=NOW)

    state = call_state.get_call_state(call_state_table, "call-1", now=NOW)
    assert state["verification_level"] == 1


def test_get_returns_saved_row_with_plain_ints(call_state_table):
    call_state.create_call_state(call_state_table, "call-1", now=NOW)

    state = call_state.get_call_state(call_state_table, "call-1", now=NOW)

    assert state["call_id"] == "call-1"
    assert type(state["verification_level"]) is int


def test_get_missing_row_returns_none(call_state_table):
    assert call_state.get_call_state(call_state_table, "nope", now=NOW) is None


def test_get_expired_row_returns_none(call_state_table):
    call_state.create_call_state(call_state_table, "call-1", now=NOW)

    later = NOW + call_state.TTL_SECONDS
    assert call_state.get_call_state(call_state_table, "call-1", now=later) is None


def test_update_changes_only_given_fields(call_state_table):
    call_state.create_call_state(call_state_table, "call-1", now=NOW)

    state = call_state.update_call_state(
        call_state_table, "call-1", {"verify_failures": 2, "account_id": "acct-9"}
    )

    assert state["verify_failures"] == 2
    assert state["account_id"] == "acct-9"
    assert state["verification_level"] == 0


def test_update_rejects_fixed_or_unknown_fields(call_state_table):
    call_state.create_call_state(call_state_table, "call-1", now=NOW)

    with pytest.raises(ValueError):
        call_state.update_call_state(call_state_table, "call-1", {"expires_at": 0})
    with pytest.raises(ValueError):
        call_state.update_call_state(call_state_table, "call-1", {"ssn": "1234"})


def test_update_fails_if_row_is_gone(call_state_table):
    with pytest.raises(ClientError):
        call_state.update_call_state(call_state_table, "gone", {"verify_failures": 1})


def test_clear_deletes_row_and_is_safe_to_repeat(call_state_table):
    call_state.create_call_state(call_state_table, "call-1", now=NOW)

    call_state.clear_call_state(call_state_table, "call-1")
    call_state.clear_call_state(call_state_table, "call-1")

    assert call_state.get_call_state(call_state_table, "call-1", now=NOW) is None


def test_new_call_has_no_actions_or_request_yet(call_state_table):
    state = call_state.create_call_state(call_state_table, "call-1", now=NOW)

    assert state["actions_done"] == []
    assert state["last_request"] is None


def test_actions_and_request_can_be_updated(call_state_table):
    call_state.create_call_state(call_state_table, "call-1", now=NOW)

    state = call_state.update_call_state(
        call_state_table, "call-1", {"actions_done": ["get_balance"], "last_request": "get_balance"}
    )

    assert state["actions_done"] == ["get_balance"]
    assert state["last_request"] == "get_balance"
