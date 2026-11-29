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
def tables(accounts_table):
    accounts_table.put_item(Item=ACCOUNT)
    return {"accounts": accounts_table}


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
