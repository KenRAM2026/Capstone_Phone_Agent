import os

from aws_cdk import Duration, Stack, aws_iam as iam, aws_lambda as lambda_
from constructs import Construct

from infra.data_tables import DataTables

# Lambda code lives in infra/lambda, next to this package.
LAMBDA_DIR = os.path.join(os.path.dirname(__file__), "..", "lambda")

# Credit-Card-Services-Bot and its Live alias (used by the Connect flow).
# The bot is managed in the console, so it is referenced here by ID.
LEX_BOT_ID = "YXCBA573C4"
LEX_LIVE_ALIAS_ID = "7LOKARCTUM"

# The AI agent's model on Bedrock (a US cross-region inference profile).
# To switch models, change these two and run cdk deploy.
MODEL_ID = "us.amazon.nova-2-lite-v1:0"
MODEL_FOUNDATION_ID = "amazon.nova-2-lite-v1:0"
MODEL_REGIONS = ["us-east-1", "us-east-2", "us-west-2"]


class InfraStack(Stack):

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self.data_tables = DataTables(self, "DataTables")
        tables = self.data_tables

        # Lex code hook: identify and verify (Level 0 to 1), then read
        # actions at Level 1. No LLM.
        self.lex_handler_fn = lambda_.Function(
            self,
            "LexHandlerFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="lex_handler.handler",
            code=lambda_.Code.from_asset(LAMBDA_DIR, exclude=["**/__pycache__"]),
            # Room for one Bedrock call (read timeout 8 s) on agent turns.
            timeout=Duration.seconds(20),
            environment={
                "CALL_STATE_TABLE": tables.call_state_table.table_name,
                "CUSTOMER_TABLE": tables.customer_table.table_name,
                "ACCOUNTS_TABLE": tables.accounts_table.table_name,
                "CARDS_TABLE": tables.cards_table.table_name,
                "TRANSACTIONS_TABLE": tables.transactions_table.table_name,
                "PAYMENTS_TABLE": tables.payments_table.table_name,
                "MODEL_ID": MODEL_ID,
                "AUDIT_LOG_TABLE": tables.audit_log_table.table_name,
            },
        )

        # Only what it needs: read the bank data, read and write call
        # state, and add audit entries (no reading or deleting the log).
        tables.customer_table.grant_read_data(self.lex_handler_fn)
        tables.accounts_table.grant_read_data(self.lex_handler_fn)
        tables.cards_table.grant_read_data(self.lex_handler_fn)
        tables.transactions_table.grant_read_data(self.lex_handler_fn)
        tables.payments_table.grant_read_data(self.lex_handler_fn)
        tables.call_state_table.grant_read_write_data(self.lex_handler_fn)
        tables.audit_log_table.grant(self.lex_handler_fn, "dynamodb:PutItem")

        # The agent may call only its one model, through the inference
        # profile, in the regions that profile routes to.
        self.lex_handler_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=[
                    f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/{MODEL_ID}",
                    *[
                        f"arn:aws:bedrock:{region}::foundation-model/{MODEL_FOUNDATION_ID}"
                        for region in MODEL_REGIONS
                    ],
                ],
            )
        )

        # Only the bot's Live alias may call this function.
        self.lex_handler_fn.add_permission(
            "AllowLexLiveAlias",
            principal=iam.ServicePrincipal("lexv2.amazonaws.com"),
            action="lambda:InvokeFunction",
            source_arn=(
                f"arn:aws:lex:{self.region}:{self.account}:"
                f"bot-alias/{LEX_BOT_ID}/{LEX_LIVE_ALIAS_ID}"
            ),
        )
