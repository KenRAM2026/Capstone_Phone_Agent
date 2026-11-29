"""Reply fill: put real values into a reply written with {placeholders}.

Replies never state numbers themselves. They use placeholders such as
{balance}, and code fills each one from data it fetched (spec, The AI
Agent). If any placeholder cannot be filled, the reply is blocked.
The LLM's replies will go through this same fill later.

Values are formatted for speech:
- Decimal: money, "$1,250.75"
- date: "December 15"
- int: plain number
- str: as is
"""

import re
from datetime import date
from decimal import Decimal

_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


class UnfilledPlaceholder(Exception):
    """A reply had a placeholder with no value, or a broken placeholder."""


def fill(template, values):
    """Return the template with every {name} replaced by values[name].

    Raises UnfilledPlaceholder if a placeholder has no value or a value
    that cannot be spoken, or if a stray brace is left in the template,
    so the reply is never spoken.
    """
    leftover = _PLACEHOLDER.sub("", template)
    if "{" in leftover or "}" in leftover:
        raise UnfilledPlaceholder("broken placeholder in reply")

    def replace(match):
        name = match.group(1)
        if values.get(name) is None:
            raise UnfilledPlaceholder(name)
        try:
            return format_value(values[name])
        except TypeError as err:
            raise UnfilledPlaceholder(name) from err

    return _PLACEHOLDER.sub(replace, template)


def format_value(value):
    """Turn one fetched value into text for speech."""
    if isinstance(value, bool):
        raise TypeError("yes/no values are not spoken in replies")
    if isinstance(value, Decimal):
        sign = "-" if value < 0 else ""
        return f"{sign}${abs(value):,.2f}"
    if isinstance(value, date):
        return f"{value:%B} {value.day}"
    if isinstance(value, (int, str)):
        return str(value)
    raise TypeError(f"no speech format for {type(value).__name__}")
