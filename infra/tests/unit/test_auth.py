import pytest

from common import auth, call_state

# Fake test customers. Not real people.
ALICE = {
    "customer_id": "cust-alice",
    "name": "Alice Test",
    "date_of_birth": "1990-04-12",
    "ssn_last4": "1111",
    "phone_number": "+15550000001",
}
BOB = {
    "customer_id": "cust-bob",
    "name": "Bob Test",
    "date_of_birth": "1985-09-30",
    "ssn_last4": "2222",
    "phone_number": "+15550000002",
}
CAROL = {
    "customer_id": "cust-carol",
    "name": "Carol Test",
    "date_of_birth": "1987-01-05",
    "ssn_last4": "3333",
    "phone_number": "+15550000003",
}
# Shares Carol's phone (same household), different answers.
DAN = {
    "customer_id": "cust-dan",
    "name": "Dan Test",
    "date_of_birth": "1960-07-21",
    "ssn_last4": "4444",
    "phone_number": "+15550000003",
}


@pytest.fixture
def tables(call_state_table, customer_table, accounts_table, cards_table, audit_log_table):
    for customer in (ALICE, BOB, CAROL, DAN):
        customer_table.put_item(Item=customer)

    # Bob has two accounts; everyone else has one.
    for customer_id, account_id in [
        ("cust-alice", "acct-a1"),
        ("cust-bob", "acct-b1"),
        ("cust-bob", "acct-b2"),
        ("cust-carol", "acct-c1"),
        ("cust-dan", "acct-d1"),
    ]:
        accounts_table.put_item(Item={"customer_id": customer_id, "account_id": account_id})

    for account_id, card_id, customer_id, last4, status in [
        ("acct-a1", "card-a1", "cust-alice", "4821", "active"),
        ("acct-b1", "card-b1", "cust-bob", "5000", "active"),
        ("acct-b2", "card-b2", "cust-bob", "6000", "active"),
        ("acct-c1", "card-c1", "cust-carol", "7000", "locked"),
        ("acct-c1", "card-c0", "cust-carol", "9999", "replaced"),
    ]:
        cards_table.put_item(
            Item={
                "account_id": account_id,
                "card_id": card_id,
                "customer_id": customer_id,
                "last4": last4,
                "status": status,
            }
        )

    call_state.create_call_state(call_state_table, "call-1")
    return {
        "call_state": call_state_table,
        "customer": customer_table,
        "accounts": accounts_table,
        "cards": cards_table,
        "audit": audit_log_table,
    }


def state(tables):
    return call_state.get_call_state(tables["call_state"], "call-1")


def audit_items(tables):
    return tables["audit"].scan()["Items"]


# Identify


def test_phone_match_with_one_account_is_identified(tables):
    result = auth.identify_by_phone(tables, "call-1", ALICE["phone_number"])

    assert result == {"status": "identified"}
    assert state(tables)["candidates"] == [
        {"customer_id": "cust-alice", "account_id": "acct-a1"}
    ]


def test_unknown_phone_asks_for_last4_without_counting_a_failure(tables):
    result = auth.identify_by_phone(tables, "call-1", "+15559999999")

    assert result == {"status": "need_last4"}
    assert state(tables)["identify_failures"] == 0


def test_phone_customer_with_several_accounts_asks_for_last4(tables):
    result = auth.identify_by_phone(tables, "call-1", BOB["phone_number"])

    assert result == {"status": "need_last4"}
    assert state(tables)["candidates"] == []


def test_last4_match_is_identified(tables):
    result = auth.identify_by_last4(tables, "call-1", "6000")

    assert result == {"status": "identified"}
    assert state(tables)["candidates"] == [
        {"customer_id": "cust-bob", "account_id": "acct-b2"}
    ]


def test_locked_card_can_identify(tables):
    assert auth.identify_by_last4(tables, "call-1", "7000") == {"status": "identified"}


def test_replaced_card_cannot_identify(tables):
    assert auth.identify_by_last4(tables, "call-1", "9999") == {"status": "retry"}


def test_three_failed_last4_attempts_escalate(tables):
    assert auth.identify_by_last4(tables, "call-1", "0000") == {"status": "retry"}
    assert auth.identify_by_last4(tables, "call-1", "abcd") == {"status": "retry"}
    assert auth.identify_by_last4(tables, "call-1", "1234") == {"status": "escalate"}
    assert state(tables)["identify_failures"] == 3


# Verify


def test_correct_answers_reach_level_1(tables):
    auth.identify_by_phone(tables, "call-1", ALICE["phone_number"])

    result = auth.verify_caller(tables, "call-1", "1990-04-12", "1111")

    assert result == {"status": "verified"}
    s = state(tables)
    assert s["verification_level"] == 1
    assert s["customer_id"] == "cust-alice"
    assert s["account_id"] == "acct-a1"
    assert s["candidates"] == []


def test_wrong_answer_gives_same_result_whichever_is_wrong(tables):
    auth.identify_by_phone(tables, "call-1", ALICE["phone_number"])

    wrong_dob = auth.verify_caller(tables, "call-1", "1990-04-13", "1111")
    wrong_ssn = auth.verify_caller(tables, "call-1", "1990-04-12", "1112")

    assert wrong_dob == wrong_ssn == {"status": "retry"}
    assert state(tables)["verification_level"] == 0
    assert state(tables)["verify_failures"] == 2


def test_three_failed_verify_attempts_escalate(tables):
    auth.identify_by_phone(tables, "call-1", ALICE["phone_number"])

    for _ in range(2):
        assert auth.verify_caller(tables, "call-1", "2000-01-01", "0000") == {"status": "retry"}
    assert auth.verify_caller(tables, "call-1", "2000-01-01", "0000") == {"status": "escalate"}
    assert state(tables)["verification_level"] == 0


def test_shared_phone_is_narrowed_by_the_answers(tables):
    # Carol and Dan share a phone, so identify finds both.
    assert auth.identify_by_phone(tables, "call-1", DAN["phone_number"]) == {
        "status": "identified"
    }
    assert len(state(tables)["candidates"]) == 2

    result = auth.verify_caller(tables, "call-1", "1960-07-21", "4444")

    assert result == {"status": "verified"}
    assert state(tables)["customer_id"] == "cust-dan"
    assert state(tables)["account_id"] == "acct-d1"


def test_another_customers_answers_do_not_verify(tables):
    # Card belongs to Alice, answers belong to Bob.
    auth.identify_by_last4(tables, "call-1", "4821")

    result = auth.verify_caller(tables, "call-1", "1985-09-30", "2222")

    assert result == {"status": "retry"}
    assert state(tables)["verification_level"] == 0


def test_verify_before_identify_is_refused(tables):
    result = auth.verify_caller(tables, "call-1", "1990-04-12", "1111")

    assert result == {"status": "not_identified"}
    assert state(tables)["verify_failures"] == 0


def test_verify_with_no_call_state_raises(tables):
    with pytest.raises(ValueError):
        auth.verify_caller(tables, "no-such-call", "1990-04-12", "1111")


# Privacy


def test_audit_records_pass_or_fail_only(tables):
    auth.identify_by_phone(tables, "call-1", ALICE["phone_number"])
    auth.verify_caller(tables, "call-1", "1999-12-31", "9876")
    auth.verify_caller(tables, "call-1", "1990-04-12", "1111")

    items = audit_items(tables)
    assert sorted(i["result"] for i in items) == ["fail", "pass"]
    # Only the fixed fields: no details, so no answers can be in there.
    for item in items:
        assert set(item) == {"call_id", "timestamp_seq", "timestamp", "event", "result"}


def test_answers_are_never_saved_in_call_state(tables):
    auth.identify_by_phone(tables, "call-1", ALICE["phone_number"])
    auth.verify_caller(tables, "call-1", "1999-12-31", "9876")

    stored = str(state(tables))
    assert "1999-12-31" not in stored
    assert "9876" not in stored
    assert "date_of_birth" not in stored
    assert "ssn" not in stored
