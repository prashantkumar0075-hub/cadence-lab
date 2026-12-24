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

MODEL = os.environ.get("CADENCE_MODEL", "qwen2.5:7b")
MAX_TURNS = 60

SYSTEM = (
    "You plan today's marketing email sends. Work through the journeys in the order given, one journey at a time. "
    "For a journey: 1) call lookup_audience with its journey_id. 2) For each key it returns, in order, call "
    "check_policy with that journey_id and key, and if the result says allowed=true call reserve_send with the "
    "same journey_id and key before you check the next key. Use only keys returned by lookup_audience and the "
    "exact journey_id strings given. Never call reserve_send for a key whose check_policy was not allowed. "
    "When every journey is done, reply with JSON only: "
    '{"approved": [{"journey": id, "key": k}], "held": [{"journey": id, "key": k, "reason": short plain reason}]}'
)


def _journey_prompt(journeys):
    lines = [f"- {j['id']}: {j['name']} (priority {j['priority']}). {j['brief']}" for j in journeys]
    return "Plan these journeys:\n" + "\n".join(lines)


def _is_json(text):
    try:
        json.loads(text or "{}")
        return True
    except json.JSONDecodeError:
        return False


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
    stats = {"model_calls": 0, "tool_calls": 0, "tool_errors": 0, "input_tokens": 0, "output_tokens": 0,
             "repeat_calls": 0, "errors": []}
    seen = {}            # (tool, args) -> earlier result: the loop guard
    repeats_in_a_row = 0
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
                                                  temperature=0, max_tokens=400)
            stats["model_calls"] += 1
            if isinstance(resp, str):  # non-JSON reply from the model endpoint: fail loudly with its text
                raise RuntimeError(f"model endpoint returned non-JSON: {resp[:400]}")
            if getattr(resp, "usage", None):
                stats["input_tokens"] += resp.usage.prompt_tokens or 0
                stats["output_tokens"] += resp.usage.completion_tokens or 0
            msg = resp.choices[0].message
            print(f"  [{agent_name}] call {stats['model_calls']}: "
                  f"{[c.function.name for c in (msg.tool_calls or [])] or 'final answer'}", flush=True)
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
                    sig = (name, json.dumps(json.loads(args or "{}"), sort_keys=True) if _is_json(args) else args)
                    if sig in seen:
                        # Loop guard: a repeated call gets the earlier answer and a nudge, not a fresh run.
                        stats["repeat_calls"] += 1
                        repeats_in_a_row += 1
                        result = {"repeat": True, "earlier_result": seen[sig],
                                  "note": "You already made this exact call. Use the earlier result and move on "
                                          "to the next unchecked key or journey, or give the final JSON."}
                        tspan.set_attribute("cadence.repeat_call", True)
                    else:
                        repeats_in_a_row = 0
                        result = run_tool(ledger, name, args)
                        seen[sig] = result
                    tspan.set_attribute(SPANDATA.GEN_AI_TOOL_OUTPUT, json.dumps(result))
                    if "error" in result:
                        stats["tool_errors"] += 1
                        stats["errors"].append(f"{name}({args}): {result['error']}")
                        tspan.set_attribute("cadence.tool_error", result["error"])
                stats["tool_calls"] += 1
                messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)})
            if repeats_in_a_row >= 6:
                final = {"approved": [], "held": [], "stopped": "loop guard: six repeated calls in a row"}
                span.set_attribute("cadence.stopped_by_loop_guard", True)
                break
        if final is None:
            final = {"approved": [], "held": [], "turn_limit": True}
        for k, v in stats.items():
            if k != "errors":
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
    totals = {"model_calls": 0, "tool_calls": 0, "tool_errors": 0, "input_tokens": 0, "output_tokens": 0,
              "repeat_calls": 0}
    errors = []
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
            errors += st["errors"]
        else:
            for j in ordered:
                ledger.start_journey()
                plan, st = run_agent(client, [j], ledger, f"cadence-{j['id']}")
                plans.append(plan)
                for k in totals:
                    totals[k] += st[k]
                errors += st["errors"]
        summary = summarise(ledger)
        for k in ("approved_sends", "unique_people", "collisions"):
            root.set_attribute(f"cadence.{k}", summary[k])
        trace_id = getattr(root, "trace_id", None)
    summary.update(totals)
    summary["mode"] = mode
    summary["model"] = MODEL
    summary["seconds"] = round(time.perf_counter() - t0, 2)
    summary["trace_id"] = trace_id
    summary["errors"] = errors
    summary["held"] = [h for p in plans for h in p.get("held", [])]
    summary["model_approved_matches_ledger"] = sorted(
        (a.get("journey"), a.get("key")) for p in plans for a in p.get("approved", [])
    ) == sorted(ledger.approvals)
    return summary
