import aws_cdk as core
import aws_cdk.assertions as assertions

from infra.infra_stack import InfraStack


def test_customer_table_keys_and_phone_index():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [{"AttributeName": "customer_id", "KeyType": "HASH"}],
            "BillingMode": "PAY_PER_REQUEST",
            "GlobalSecondaryIndexes": [
                {
                    "IndexName": "phone_number-index",
                    "KeySchema": [
                        {"AttributeName": "phone_number", "KeyType": "HASH"}
                    ],
                    "Projection": {"ProjectionType": "KEYS_ONLY"},
                }
            ],
        },
    )


def test_accounts_table_keys():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [
                {"AttributeName": "customer_id", "KeyType": "HASH"},
                {"AttributeName": "account_id", "KeyType": "RANGE"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
    )


def test_cards_table_keys_and_last4_index():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [
                {"AttributeName": "account_id", "KeyType": "HASH"},
                {"AttributeName": "card_id", "KeyType": "RANGE"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
            "GlobalSecondaryIndexes": [
                {
                    "IndexName": "last4-index",
                    "KeySchema": [{"AttributeName": "last4", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "KEYS_ONLY"},
                }
            ],
        },
    )


def test_transactions_table_keys():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [
                {"AttributeName": "account_id", "KeyType": "HASH"},
                {"AttributeName": "date_txn_id", "KeyType": "RANGE"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
    )


def test_bank_accounts_table_keys():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [
                {"AttributeName": "customer_id", "KeyType": "HASH"},
                {"AttributeName": "bank_account_id", "KeyType": "RANGE"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
    )


def test_payments_table_keys():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [
                {"AttributeName": "account_id", "KeyType": "HASH"},
                {"AttributeName": "payment_id", "KeyType": "RANGE"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
    )


def test_disputes_table_keys():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [
                {"AttributeName": "account_id", "KeyType": "HASH"},
                {"AttributeName": "transaction_id", "KeyType": "RANGE"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
    )


def test_call_state_table_key_and_ttl():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [{"AttributeName": "call_id", "KeyType": "HASH"}],
            "TimeToLiveSpecification": {
                "AttributeName": "expires_at",
                "Enabled": True,
            },
            "BillingMode": "PAY_PER_REQUEST",
        },
    )


def test_audit_log_table_keys():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [
                {"AttributeName": "call_id", "KeyType": "HASH"},
                {"AttributeName": "timestamp_seq", "KeyType": "RANGE"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
    )


def test_lex_handler_function_and_table_names():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Handler": "lex_handler.handler",
            "Runtime": "python3.13",
            "Environment": {
                "Variables": {
                    "CALL_STATE_TABLE": assertions.Match.any_value(),
                    "CUSTOMER_TABLE": assertions.Match.any_value(),
                    "ACCOUNTS_TABLE": assertions.Match.any_value(),
                    "CARDS_TABLE": assertions.Match.any_value(),
                    "TRANSACTIONS_TABLE": assertions.Match.any_value(),
                    "PAYMENTS_TABLE": assertions.Match.any_value(),
                    "AUDIT_LOG_TABLE": assertions.Match.any_value(),
                }
            },
        },
    )


def test_lex_handler_can_only_read_transactions():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    actions = set()
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            if "TransactionsTable" in str(statement.get("Resource")):
                found = statement["Action"]
                actions.update([found] if isinstance(found, str) else found)

    assert "dynamodb:Query" in actions
    assert not actions & {
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:BatchWriteItem",
    }


def test_lex_handler_can_only_read_payments():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    actions = set()
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            if "PaymentsTable" in str(statement.get("Resource")):
                found = statement["Action"]
                actions.update([found] if isinstance(found, str) else found)

    assert "dynamodb:Query" in actions
    assert not actions & {
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:BatchWriteItem",
    }


def test_only_lex_live_alias_can_invoke_lex_handler():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::Lambda::Permission",
        {
            "Action": "lambda:InvokeFunction",
            "Principal": "lexv2.amazonaws.com",
            "SourceArn": {
                "Fn::Join": [
                    "",
                    assertions.Match.array_with(
                        [":bot-alias/YXCBA573C4/7LOKARCTUM"]
                    ),
                ]
            },
        },
    )


def test_lex_handler_can_invoke_only_the_agent_model():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    bedrock = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions = statement["Action"]
            actions = [actions] if isinstance(actions, str) else actions
            if any(a.startswith("bedrock:") for a in actions):
                bedrock.append(statement)

    assert len(bedrock) == 1
    assert bedrock[0]["Action"] == "bedrock:InvokeModel"
    resources = str(bedrock[0]["Resource"])
    assert "inference-profile/us.amazon.nova-2-lite-v1:0" in resources
    assert "foundation-model/amazon.nova-2-lite-v1:0" in resources
    assert "*" not in resources.replace("::", "")


def test_lex_handler_has_model_id_and_time_for_bedrock():
    app = core.App()
    stack = InfraStack(app, "infra")
    template = assertions.Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Handler": "lex_handler.handler",
            "Timeout": 20,
            "Environment": {
                "Variables": assertions.Match.object_like(
                    {"MODEL_ID": "us.amazon.nova-2-lite-v1:0"}
                )
            },
        },
    )
