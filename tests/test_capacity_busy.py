"""Numes' free route answers 429 "provider capacity is exhausted" when its upstream is full. It clears within seconds, so it is
retried on the same model; an empty reply (a reasoning model that spent its allowance thinking) falls to the next source."""
from test_bot_check import MESSAGES, make
from harness import load_backend

BUSY = 'Error code: 429 - {"error":{"code":429,"message":"provider capacity is exhausted","metadata":{"error_type":"provider_overloaded"}}}'
LLM = [("numes", "k", "a"), ("hms", "k", "b")]


def test_capacity_exhausted_is_retried_on_the_same_model():
    mod = load_backend("new")

    def behaviour(provider, model, n):
        if n == 1:
            raise RuntimeError(BUSY)
        return "numes answered"
    attempts = make(mod, behaviour)
    assert mod.complete(LLM, MESSAGES, "u") == "numes answered"
    assert attempts == ["numes/a", "numes/a"]


def test_capacity_that_never_clears_falls_to_the_next_source():
    mod = load_backend("new")

    def behaviour(provider, model, n):
        if provider == "numes":
            raise RuntimeError(BUSY)
        return "hms answered"
    attempts = make(mod, behaviour)
    assert mod.complete(LLM, MESSAGES, "u") == "hms answered"
    assert attempts == ["numes/a", "numes/a", "numes/a", "hms/b"]


def test_an_empty_reply_falls_to_the_next_source():
    mod = load_backend("new")
    attempts = make(mod, lambda p, m, n: None if p == "numes" else "hms answered")
    assert mod.complete(LLM, MESSAGES, "u") == "hms answered"
    assert attempts == ["numes/a", "hms/b"]
