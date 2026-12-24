"""Deterministic tools the agent calls. The policy lives here, not in the model."""
import json
from .data import SUBSCRIBERS, JOURNEYS, WEEKLY_CAP


class Ledger:
    """Today's planned sends. shared=False reproduces the bug: every journey starts with an empty ledger."""

    def __init__(self, shared: bool):
        self.shared = shared
        self.reserved = {}      # key -> journey id
        self.checked = set()    # (journey, key) pairs that passed check_policy
        self.approvals = []     # (journey, key) in order

    def start_journey(self):
        if not self.shared:
            self.reserved = {}


def lookup_audience(ledger, journey_id):
    j = next((j for j in JOURNEYS if j["id"] == journey_id), None)
    if j is None:
        return {"error": f"unknown journey '{journey_id}'"}
    return {"journey": j["id"], "keys": list(j["audience"])}


def check_policy(ledger, journey_id, key):
    s = SUBSCRIBERS.get(key)
    if s is None:
        return {"key": key, "allowed": False, "reason": "unknown subscriber key"}
    if not s["consent"]:
        return {"key": key, "allowed": False, "reason": "no explicit consent"}
    planned = 1 if key in ledger.reserved else 0
    if s["sends_this_week"] + planned >= WEEKLY_CAP:
        return {"key": key, "allowed": False, "reason": f"weekly cap of {WEEKLY_CAP} reached"}
    if key in ledger.reserved:
        return {"key": key, "allowed": False,
                "reason": f"already reserved today by the {ledger.reserved[key]} journey"}
    ledger.checked.add((journey_id, key))
    return {"key": key, "allowed": True}


def reserve_send(ledger, journey_id, key):
    if (journey_id, key) not in ledger.checked:
        return {"key": key, "reserved": False, "error": "check_policy must pass before reserve_send"}
    ledger.reserved[key] = journey_id
    ledger.approvals.append((journey_id, key))
    return {"key": key, "reserved": True}


TOOLS = {"lookup_audience": lookup_audience, "check_policy": check_policy, "reserve_send": reserve_send}

TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "lookup_audience", "description": "List the subscriber keys that qualify for a journey today.",
        "parameters": {"type": "object", "properties": {"journey_id": {"type": "string"}},
                       "required": ["journey_id"]}}},
    {"type": "function", "function": {
        "name": "check_policy",
        "description": "Check consent, the weekly cap and today's reservations for one subscriber key.",
        "parameters": {"type": "object", "properties": {"journey_id": {"type": "string"}, "key": {"type": "string"}},
                       "required": ["journey_id", "key"]}}},
    {"type": "function", "function": {
        "name": "reserve_send", "description": "Reserve today's send for a key that passed check_policy.",
        "parameters": {"type": "object", "properties": {"journey_id": {"type": "string"}, "key": {"type": "string"}},
                       "required": ["journey_id", "key"]}}},
]


def run_tool(ledger, name, args_json):
    try:
        args = json.loads(args_json or "{}")
    except json.JSONDecodeError:
        return {"error": "arguments were not valid JSON"}
    fn = TOOLS.get(name)
    if fn is None:
        return {"error": f"unknown tool '{name}'"}
    try:
        return fn(ledger, **args)
    except TypeError as e:
        return {"error": f"bad arguments: {e}"}
