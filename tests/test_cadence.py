import sentry_sdk

from cadence.agent import run_plan
from cadence.tools import Ledger, check_policy, reserve_send
from tests.fakes import FakeModel

sentry_sdk.init(dsn=None, traces_sample_rate=1.0)


def test_no_consent_is_held():
    led = Ledger(shared=True)
    assert check_policy(led, "cart", "D") == {"key": "D", "allowed": False, "reason": "no explicit consent"}


def test_weekly_cap_is_held():
    led = Ledger(shared=True)
    assert check_policy(led, "renewal", "E")["allowed"] is False
    assert "weekly cap" in check_policy(led, "renewal", "E")["reason"]


def test_unknown_key_is_held():
    assert check_policy(Ledger(shared=True), "cart", "Z")["reason"] == "unknown subscriber key"


def test_reserve_without_check_is_refused():
    led = Ledger(shared=True)
    r = reserve_send(led, "cart", "A")
    assert r["reserved"] is False and "check_policy" in r["error"]
    assert led.approvals == []


def test_shared_ledger_blocks_second_journey():
    led = Ledger(shared=True)
    assert check_policy(led, "cart", "A")["allowed"]
    reserve_send(led, "cart", "A")
    r = check_policy(led, "welcome", "A")
    assert r["allowed"] is False and "cart" in r["reason"]


def test_baseline_reproduces_three_duplicates():
    r = run_plan(FakeModel(), "baseline")
    assert (r["approved_sends"], r["unique_people"], r["collisions"]) == (8, 5, 3)
    assert r["model_calls"] >= 3 and r["tool_errors"] == 0
    assert r["model_approved_matches_ledger"]


def test_corrected_has_no_duplicates_and_keeps_cart_for_ananya():
    r = run_plan(FakeModel(), "corrected")
    assert (r["approved_sends"], r["unique_people"], r["collisions"]) == (5, 5, 0)
    assert {"journey": "cart", "key": "A", "name": "Ananya Rao"} in r["approvals"]
    held_a = [h for h in r["held"] if h["key"] == "A"]
    assert {h["journey"] for h in held_a} == {"renewal", "welcome"}
    assert r["model_approved_matches_ledger"]


def test_sloppy_model_cannot_slip_a_send_through():
    r = run_plan(FakeModel(sloppy=True), "corrected")
    assert r["approved_sends"] == 0 and r["tool_errors"] > 0


class LoopingModel(FakeModel):
    """Keeps asking for the same audience, like the 7B baseline renewal agent did on 24 Dec."""

    def create(self, model, messages, tools, temperature, max_tokens=None):
        from types import SimpleNamespace as NS
        call = self._call("lookup_audience", journey_id="renewal")
        return NS(choices=[NS(message=NS(content="", tool_calls=[call]))],
                  usage=NS(prompt_tokens=50, completion_tokens=5))


def test_loop_guard_stops_a_looping_model_early():
    r = run_plan(LoopingModel(), "corrected")
    assert r["repeat_calls"] == 6
    assert r["model_calls"] == 7          # 1 real lookup + 6 repeats, then the guard stops it
    assert r["approved_sends"] == 0
