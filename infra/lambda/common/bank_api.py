"""Mock bank API: the functions the agent's actions call.

Each action gets one function (spec, Data and mock API). They read or
change the DynamoDB tables and return plain data. They do not decide if
the caller is allowed; the Lex handler checks the verification level
before calling them.

`tables` is the same dict as in auth.py.
"""

from datetime import date
from decimal import Decimal, InvalidOperation

from boto3.dynamodb.conditions import Key

# Spec limit 8: recent transactions read at most 5 items.
MAX_TRANSACTIONS = 5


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


def get_recent_transactions(tables, account_id, count):
    """Return up to `count` transactions, newest first, never more than 5.

    Each is {"date": date, "merchant": str, "amount": Decimal, "status": str}.
    An account with no transactions returns []. Raises BankApiError if
    there is no account or a transaction is missing a field.
    """
    if not account_id:
        raise BankApiError("no account for this call")
    count = max(1, min(int(count), MAX_TRANSACTIONS))

    items = tables["transactions"].query(
        KeyConditionExpression=Key("account_id").eq(account_id),
        ScanIndexForward=False,
        Limit=count,
    )["Items"]

    try:
        return [
            {
                # The sort key starts with the date (YYYY-MM-DD#txn id).
                "date": date.fromisoformat(str(item["date_txn_id"])[:10]),
                "merchant": str(item["merchant"]),
                "amount": Decimal(str(item["amount"])),
                "status": str(item["status"]),
            }
            for item in items[:MAX_TRANSACTIONS]
        ]
    except (KeyError, InvalidOperation, ValueError) as err:
        raise BankApiError("transaction fields are missing or bad") from err


def get_latest_payment(tables, account_id):
    """Return the account's most recent payment by date, or None if none.

    Returns {"date": date, "amount": Decimal, "status": str,
    "confirmation_number": str}. Payments are keyed by request ID, not
    date, so every payment on the account is read and the newest picked.
    Raises BankApiError if there is no account or the newest payment is
    missing a field.
    """
    if not account_id:
        raise BankApiError("no account for this call")

    items = []
    query = {"KeyConditionExpression": Key("account_id").eq(account_id)}
    while True:
        page = tables["payments"].query(**query)
        items.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            break
        query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    if not items:
        return None

    try:
        latest = max(items, key=lambda item: str(item["date"]))
        return {
            "date": date.fromisoformat(str(latest["date"])),
            "amount": Decimal(str(latest["amount"])),
            "status": str(latest["status"]),
            "confirmation_number": str(latest["confirmation_number"]),
        }
    except (KeyError, InvalidOperation, ValueError) as err:
        raise BankApiError("payment fields are missing or bad") from err
