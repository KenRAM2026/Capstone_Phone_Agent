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
