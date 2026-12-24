"""Run both plans against a real model and send the traces to Sentry.

Env: SENTRY_DSN (traces), CADENCE_BASE_URL + CADENCE_MODEL (any OpenAI-compatible server; default local Ollama qwen2.5:7b).
"""
import json
import os

import sentry_sdk
from openai import OpenAI
from sentry_sdk.integrations.openai import OpenAIIntegration

from cadence.agent import run_plan


def main():
    sentry_sdk.init(
        dsn=os.environ.get("SENTRY_DSN"),
        environment=os.environ.get("SENTRY_ENVIRONMENT", "rehearsal"),
        release="cadence-lab@2.0.0",
        traces_sample_rate=1.0,
        integrations=[OpenAIIntegration()],
    )
    client = OpenAI(base_url=os.environ.get("CADENCE_BASE_URL", "http://localhost:11434/v1"),
                    api_key=os.environ.get("CADENCE_API_KEY", "ollama"))
    results = [run_plan(client, m) for m in ("baseline", "corrected")]
    sentry_sdk.flush(timeout=10)
    json.dump(results, open("results.json", "w"), indent=2)
    for r in results:
        print(f"{r['mode']:>9}: {r['approved_sends']} approved, {r['unique_people']} people, "
              f"{r['collisions']} collisions | {r['model_calls']} model calls, {r['tool_calls']} tool calls, "
              f"{r['tool_errors']} tool errors, tokens {r['input_tokens']}/{r['output_tokens']}, "
              f"{r['seconds']} s, trace {r['trace_id']}")
        print("   approvals:", [(a["journey"], a["key"]) for a in r["approvals"]])
        print("   held:", [(h.get("journey"), h.get("key"), h.get("reason")) for h in r["held"]])
        for e in r["errors"]:
            print("   tool error:", e)
    bad = [r for r in results if r["mode"] == "corrected" and r["collisions"] != 0]
    if bad:
        print("WARNING: the corrected plan still has duplicate sends")


if __name__ == "__main__":
    main()
