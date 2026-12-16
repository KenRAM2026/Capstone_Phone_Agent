# Automated Conversational Phone Agent for Credit Card Servicing

VCU Capstone Project sponsored by Capital One

An AI phone agent for inbound credit card servicing calls. It verifies the caller, understands requests in their own words, answers from a mock bank database, and transfers to a human when needed.

The main design rule: **the AI understands and talks, code decides and acts.** The AI only requests tools. It never runs actions and never sees account data.

## Current status

| Feature | Status |
| :---- | :---- |
| Caller verification (card last 4, SSN last 4, date of birth) | Working |
| Balance, minimum due, and due date | Working |
| Recent transactions (up to 5) | Working |
| Latest payment status | Working |
| Several requests in one sentence, clarifying questions | Working |
| Transfer to a human with a short summary | Working |
| Audit log | Working |
| One-time code (Level 2 verification) | Not built yet |
| Payments, autopay, lock card, replacement card, address change, disputes | Not built yet |

All customer and account data is fake.

## How it works

```
Caller -> Amazon Connect -> Amazon Lex V2 -> AWS Lambda -> Amazon Bedrock
                                                        -> Amazon DynamoDB
```

| Service | Job |
| :---- | :---- |
| Amazon Connect | Answers the phone, plays the greeting, transfers to a human |
| Amazon Lex V2 | Turns speech into text and collects verification answers |
| AWS Lambda (Python) | Checks the rules, runs actions, fills in every number |
| Amazon Bedrock (Nova 2 Lite) | Understands the request and words the reply |
| Amazon DynamoDB | Mock bank data, call state, and audit log |
| Amazon CloudWatch | Logs |

1. Connect answers and says the caller is speaking with an automated agent and may be recorded.
2. Lex collects the verification answers and Lambda checks them. No AI is used in this step.
3. The caller asks for something in their own words, and the AI picks which tools fit.
4. Lambda checks the request, reads the data, and fills in the reply.
5. The conversation continues until the caller is done or is transferred.

## Safety rules

- No AI until the caller is verified.
- Verification answers collected by Lex are never sent to the AI.
- Every account number, amount, and date spoken comes from the database. A reply with a missing value is blocked.
- Three failed verification attempts transfer the call to a human.
- The audit log records verification as pass or fail only.

## Folder structure

```
Documentation/            project documents
infra/
  app.py                  CDK entry point
  infra/                  AWS resources defined in CDK (Lambda, tables, permissions)
  lambda/
    lex_handler.py        entry point, called by Lex on each turn
    common/               verification, AI agent, mock bank API, replies,
                          call state, audit log, escalation
  connect/                exported Connect call flow and whisper
  lex/                    exported Lex bot
  scripts/
    call_timeline.py      prints one call as a readable timeline
  tests/unit/             unit tests
```

Connect and Lex are managed in AWS, not by CDK. The files in `connect/` and `lex/` are exported copies, so editing them does not change the live system.

## Setup

You need Python 3.13. To deploy, you also need Node.js, the AWS CDK CLI, and access to the team AWS account.

```
cd infra
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

On Windows, activate with `.venv\Scripts\activate.bat`.

Run the commands below from `infra/` with the virtual environment active.

### Run the tests

```
python -m pytest
```

The tests use fake data and never call live AWS.

### Deploy

The project runs in `us-west-2`.

```
cdk diff
cdk deploy
```

This deploys the Lambda, its permissions, and the DynamoDB tables. It does not create the Connect instance, phone number, or Lex bot, and it does not load test data. The Lex bot and alias IDs are set in `infra/infra/infra_stack.py`.

### View a call

```
python scripts/call_timeline.py --latest
python scripts/call_timeline.py --call <contact-id>
```

This reads the AWS logs and changes nothing. It needs an AWS login. What the caller and agent said only appears if Lex conversation logging is on.
