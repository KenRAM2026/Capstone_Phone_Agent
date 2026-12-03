"""Print one call as a clean, readable timeline. Read only.

Merges three records of the same call, matched by call ID (the Connect
contact ID, which is also the Lex session ID):
- Connect flow log: greeting, which flow blocks ran, transfer or goodbye.
- Lex conversation log: what the caller said and what the agent said.
  (Temporary logging; if it is off, the timeline has no words.)
- Audit log table: verification pass/fail, the AI's tool picks, actions.

Usage (from infra/, with your AWS login, the same one used for cdk deploy):
    python scripts/call_timeline.py --latest
    python scripts/call_timeline.py --call <contact-id>

It never writes to AWS. Verification answers stay hidden, as in the logs.
Account IDs in any text are replaced with <ACCOUNT_ID>.
"""

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone

REGION = "us-west-2"
CONNECT_LOG_GROUP = "/aws/connect/ai-phone-agent"
LEX_LOG_GROUP = "/aws/lex/YXCBA573C4"

AI_TOOLS = {
    "get_balance",
    "get_recent_transactions",
    "get_latest_payment",
    "not_available",
    "transfer_to_human",
    "end_call",
    "unclear",
}
HIDDEN_SLOTS = {
    "{CardLastFour}": "(card last 4, hidden)",
    "{SsnLastFour}": "(SSN last 4, hidden)",
    "{DateOfBirth}": "(date of birth, hidden)",
}
_ACCOUNT_ID = re.compile(r"(?<!\d)\d{12}(?!\d)")


# Parsing (no AWS calls; unit tested)


def redact(text):
    """Replace any 12-digit AWS account ID with <ACCOUNT_ID>."""
    return _ACCOUNT_ID.sub("<ACCOUNT_ID>", str(text))


def to_ms(iso):
    """ISO time ('2026-12-01T14:11:15.123Z' or '+00:00') to epoch milliseconds."""
    iso = iso.replace("Z", "+00:00")
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


def clock(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%H:%M:%S")


def connect_events(raw_events, call_id=None):
    """Parse Connect flow log events into (ms, dict), optionally for one call."""
    out = []
    for event in raw_events:
        try:
            data = json.loads(event["message"])
        except (KeyError, ValueError):
            continue
        if call_id and data.get("ContactId") != call_id:
            continue
        ms = to_ms(data["Timestamp"]) if data.get("Timestamp") else event.get("timestamp", 0)
        out.append((ms, data))
    return sorted(out, key=lambda e: e[0])


def latest_call_id(parsed_connect):
    """The contact ID of the most recent Connect flow log event."""
    for _, data in reversed(parsed_connect):
        if data.get("ContactId"):
            return data["ContactId"]
    return None


def lex_turns(raw_events, call_id):
    """Parse Lex conversation log events for one call into turn dicts."""
    turns = []
    for event in raw_events:
        try:
            data = json.loads(event["message"])
        except (KeyError, ValueError):
            continue
        if data.get("sessionId") != call_id:
            continue
        state = data.get("sessionState") or {}
        turns.append({
            "ms": event.get("timestamp", 0),
            "heard": data.get("inputTranscript"),
            "intent": (state.get("intent") or {}).get("name"),
            "said": [m.get("content", "") for m in data.get("messages") or []],
            "attrs": state.get("sessionAttributes") or {},
        })
    return sorted(turns, key=lambda t: t["ms"])


def audit_rows(items):
    """Audit table items (plain dicts) to sorted (ms, event, result, details)."""
    rows = []
    for item in items:
        rows.append((
            to_ms(item["timestamp"]),
            item.get("event", ""),
            item.get("result", ""),
            item.get("details") or {},
        ))
    return sorted(rows, key=lambda r: r[0])


def describe_connect(data):
    """One Connect flow log event to (service, text), or None to skip it."""
    kind = data.get("ContactFlowModuleType")
    block = data.get("Identifier", "")
    params = data.get("Parameters") or {}
    result = data.get("Results")
    if kind == "PlayPrompt" and params.get("Text"):
        return "Connect", f'played: "{params["Text"]}"'
    if kind == "GetUserInput" and params.get("Text"):
        return "Connect > Lex", f'asked: "{params["Text"]}" (block: {block})'
    if kind == "GetUserInput" and result:
        return "Connect", f"Lex returned intent {result} (block: {block})"
    if kind == "CheckAttribute":
        return "Connect", f"{block}: {result}"
    if kind == "SetAttributes" and params.get("Key") == "esc_summary":
        return "Connect", "summary saved on the contact for the human agent"
    if kind == "SetQueue":
        return "Connect", "queue set: BasicQueue"
    if kind == "CheckStaffing":
        available = "yes" if str(result).lower() == "true" else "no"
        return "Connect", f"agents available: {available}"
    if kind in ("SetEventHook", "UpdateContactEventHooks"):
        return "Connect", "whisper set for the human agent"
    if kind == "TransferContactToQueue":
        return "Connect", "transferred to the human agent queue (CCP)"
    if kind == "Disconnect":
        return "Connect", "call ended"
    return None


def describe_audit(event, result, details):
    """One audit row to (service, text), or None to skip it."""
    if event == "call_start":
        return "Lambda > DynamoDB", "call state created, audit started"
    if event == "verification_attempt":
        return "Lambda > DynamoDB", f"verification {str(result).upper()}"
    if event == "intent_detected" and result == "no_input":
        return "Lambda", "heard nothing, asked again (not counted as a misunderstanding)"
    if event == "intent_detected" and result in AI_TOOLS:
        return "Bedrock", f"AI picked: {result}"
    if event == "action_requested":
        return None  # shown with its result
    if event == "action_result":
        action = details.get("action", "action")
        return "Lambda > DynamoDB", f"{action}: {result}, numbers filled by code"
    if event == "escalation":
        return "Lambda", f"escalate to a human (reason: {details.get('reason', 'unknown')})"
    if event == "call_end":
        return "Lambda > DynamoDB", "call ended, call state cleared"
    return "Lambda", f"{event}: {result}"


def heard_text(heard):
    if heard is None:
        return None
    heard = heard.strip()
    if not heard:
        return "(nothing heard)"
    return HIDDEN_SLOTS.get(heard, f'"{heard}"')


def state_notes(attrs, previous):
    """Short notes for session attributes that changed this turn."""
    notes = []
    if attrs.get("verified") == "true" and previous.get("verified") != "true":
        notes.append("Level 0 > 1 (verified)")
    if attrs.get("silence_count") and attrs.get("silence_count") != previous.get("silence_count"):
        notes.append(f"silence count {attrs['silence_count']}")
    if attrs.get("agent_question") and attrs.get("agent_question") != previous.get("agent_question"):
        notes.append("clarifying question remembered")
    if attrs.get("escalate") == "true" and previous.get("escalate") != "true":
        notes.append("escalate = true")
    if attrs.get("ended") == "true" and previous.get("ended") != "true":
        notes.append("ended = true")
    return notes


def group_audits(turns, audits):
    """Give each audit row to the Lex turn nearest in time.

    The Lex log time and the audit time of the same turn can differ by
    several seconds either way, so a strict cutoff would misplace events.
    Returns one list per turn. With no turns, returns [].
    """
    groups = [[] for _ in turns]
    for row in audits:
        if not turns:
            break
        nearest = min(range(len(turns)), key=lambda i: (abs(turns[i]["ms"] - row[0]), -i))
        groups[nearest].append(row)
    return groups


def build_rows(connect, turns, audits):
    """Merge all sources into sorted (ms, order, service, text) rows.

    Each Lex turn is shown as: caller words, then that turn's audit events
    (AI picks, actions), then call state changes, then the agent's reply.
    """
    rows = []
    order = 0

    def add(ms, service, text):
        nonlocal order
        order += 1
        rows.append((ms, order, service, text))

    for ms, data in connect:
        described = describe_connect(data)
        if described:
            add(ms, *described)

    if not turns:
        for ms, event, result, details in audits:
            described = describe_audit(event, result, details)
            if described:
                add(ms, *described)
        return sorted(rows, key=lambda r: (r[0], r[1]))

    previous_attrs = {}
    for turn, in_turn in zip(turns, group_audits(turns, audits)):
        times = [a[0] for a in in_turn] + [turn["ms"]]
        first, last = min(times), max(times)
        heard = heard_text(turn["heard"])
        if heard:
            intent = f"   [Lex intent: {turn['intent']}]" if turn["intent"] else ""
            add(first - 1, "Caller", heard + intent)
        for ms, event, result, details in in_turn:
            described = describe_audit(event, result, details)
            if described:
                add(ms, *described)
        notes = state_notes(turn["attrs"], previous_attrs)
        if notes:
            add(last, "Call state", ", ".join(notes))
        previous_attrs = turn["attrs"]
        for said in turn["said"]:
            add(last, "Agent (Lex voice)", f'"{said}"')

    return sorted(rows, key=lambda r: (r[0], r[1]))


def call_result(connect, audits):
    """One-line outcome of the call."""
    kinds = [(d.get("ContactFlowModuleType"), str(d.get("Results")).lower()) for _, d in connect]
    reasons = [d.get("reason") for _, e, _, d in audits if e == "escalation"]
    reason = f" ({reasons[-1]})" if reasons else ""
    if any(k == "TransferContactToQueue" for k, _ in kinds):
        return f"transferred to a human{reason}"
    if ("CheckStaffing", "false") in kinds:
        return f"escalated{reason}, no agent available: call-back message played"
    if any(e == "call_end" for _, e, _, _ in audits):
        return "caller finished, goodbye"
    if reasons:
        return f"escalated{reason}"
    return "caller hung up or call still in progress"


def render(call_id, rows, result, has_words=True, color=False):
    """The timeline as text."""
    def paint(text, code):
        return f"\033[{code}m{text}\033[0m" if color else text

    colors = {"Caller": "36", "Agent (Lex voice)": "32", "Bedrock": "35", "Call state": "33"}
    lines = []
    if rows:
        start, end = rows[0][0], rows[-1][0]
        seconds = max(0, (end - start) // 1000)
        when = datetime.fromtimestamp(start / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines.append(paint(f"CALL {call_id}", "1"))
        lines.append(f"{when}   duration {seconds // 60}m {seconds % 60}s   result: {result}")
    else:
        lines.append(paint(f"CALL {call_id}", "1"))
        lines.append("No records found for this call yet. Logs can take up to a minute to arrive.")
    if rows and not has_words:
        lines.append("Note: no Lex conversation log for this call, so caller and agent words are missing.")
    lines.append("")
    lines.append(paint(f"{'TIME':<10}{'SERVICE':<20}WHAT HAPPENED", "1"))
    for ms, _, service, text in rows:
        lines.append(paint(f"{clock(ms):<10}{service:<20}{redact(text)}", colors.get(service, "0")))
    return "\n".join(lines)


# AWS reads (thin wrappers; read only)


def _filter_events(logs, group, start_ms, pattern=None):
    params = {"logGroupName": group, "startTime": start_ms}
    if pattern:
        params["filterPattern"] = pattern
    events = []
    try:
        for page in logs.get_paginator("filter_log_events").paginate(**params):
            events.extend(page.get("events", []))
    except logs.exceptions.ResourceNotFoundException:
        return []
    return events


def _audit_table(dynamodb_client):
    names = []
    for page in dynamodb_client.get_paginator("list_tables").paginate():
        names.extend(page["TableNames"])
    for name in names:
        if "audit" in name.lower():
            return name
    raise SystemExit("Could not find the audit log table.")


def _audit_items(dynamodb, table_name, call_id):
    from boto3.dynamodb.conditions import Key

    table = dynamodb.Table(table_name)
    items, kwargs = [], {"KeyConditionExpression": Key("call_id").eq(call_id)}
    while True:
        page = table.query(**kwargs)
        items.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Print one call as a timeline (read only).")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--latest", action="store_true", help="the most recent call")
    which.add_argument("--call", help="a contact ID")
    parser.add_argument("--hours", type=float, default=6, help="how far back to look (default 6)")
    parser.add_argument("--region", default=REGION)
    parser.add_argument("--no-color", action="store_true")
    args = parser.parse_args(argv)

    import boto3

    session = boto3.Session(region_name=args.region)
    logs = session.client("logs")
    start_ms = int((time.time() - args.hours * 3600) * 1000)

    if args.latest:
        all_connect = connect_events(_filter_events(logs, CONNECT_LOG_GROUP, start_ms))
        call_id = latest_call_id(all_connect)
        if not call_id:
            raise SystemExit(f"No calls found in the last {args.hours:g} hours.")
    else:
        call_id = args.call

    connect = connect_events(
        _filter_events(logs, CONNECT_LOG_GROUP, start_ms, f'"{call_id}"'), call_id
    )
    turns = lex_turns(_filter_events(logs, LEX_LOG_GROUP, start_ms, f'"{call_id}"'), call_id)
    table = _audit_table(session.client("dynamodb"))
    audits = audit_rows(_audit_items(session.resource("dynamodb"), table, call_id))

    rows = build_rows(connect, turns, audits)
    color = sys.stdout.isatty() and not args.no_color
    print(render(call_id, rows, call_result(connect, audits), has_words=bool(turns), color=color))


if __name__ == "__main__":
    main()
