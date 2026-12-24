"""A scripted stand-in for the model, used only by the offline tests."""
import json
import re
from types import SimpleNamespace as NS


class _Call(NS):
    def model_dump(self):
        return {"id": self.id, "type": "function",
                "function": {"name": self.function.name, "arguments": self.function.arguments}}


class FakeModel:
    """Follows the system prompt one tool call at a time. sloppy=True reserves without checking first."""

    def __init__(self, sloppy=False):
        self.sloppy = sloppy
        self.chat = NS(completions=NS(create=self.create))
        self.n = 0

    def _call(self, name, **args):
        self.n += 1
        return _Call(id=f"call_{self.n}", type="function",
                     function=NS(name=name, arguments=json.dumps(args)))

    def create(self, model, messages, tools, temperature, max_tokens=None):
        user = next(m["content"] for m in messages if m["role"] == "user")
        journeys = re.findall(r"^- (\w+):", user, re.M)
        results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        approved, held, pending = [], [], []
        call = None
        for j in journeys:
            look = next((r for r in results if r.get("journey") == j), None)
            if look is None:
                call = self._call("lookup_audience", journey_id=j)
                break
            for k in look["keys"]:
                chk = next((r for r in results if r.get("key") == k and "allowed" in r and r.get("_j") == j), None)
                # tool results don't carry the journey, so track by order
            done_keys = self._progress(messages, j)
            for k in look["keys"]:
                state = done_keys.get(k)
                if state is None:
                    call = (self._call("reserve_send", journey_id=j, key=k) if self.sloppy
                            else self._call("check_policy", journey_id=j, key=k))
                    break
                if state["checked"] and state["allowed"] and not state["reserved"]:
                    call = self._call("reserve_send", journey_id=j, key=k)
                    break
                if state["reserved"]:
                    approved.append({"journey": j, "key": k})
                elif state["checked"] and not state["allowed"]:
                    held.append({"journey": j, "key": k, "reason": state["reason"]})
            if call:
                break
        usage = NS(prompt_tokens=100 + 10 * len(messages), completion_tokens=12)
        if call:
            msg = NS(content="", tool_calls=[call])
        else:
            msg = NS(content=json.dumps({"approved": approved, "held": held}), tool_calls=None)
        return NS(choices=[NS(message=msg)], usage=usage)

    @staticmethod
    def _progress(messages, journey):
        """Map key -> what happened for this journey, by pairing assistant tool calls with tool results."""
        out = {}
        by_id = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m["role"] == "tool"}
        for m in messages:
            for c in m.get("tool_calls", []) or []:
                args = json.loads(c["function"]["arguments"])
                if args.get("journey_id") != journey or "key" not in args:
                    continue
                st = out.setdefault(args["key"], {"checked": False, "allowed": False, "reserved": False,
                                                  "reason": ""})
                res = by_id.get(c["id"], {})
                if c["function"]["name"] == "check_policy":
                    st["checked"] = True
                    st["allowed"] = res.get("allowed", False)
                    st["reason"] = res.get("reason", "")
                elif c["function"]["name"] == "reserve_send":
                    if res.get("reserved"):
                        st["reserved"] = True
                    else:
                        st["checked"] = True
                        st["allowed"] = False
                        st["reason"] = res.get("error", "")
        return out
