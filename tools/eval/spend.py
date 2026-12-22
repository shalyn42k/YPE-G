"""The guard of a paid run: what each provider call costs, which calls are not taken into the count, the stops."""
from __future__ import annotations

REJECTED_STATUS = {400, 401, 403, 404, 413, 422, 429}      # the provider refused the request: nothing was spent
RETRY_STATUS = {408, 409, 429}     # besides every 5xx and a failure with no status: what the SDK itself would repeat


class RunStop(BaseException):
    """BaseException on purpose: the engine's `except Exception` must not swallow a stop. The repeat so far is kept by `run_eval`."""
    reason = ""

    def __init__(self, reason: str | None = None):
        super().__init__(reason or self.reason)
        self.reason = reason or self.reason


class BudgetExceeded(RunStop):
    reason = "budget"


class SpendUnknown(RunStop):
    """The spend is not known (no price, too many calls not taken into the count, too many refusals)."""


class StopDropped(RunStop):
    reason = "dropped"


def new_spent() -> dict:
    return {"usd": 0.0, "calls": 0, "estimated": False, "unaccounted": 0, "rejected": 0, "stop": None, "max_call": None}


def _num(v) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


class Guard:
    """What the run spends, call by call. It reads only numbers: `usage`, the status of a failure and the kind of provider.

    A call has one of these outcomes: priced (`cost` of the answer, or the tokens at the given prices), not priced
    (a kind of token the answer has and no price for it: stop before the next call), not taken (no `usage`, or a failure
    that may have been billed: estimated at the dearest priced call, counted), refused (4xx that bills nothing: 0, counted).
    """

    def __init__(self, budget: float, spent: dict, prices: dict | None):
        self.budget, self.spent, self.prices = budget, spent, prices or {}

    def before(self) -> None:
        s = self.spent
        if s["stop"]:
            raise SpendUnknown(s["stop"])
        top = s["max_call"]
        if (s["usd"] + top > self.budget) if top is not None else (s["usd"] >= self.budget):
            raise BudgetExceeded()

    def price(self, prov, u: dict) -> tuple[str, float]:
        """-> ("known" | "unpriced" | "empty", usd)."""
        from app.llm.anthropic_native import AnthropicProvider
        from app.llm.openai_compat import OpenAICompatProvider
        cost = u.get("cost")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            return "known", float(cost)
        if isinstance(prov, AnthropicProvider):
            if u.get("input_tokens") is None and u.get("output_tokens") is None:
                return "empty", 0.0
            parts = [(_num(u.get("input_tokens")), "in"), (_num(u.get("cache_read_input_tokens")), "cached"),
                     (_num(u.get("cache_creation_input_tokens")), "cache_write"), (_num(u.get("output_tokens")), "out")]
        elif isinstance(prov, OpenAICompatProvider):
            if u.get("prompt_tokens") is None and u.get("completion_tokens") is None:
                return "empty", 0.0
            prompt = _num(u.get("prompt_tokens"))
            cached = min(_num((u.get("prompt_tokens_details") or {}).get("cached_tokens")), prompt)
            parts = [(prompt - cached, "in"), (cached, "cached"), (_num(u.get("completion_tokens")), "out")]
        else:
            return "empty", 0.0
        usd = 0.0
        for n, kind in parts:
            if n > 0:
                if self.prices.get(kind) is None:
                    return "unpriced", 0.0
                usd += n * self.prices[kind] / 1e6
        return "known_est", usd

    def ok(self, prov, res) -> None:
        s = self.spent
        s["calls"] += 1
        u = res.usage if isinstance(getattr(res, "usage", None), dict) else {}
        state, usd = self.price(prov, u)
        if state == "unpriced":
            s["stop"] = s["stop"] or "no_cost"
        elif state == "empty":
            self.not_taken()
        else:
            s["usd"] += usd
            s["estimated"] = s["estimated"] or state == "known_est"
            s["max_call"] = max(s["max_call"] or 0.0, usd)
            self.thresholds()

    def failed(self, e: BaseException) -> None:
        s = self.spent
        s["calls"] += 1
        status = getattr(e.__cause__, "status_code", None)
        if isinstance(status, int) and not isinstance(status, bool) and status in REJECTED_STATUS:
            s["rejected"] += 1
            self.thresholds()
        else:
            self.not_taken()

    def not_taken(self) -> None:
        """No `usage` or a failure that may have been billed: counted, paid at the dearest priced call so far."""
        s = self.spent
        s["unaccounted"] += 1
        s["estimated"] = True
        est = s["max_call"]
        if est is None and self.prices.get("in") is not None and self.prices.get("out") is not None:
            est = (1000 * self.prices["in"] + 500 * self.prices["out"]) / 1e6
        if est is None:
            s["stop"] = s["stop"] or "no_cost"
        else:
            s["usd"] += est
        self.thresholds()

    def thresholds(self) -> None:
        s = self.spent
        if not s["stop"] and s["unaccounted"] > max(3, 0.05 * s["calls"]):
            s["stop"] = "unaccounted"
        if not s["stop"] and s["rejected"] > max(5, 0.5 * s["calls"]):
            s["stop"] = "rejected"


def _retryable(e: BaseException) -> bool:
    c = e.__cause__
    if c is None:
        return False
    st = getattr(c, "status_code", None)
    return st in RETRY_STATUS or st >= 500 if isinstance(st, int) else True


class Guarded:
    """A provider seen through the guard: every attempt is counted, the SDK's own retry is done here (and counted)."""

    def __init__(self, inner, guard: Guard):
        self._inner, self._guard = inner, guard

    @property
    def supports_tools(self):
        return self._inner.supports_tools

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def chat(self, model, req):
        cfg = getattr(self._inner, "cfg", None)
        retries = int(cfg.get("eval_retries", 0)) if isinstance(cfg, dict) else 0
        for attempt in range(retries + 1):
            self._guard.before()
            try:
                res = await self._inner.chat(model, req)
            except Exception as e:
                self._guard.failed(e)
                if attempt < retries and _retryable(e):
                    continue
                raise
            self._guard.ok(self._inner, res)
            return res


def limit_spend(llm, budget: float, spent: dict, prices: dict | None = None) -> None:
    """Wrap the providers of `llm` (once per object): all calls are seen, not only the first of a repeat or a chain."""
    if getattr(llm, "_eval_guard", None) is not None:
        return
    guard = llm._eval_guard = Guard(budget, spent, prices)
    orig, seen = llm.provider, {}

    def provider(name):
        p = orig(name)
        if isinstance(p, Guarded):
            return p
        return seen.setdefault(id(p), (p, Guarded(p, guard)))[1]       # keeps `p` alive, so its id stays unique
    llm.provider = provider
