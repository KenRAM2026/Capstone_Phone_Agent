"""Mock bank API: the functions the agent's actions call.

Each action gets one function (spec, Data and mock API). They read or
change the DynamoDB tables and return plain data. They do not decide if
the caller is allowed; the Lex handler checks the verification level
before calling them.

`tables` is the same dict as in auth.py.
"""

from datetime import date
from decimal import Decimal, InvalidOperation


class BankApiError(Exception):
    """The data an action needs is missing or not usable."""


def get_balance(tables, customer_id, account_id):
    """Return the balance, minimum due, and due date for one account.

    Returns {"balance": Decimal, "minimum_due": Decimal, "due_date": date}.
    Raises BankApiError if the account or any of these fields is missing.
    """
    if not customer_id or not account_id:
        raise BankApiError("no account for this call")

    item = (
        tables["accounts"]
        .get_item(Key={"customer_id": customer_id, "account_id": account_id})
        .get("Item")
    )
    if item is None:
        raise BankApiError("account not found")

    try:
        return {
            "balance": Decimal(str(item["balance"])),
            "minimum_due": Decimal(str(item["minimum_due"])),
            "due_date": date.fromisoformat(str(item["due_date"])),
        }
    except (KeyError, InvalidOperation, ValueError) as err:
        raise BankApiError("account balance fields are missing or bad") from err
