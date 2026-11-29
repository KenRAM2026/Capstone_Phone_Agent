import pytest
from botocore.exceptions import ClientError

from common import agent


class FakeBedrock:
    """Stands in for the Bedrock client. Records what was sent; never calls AWS."""

    def __init__(self, content=None, error=None):
        self.content = content if content is not None else []
        self.error = error
        self.sent = []

    def converse(self, **kwargs):
        self.sent.append(kwargs)
        if self.error:
            raise self.error
        return {"output": {"message": {"content": self.content}}, "stopReason": "tool_use"}


def tool_use(name, tool_input):
    return [{"toolUse": {"toolUseId": "t1", "name": name, "input": tool_input}}]


@pytest.fixture(autouse=True)
def model_id(monkeypatch):
    monkeypatch.setenv("MODEL_ID", "test-model")


# decide


def test_decide_returns_the_tool_and_input():
    fake = FakeBedrock(tool_use("get_balance", {"reply": "Your balance is {balance}."}))

    assert agent.decide("how much do I owe", client=fake) == {
        "tool": "get_balance",
        "input": {"reply": "Your balance is {balance}."},
    }


def test_decide_sends_only_prompt_sentence_and_tools():
    fake = FakeBedrock(tool_use("end_call", {}))

    agent.decide("that's all", client=fake)

    sent = fake.sent[0]
    assert sent["modelId"] == "test-model"
    assert sent["messages"] == [{"role": "user", "content": [{"text": "that's all"}]}]
    assert sent["toolConfig"]["toolChoice"] == {"any": {}}
    names = {t["toolSpec"]["name"] for t in sent["toolConfig"]["tools"]}
    assert names == agent.TOOL_NAMES


def test_tool_list_has_no_write_actions():
    assert not agent.TOOL_NAMES & {
        "make_payment",
        "set_autopay",
        "lock_card",
        "replace_card",
        "change_address",
        "file_dispute",
    }


def test_decide_masks_long_digit_runs_before_sending():
    fake = FakeBedrock(tool_use("get_balance", {"reply": "x"}))

    agent.decide("my card is 4 8 2 1 and ssn 1234, show my last 3", client=fake)

    text = fake.sent[0]["messages"][0]["content"][0]["text"]
    assert "4 8 2 1" not in text
    assert "1234" not in text
    assert "last 3" in text


def test_decide_unknown_tool_becomes_unclear():
    fake = FakeBedrock(tool_use("make_payment", {"amount": 500}))

    assert agent.decide("pay 500", client=fake) == {"tool": "unclear", "input": {}}


def test_decide_no_tool_raises():
    fake = FakeBedrock([{"text": "Your balance is $9,999."}])

    with pytest.raises(agent.AgentError):
        agent.decide("balance", client=fake)


def test_decide_bedrock_error_raises():
    error = ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow"}}, "Converse")

    with pytest.raises(agent.AgentError):
        agent.decide("balance", client=FakeBedrock(error=error))


# safe_reply


@pytest.mark.parametrize(
    "reply",
    [
        "Your current balance is {balance}.",
        "Your minimum payment of {minimum_due} is due {due_date}.",
    ],
)
def test_safe_reply_accepts_allowed_placeholders(reply):
    assert agent.safe_reply("get_balance", reply) == reply


@pytest.mark.parametrize(
    "reply",
    [
        "Your balance is $1,250.75.",  # a number written by the model
        "Your balance is {balance} and your limit is {credit_limit}.",  # not allowed
        "Your payment was {amount}.",  # placeholder from another tool
        "{balance}, {minimum_due}, {due_date}",  # not a sentence
        "Your balance is {balance",  # broken brace
        "You don't owe anything right now.",  # a fact with no placeholder
        "",
        None,
        "word " * 80,  # too long
    ],
)
def test_safe_reply_rejects_bad_replies(reply):
    assert agent.safe_reply("get_balance", reply) is None


def test_safe_reply_unknown_tool_allows_no_placeholders():
    assert agent.safe_reply("end_call", "Your balance is {balance}.") is None


# safe_question


def test_safe_question_ok():
    assert agent.safe_question("Do you want your balance or your transactions?")


@pytest.mark.parametrize("question", ["Is your card 4821?", "What is {balance}?", "", None])
def test_safe_question_rejects_numbers_braces_and_empty(question):
    assert agent.safe_question(question) is None


@pytest.mark.parametrize(
    "tool, reply",
    [
        ("get_latest_payment", "Yes, your payment went through."),
        ("get_latest_payment", "Your payment of {amount} went through."),
        ("get_recent_transactions", "Here are your recent transactions."),
        ("get_recent_transactions", "You have {count} recent transactions."),
    ],
)
def test_safe_reply_needs_the_placeholder_that_carries_the_answer(tool, reply):
    assert agent.safe_reply(tool, reply) is None


# Blank input and error logging


@pytest.mark.parametrize("heard", ["", "  ", None])
def test_decide_blank_is_unclear_without_a_call(heard):
    fake = FakeBedrock(tool_use("get_balance", {"reply": "x"}))

    assert agent.decide(heard, client=fake) == {"tool": "unclear", "input": {}}
    assert fake.sent == []


def test_decide_logs_error_type_but_not_what_was_said(caplog):
    error = ClientError({"Error": {"Code": "ValidationException", "Message": "bad"}}, "Converse")

    with pytest.raises(agent.AgentError):
        agent.decide("my secret words", client=FakeBedrock(error=error))

    assert "ValidationException" in caplog.text
    assert "secret" not in caplog.text
