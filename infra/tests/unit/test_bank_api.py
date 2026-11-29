from datetime import date
from decimal import Decimal

import pytest

from common import bank_api

# Fake test account. Not a real person.
ACCOUNT = {
    "customer_id": "cust-erin",
    "account_id": "acct-e1",
    "balance": Decimal("613.47"),
    "minimum_due": Decimal("27.00"),
    "due_date": "2026-12-22",
    "credit_limit": Decimal("3000.00"),
}


@pytest.fixture
def tables(accounts_table, transactions_table, payments_table):
    accounts_table.put_item(Item=ACCOUNT)
    return {
        "accounts": accounts_table,
        "transactions": transactions_table,
        "payments": payments_table,
    }


def add_transactions(tables, days, account_id="acct-e1"):
    """One fake purchase per day of November 2026, $10 times the day."""
    for day in days:
        tables["transactions"].put_item(
            Item={
                "account_id": account_id,
                "date_txn_id": f"2026-11-{day:02d}#txn-{day}",
                "transaction_id": f"txn-{day}",
                "merchant": f"Store {day}",
                "amount": Decimal(day * 10),
                "status": "posted",
            }
        )


# get_balance


def test_get_balance_returns_the_three_fields(tables):
    result = bank_api.get_balance(tables, "cust-erin", "acct-e1")

    assert result == {
        "balance": Decimal("613.47"),
        "minimum_due": Decimal("27.00"),
        "due_date": date(2026, 12, 22),
    }


def test_get_balance_does_not_return_other_fields(tables):
    result = bank_api.get_balance(tables, "cust-erin", "acct-e1")

    assert "credit_limit" not in result
    assert "customer_id" not in result


def test_get_balance_unknown_account_raises(tables):
    with pytest.raises(bank_api.BankApiError):
        bank_api.get_balance(tables, "cust-erin", "acct-missing")


def test_get_balance_other_customers_account_raises(tables):
    with pytest.raises(bank_api.BankApiError):
        bank_api.get_balance(tables, "cust-someone-else", "acct-e1")


@pytest.mark.parametrize("customer_id, account_id", [(None, "acct-e1"), ("cust-erin", None)])
def test_get_balance_without_ids_raises(tables, customer_id, account_id):
    with pytest.raises(bank_api.BankApiError):
        bank_api.get_balance(tables, customer_id, account_id)


@pytest.mark.parametrize("field", ["balance", "minimum_due", "due_date"])
def test_get_balance_missing_field_raises(tables, field):
    item = dict(ACCOUNT)
    del item[field]
    tables["accounts"].put_item(Item=item)

    with pytest.raises(bank_api.BankApiError):
        bank_api.get_balance(tables, "cust-erin", "acct-e1")


def test_get_balance_bad_due_date_raises(tables):
    tables["accounts"].put_item(Item={**ACCOUNT, "due_date": "soon"})

    with pytest.raises(bank_api.BankApiError):
        bank_api.get_balance(tables, "cust-erin", "acct-e1")


# get_recent_transactions


def test_recent_transactions_newest_first(tables):
    add_transactions(tables, [3, 9, 6])

    result = bank_api.get_recent_transactions(tables, "acct-e1", 3)

    assert [t["date"] for t in result] == [date(2026, 11, 9), date(2026, 11, 6), date(2026, 11, 3)]
    assert result[0] == {
        "date": date(2026, 11, 9),
        "merchant": "Store 9",
        "amount": Decimal("90"),
        "status": "posted",
    }


def test_recent_transactions_returns_only_the_count_asked(tables):
    add_transactions(tables, range(1, 8))

    assert len(bank_api.get_recent_transactions(tables, "acct-e1", 2)) == 2


@pytest.mark.parametrize("asked", [5, 6, 50])
def test_recent_transactions_never_more_than_5(tables, asked):
    add_transactions(tables, range(1, 11))

    assert len(bank_api.get_recent_transactions(tables, "acct-e1", asked)) == 5


def test_recent_transactions_none_on_file_is_empty(tables):
    assert bank_api.get_recent_transactions(tables, "acct-e1", 3) == []


def test_recent_transactions_only_this_account(tables):
    add_transactions(tables, [4], account_id="acct-other")

    assert bank_api.get_recent_transactions(tables, "acct-e1", 3) == []


def test_recent_transactions_without_account_raises(tables):
    with pytest.raises(bank_api.BankApiError):
        bank_api.get_recent_transactions(tables, None, 3)


def test_recent_transactions_missing_field_raises(tables):
    tables["transactions"].put_item(
        Item={"account_id": "acct-e1", "date_txn_id": "2026-11-05#txn-x", "merchant": "Store"}
    )

    with pytest.raises(bank_api.BankApiError):
        bank_api.get_recent_transactions(tables, "acct-e1", 3)


# get_latest_payment


def add_payment(tables, payment_id, day, status="posted", account_id="acct-e1"):
    tables["payments"].put_item(
        Item={
            "account_id": account_id,
            "payment_id": payment_id,
            "date": f"2026-11-{day:02d}",
            "amount": Decimal(f"{day}.50"),
            "status": status,
            "confirmation_number": f"P{day:04d}",
            "request_id": payment_id,
        }
    )


def test_latest_payment_picks_newest_date_not_key_order(tables):
    add_payment(tables, "req-zzz", 3)
    add_payment(tables, "req-aaa", 20, status="scheduled")
    add_payment(tables, "req-mmm", 11)

    assert bank_api.get_latest_payment(tables, "acct-e1") == {
        "date": date(2026, 11, 20),
        "amount": Decimal("20.50"),
        "status": "scheduled",
        "confirmation_number": "P0020",
    }


def test_latest_payment_none_on_file(tables):
    assert bank_api.get_latest_payment(tables, "acct-e1") is None


def test_latest_payment_only_this_account(tables):
    add_payment(tables, "req-1", 5, account_id="acct-other")

    assert bank_api.get_latest_payment(tables, "acct-e1") is None


def test_latest_payment_without_account_raises(tables):
    with pytest.raises(bank_api.BankApiError):
        bank_api.get_latest_payment(tables, None)


def test_latest_payment_missing_field_raises(tables):
    tables["payments"].put_item(
        Item={"account_id": "acct-e1", "payment_id": "req-x", "date": "2026-11-05"}
    )

    with pytest.raises(bank_api.BankApiError):
        bank_api.get_latest_payment(tables, "acct-e1")
