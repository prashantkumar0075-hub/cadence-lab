# Cadence Lab v2

An LLM send-planning agent for marketing journeys, traced end to end with Sentry Agent Monitoring.

**The problem.** Ananya Rao left a basket three hours ago, her membership is due next week and she joined the newsletter yesterday. Three journeys each check the same send history, and each approves her. Nothing errors. She still gets three emails today.

**The agent.** An open-weight model (`qwen2.5:7b`, run locally with Ollama: no API bill) plans today's sends by calling three tools: `lookup_audience`, `check_policy` (consent, a two-a-week cap and today's reservations) and `reserve_send`. The model chooses the calls and writes the hold reasons. The tools enforce the policy, so the model can't approve a send that wasn't checked.

| Run | How it plans | Result |
|---|---|---|
| `baseline` | One fresh agent per journey, each with an empty ledger | 8 approvals for 5 people, 3 duplicates |
| `corrected` | One agent plans all journeys in priority order against one shared ledger | 5 approvals for 5 people, 0 duplicates |

All eight subscribers are fictional. Nothing connects to Salesforce or sends email.

## What Sentry records
- `cadence.plan`: the root span, with `cadence.approved_sends`, `cadence.unique_people` and `cadence.collisions`.
- `gen_ai.invoke_agent`: one per agent run, with model calls, tool calls, tool errors and token totals.
- `gen_ai.chat`: one per model call, recorded by Sentry's OpenAI integration (model, input and output tokens, latency).
- `gen_ai.execute_tool`: one per tool call, with the arguments and the result. A repeated identical call is marked `cadence.repeat_call` and answered from the earlier result (the loop guard).

## Run it
```
pip install -r requirements.txt
python -m pytest -q tests                                  # offline, scripted model
ollama pull qwen2.5:7b && SENTRY_DSN=... python run.py   # real model, traces to Sentry
```
In GitHub Actions, run the `rehearse` workflow. It starts Ollama on the runner and sends traces to the Sentry DSN given as the run input (or the `SENTRY_DSN` secret).

## Tests
Nine offline tests cover consent, the weekly cap, unknown keys, the reserve-without-check guard, the shared ledger, both plans, a sloppy model that tries to reserve without checking, and a looping model that the loop guard stops.

## License
MIT. See LICENSE.
