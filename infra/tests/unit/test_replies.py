from datetime import date
from decimal import Decimal

import pytest

from common import replies

# fill


def test_fill_replaces_every_placeholder():
    text = replies.fill(
        "Your balance is {balance}, due {due_date}.",
        {"balance": Decimal("1250.75"), "due_date": date(2026, 12, 15)},
    )

    assert text == "Your balance is $1,250.75, due December 15."


def test_fill_text_without_placeholders_is_unchanged():
    assert replies.fill("Thank you.", {}) == "Thank you."


def test_fill_missing_value_blocks_the_reply():
    with pytest.raises(replies.UnfilledPlaceholder):
        replies.fill("Your balance is {balance}.", {})


def test_fill_none_value_blocks_the_reply():
    with pytest.raises(replies.UnfilledPlaceholder):
        replies.fill("Your balance is {balance}.", {"balance": None})


@pytest.mark.parametrize("template", ["Balance {Balance}.", "Balance {balance.", "Balance }."])
def test_fill_broken_placeholder_blocks_the_reply(template):
    with pytest.raises(replies.UnfilledPlaceholder):
        replies.fill(template, {"balance": Decimal("1.00"), "Balance": Decimal("1.00")})


@pytest.mark.parametrize("value", [12.5, True, ["x"]])
def test_fill_value_with_no_speech_format_blocks_the_reply(value):
    with pytest.raises(replies.UnfilledPlaceholder):
        replies.fill("Value {x}.", {"x": value})


def test_fill_ignores_extra_values():
    assert replies.fill("Due {due_date}.", {"due_date": date(2027, 1, 3), "balance": Decimal("5")}) == (
        "Due January 3."
    )


# format_value


@pytest.mark.parametrize(
    "value, spoken",
    [
        (Decimal("0"), "$0.00"),
        (Decimal("35"), "$35.00"),
        (Decimal("1250.75"), "$1,250.75"),
        (Decimal("-12.50"), "-$12.50"),
        (date(2026, 12, 5), "December 5"),
        (5, "5"),
        ("ending 4821", "ending 4821"),
    ],
)
def test_format_value_for_speech(value, spoken):
    assert replies.format_value(value) == spoken
