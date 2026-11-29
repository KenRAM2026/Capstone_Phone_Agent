import os
import sys

import boto3
import pytest
from moto import mock_aws

# Lambda code lives in infra/lambda, which is not a package name Python can
# import ("lambda" is a keyword), so put that folder on the import path.
LAMBDA_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "lambda")
sys.path.insert(0, os.path.abspath(LAMBDA_DIR))


@pytest.fixture
def dynamodb():
    """A fake in-memory DynamoDB. Nothing here reaches real AWS."""
    os.environ["AWS_ACCESS_KEY_ID"] = "testing"
    os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
    os.environ["AWS_SESSION_TOKEN"] = "testing"
    os.environ["AWS_DEFAULT_REGION"] = "us-west-2"
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="us-west-2")


@pytest.fixture
def call_state_table(dynamodb):
    """Same keys as CallStateTable in data_tables.py."""
    return dynamodb.create_table(
        TableName="CallState",
        KeySchema=[{"AttributeName": "call_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "call_id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def customer_table(dynamodb):
    """Same keys and phone index as CustomerTable in data_tables.py."""
    return dynamodb.create_table(
        TableName="Customer",
        KeySchema=[{"AttributeName": "customer_id", "KeyType": "HASH"}],
        AttributeDefinitions=[
            {"AttributeName": "customer_id", "AttributeType": "S"},
            {"AttributeName": "phone_number", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "phone_number-index",
                "KeySchema": [{"AttributeName": "phone_number", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def accounts_table(dynamodb):
    """Same keys as AccountsTable in data_tables.py."""
    return dynamodb.create_table(
        TableName="Accounts",
        KeySchema=[
            {"AttributeName": "customer_id", "KeyType": "HASH"},
            {"AttributeName": "account_id", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "customer_id", "AttributeType": "S"},
            {"AttributeName": "account_id", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def cards_table(dynamodb):
    """Same keys and last4 index as CardsTable in data_tables.py."""
    return dynamodb.create_table(
        TableName="Cards",
        KeySchema=[
            {"AttributeName": "account_id", "KeyType": "HASH"},
            {"AttributeName": "card_id", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "account_id", "AttributeType": "S"},
            {"AttributeName": "card_id", "AttributeType": "S"},
            {"AttributeName": "last4", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "last4-index",
                "KeySchema": [{"AttributeName": "last4", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def audit_log_table(dynamodb):
    """Same keys as AuditLogTable in data_tables.py."""
    return dynamodb.create_table(
        TableName="AuditLog",
        KeySchema=[
            {"AttributeName": "call_id", "KeyType": "HASH"},
            {"AttributeName": "timestamp_seq", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "call_id", "AttributeType": "S"},
            {"AttributeName": "timestamp_seq", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def transactions_table(dynamodb):
    """Same keys as TransactionsTable in data_tables.py."""
    return dynamodb.create_table(
        TableName="Transactions",
        KeySchema=[
            {"AttributeName": "account_id", "KeyType": "HASH"},
            {"AttributeName": "date_txn_id", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "account_id", "AttributeType": "S"},
            {"AttributeName": "date_txn_id", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def payments_table(dynamodb):
    """Same keys as PaymentsTable in data_tables.py."""
    return dynamodb.create_table(
        TableName="Payments",
        KeySchema=[
            {"AttributeName": "account_id", "KeyType": "HASH"},
            {"AttributeName": "payment_id", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "account_id", "AttributeType": "S"},
            {"AttributeName": "payment_id", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
