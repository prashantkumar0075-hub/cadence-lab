"""Cadence Lab v2: an LLM send-planning agent traced with Sentry Agent Monitoring.

The model decides which tools to call and writes the hold reasons. The tools enforce the policy.
Run modes:
  baseline  - each journey is planned by a fresh agent run with its own empty ledger (the bug)
  corrected - one agent run plans all journeys in priority order against one shared ledger
"""
import json
import os
import time

import sentry_sdk
from sentry_sdk.consts import OP, SPANDATA

from .data import JOURNEYS, SUBSCRIBERS
from .tools import Ledger, TOOL_SCHEMAS, run_tool

MODEL = os.environ.get("CADENCE_MODEL", "openai/gpt-4.1-mini")
MAX_TURNS = 40

SYSTEM = (
    "You plan today's marketing email sends. For each journey you are given, in the order given: "
    "call lookup_audience, then call check_policy for every key it returns, then call reserve_send only for "
    "keys where check_policy returned allowed=true. Never reserve a key that was not checked. "
    "When every journey is done, reply with JSON only: "
    '{"approved": [{"journey": id, "key": k}], "held": [{"journey": id, "key": k, "reason": short plain reason}]}'
)


def _journey_prompt(journeys):
    lines = [f"- {j['id']}: {j['name']} (priority {j['priority']}). {j['brief']}" for j in journeys]
    return "Plan these journeys:\n" + "\n".join(lines)


def _parse_final(text):
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        return {"approved": [], "held": [], "parse_error": True}
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return {"approved": [], "held": [], "parse_error": True}


def run_agent(client, journeys, ledger, agent_name):
    """One agent invocation: a tool-calling loop. Returns (final_plan, stats)."""
    stats = {"model_calls": 0, "tool_calls": 0, "tool_errors": 0, "input_tokens": 0, "output_tokens": 0}
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": _journey_prompt(journeys)}]
    with sentry_sdk.start_span(name=f"invoke_agent {agent_name}", attributes={"sentry.op": OP.GEN_AI_INVOKE_AGENT}) as span:
        span.set_attribute(SPANDATA.GEN_AI_AGENT_NAME, agent_name)
        span.set_attribute(SPANDATA.GEN_AI_OPERATION_NAME, "invoke_agent")
        span.set_attribute(SPANDATA.GEN_AI_REQUEST_MODEL, MODEL)
        final = None
        for _ in range(MAX_TURNS):
            # The OpenAI integration records this call as a gen_ai.chat span with tokens and model.
            resp = client.chat.completions.create(model=MODEL, messages=messages, tools=TOOL_SCHEMAS,
                                                  temperature=0)
            stats["model_calls"] += 1
            if isinstance(resp, str):  # non-JSON reply from the model endpoint: fail loudly with its text
                raise RuntimeError(f"model endpoint returned non-JSON: {resp[:400]}")
            if getattr(resp, "usage", None):
                stats["input_tokens"] += resp.usage.prompt_tokens or 0
                stats["output_tokens"] += resp.usage.completion_tokens or 0
            msg = resp.choices[0].message
            calls = msg.tool_calls or []
            messages.append({"role": "assistant", "content": msg.content or "",
                             **({"tool_calls": [c.model_dump() if hasattr(c, "model_dump") else c for c in calls]}
                                if calls else {})})
            if not calls:
                final = _parse_final(msg.content)
                break
            for call in calls:
                name, args = call.function.name, call.function.arguments
                with sentry_sdk.start_span(name=f"execute_tool {name}", attributes={"sentry.op": OP.GEN_AI_EXECUTE_TOOL}) as tspan:
                    tspan.set_attribute(SPANDATA.GEN_AI_TOOL_NAME, name)
                    tspan.set_attribute(SPANDATA.GEN_AI_TOOL_INPUT, args or "")
                    result = run_tool(ledger, name, args)
                    tspan.set_attribute(SPANDATA.GEN_AI_TOOL_OUTPUT, json.dumps(result))
                    if "error" in result:
                        stats["tool_errors"] += 1
                        tspan.set_attribute("cadence.tool_error", result["error"])
                stats["tool_calls"] += 1
                messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)})
        if final is None:
            final = {"approved": [], "held": [], "turn_limit": True}
        for k, v in stats.items():
            span.set_attribute(f"cadence.{k}", v)
    return final, stats


def summarise(ledger):
    keys = [k for _, k in ledger.approvals]
    unique = sorted(set(keys))
    return {"approved_sends": len(keys), "unique_people": len(unique), "collisions": len(keys) - len(unique),
            "approvals": [{"journey": j, "key": k, "name": SUBSCRIBERS[k]["name"]} for j, k in ledger.approvals]}


def run_plan(client, mode):
    """mode = baseline | corrected. Returns a result dict; the root span carries the plan outcome."""
    shared = mode == "corrected"
    ledger = Ledger(shared=shared)
    ordered = sorted(JOURNEYS, key=lambda j: j["priority"])
    totals = {"model_calls": 0, "tool_calls": 0, "tool_errors": 0, "input_tokens": 0, "output_tokens": 0}
    plans = []
    t0 = time.perf_counter()
    sentry_sdk.new_trace()  # each plan gets its own trace
    with sentry_sdk.start_span(name=f"cadence plan ({mode})", attributes={"sentry.op": "cadence.plan"}) as root:
        root.set_attribute("cadence.mode", mode)
        if shared:
            plan, st = run_agent(client, ordered, ledger, "cadence-planner")
            plans.append(plan)
            for k in totals:
                totals[k] += st[k]
        else:
            for j in ordered:
                ledger.start_journey()
                plan, st = run_agent(client, [j], ledger, f"cadence-{j['id']}")
                plans.append(plan)
                for k in totals:
                    totals[k] += st[k]
        summary = summarise(ledger)
        for k in ("approved_sends", "unique_people", "collisions"):
            root.set_attribute(f"cadence.{k}", summary[k])
        trace_id = getattr(root, "trace_id", None)
    summary.update(totals)
    summary["mode"] = mode
    summary["model"] = MODEL
    summary["seconds"] = round(time.perf_counter() - t0, 2)
    summary["trace_id"] = trace_id
    summary["held"] = [h for p in plans for h in p.get("held", [])]
    summary["model_approved_matches_ledger"] = sorted(
        (a.get("journey"), a.get("key")) for p in plans for a in p.get("approved", [])
    ) == sorted(ledger.approvals)
    return summary
