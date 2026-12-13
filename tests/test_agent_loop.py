"""Agent loop failure paths, with a scripted fake Gemini client (offline, deterministic).

Covers: model fallback on API/network errors, invalid JSON re-ask, hallucinated hubs,
tool-call limit, missing API key, and that memory is saved even in degraded mode.
"""
import json
from types import SimpleNamespace

import pytest
from google.genai import errors, types

from app import config
from app.agent import llm, loop
from app.schemas import ToolCall


# --- fakes ------------------------------------------------------------------------

def tool_call_resp(name, args):
    fc = types.FunctionCall(name=name, args=args)
    content = types.Content(role="model", parts=[types.Part(function_call=fc)])
    return SimpleNamespace(candidates=[SimpleNamespace(content=content)], function_calls=[fc], text=None)


def text_resp(text):
    content = types.Content(role="model", parts=[types.Part.from_text(text=text)])
    return SimpleNamespace(candidates=[SimpleNamespace(content=content)], function_calls=None, text=text)


def answer_json(**over):
    a = {"answer": "Houston scores 73.2.", "hubs_referenced": ["houston"], "key_points": [], "assumptions": [],
         "confidence": "high", "confidence_reason": "tool data", "out_of_scope": False, "follow_up_suggestions": []}
    a.update(over)
    return json.dumps(a)


class FakeModels:
    """Scripted responses per model; an Exception in the script is raised instead of returned."""

    def __init__(self, scripts):
        self.scripts = {m: list(s) for m, s in scripts.items()}
        self.calls = []

    def generate_content(self, model, contents, config):
        self.calls.append(model)
        item = self.scripts[model].pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(loop.tools, "execute", lambda name, args: ToolCall(
        name=name, args=args, ok=True, duration_ms=1, result={"hub_id": args.get("hub_id", "houston"), "overall": 73.2}))

    def install(scripts):
        models = FakeModels(scripts)
        monkeypatch.setattr(llm, "models", lambda: list(scripts))
        monkeypatch.setattr(llm, "client", lambda: SimpleNamespace(models=models))
        return models
    return install


def api_error(code, status):
    return errors.APIError(code, {"error": {"code": code, "status": status, "message": status}})


# --- tests ------------------------------------------------------------------------

def test_happy_path_tool_then_structured_answer(fake):
    m = fake({"a": [tool_call_resp("explain_hub_score", {"hub_id": "houston"}), text_resp("done"), text_resp(answer_json())]})
    r = loop.run_turn("Why is Houston risky?")
    assert r.model_used == "a" and not r.degraded
    assert [c.name for c in r.tool_trace] == ["explain_hub_score"]
    assert m.calls == ["a", "a", "a"]  # tool round, no-more-tools round, final JSON


def test_fallback_to_next_model_on_503(fake):
    fake({"a": [api_error(503, "UNAVAILABLE")],
          "b": [tool_call_resp("explain_hub_score", {"hub_id": "houston"}), text_resp("ok"), text_resp(answer_json())]})
    r = loop.run_turn("Why is Houston risky?")
    assert r.model_used == "b" and not r.degraded
    assert any("503" in w for w in r.warnings)


def test_network_error_also_falls_back(fake):
    fake({"a": [ConnectionError("dns failure")],
          "b": [tool_call_resp("explain_hub_score", {"hub_id": "houston"}), text_resp("ok"), text_resp(answer_json())]})
    assert loop.run_turn("Why is Houston risky?").model_used == "b"


def test_all_models_fail_gives_degraded_answer_and_saves_memory(fake, monkeypatch):
    fake({"a": [api_error(429, "RESOURCE_EXHAUSTED")], "b": [api_error(404, "NOT_FOUND")]})
    monkeypatch.setattr(loop.fallback, "answer", lambda msg, reason: (
        loop.AgentAnswer.model_validate_json(answer_json(answer="deterministic")), []))
    r = loop.run_turn("Why is Houston risky?", "s1")
    assert r.degraded and r.model_used is None and len(r.warnings) == 2
    assert [m["role"] for m in loop.cache.session_history("s1")] == ["user", "assistant"]


def test_invalid_json_is_reasked_once(fake):
    m = fake({"a": [tool_call_resp("explain_hub_score", {"hub_id": "houston"}), text_resp("ok"),
                    text_resp("{not json"), text_resp(answer_json())]})
    r = loop.run_turn("Why is Houston risky?")
    assert not r.degraded and len(m.calls) == 4


def test_invalid_json_twice_falls_back_to_next_model(fake):
    fake({"a": [text_resp("no tools needed"), text_resp("{bad"), text_resp("{still bad")],
          "b": [text_resp("ok"), text_resp(answer_json(hubs_referenced=[], out_of_scope=True))]})
    assert loop.run_turn("hello").model_used == "b"


def test_hallucinated_hub_is_reasked_then_stripped(fake):
    # tools only returned houston data, but the model keeps citing miami
    bad = answer_json(hubs_referenced=["houston", "miami"])
    fake({"a": [tool_call_resp("explain_hub_score", {"hub_id": "houston"}), text_resp("ok"),
                text_resp(bad), text_resp(bad)]})
    r = loop.run_turn("Why is Houston risky?")
    assert r.answer.hubs_referenced == ["houston"]
    assert any("miami" in w for w in r.warnings)


def test_hallucinated_hub_fixed_after_reask(fake):
    fake({"a": [tool_call_resp("explain_hub_score", {"hub_id": "houston"}), text_resp("ok"),
                text_resp(answer_json(hubs_referenced=["miami"])), text_resp(answer_json())]})
    r = loop.run_turn("Why is Houston risky?")
    assert r.answer.hubs_referenced == ["houston"] and not r.warnings


def test_hub_outside_schema_enum_is_rejected(fake):
    """A hub we don't have (e.g. 'boston') fails schema validation, not just grounding."""
    fake({"a": [text_resp("ok"), text_resp(answer_json(hubs_referenced=["boston"])),
                text_resp(answer_json(hubs_referenced=["boston"]))],
          "b": [text_resp("ok"), text_resp(answer_json(hubs_referenced=[], out_of_scope=True))]})
    r = loop.run_turn("How risky is Boston?")
    assert r.model_used == "b" and r.answer.out_of_scope


def test_tool_call_limit_stops_loop_with_warning(fake, monkeypatch):
    monkeypatch.setitem(config.llm(), "max_tool_rounds", 2)
    loopy = tool_call_resp("rank_hubs", {})
    fake({"a": [loopy, loopy, text_resp(answer_json())]})
    r = loop.run_turn("Rank everything forever")
    assert len(r.tool_trace) == 2 and any("limit" in w for w in r.warnings)


def test_empty_candidate_fails_model(fake):
    empty = SimpleNamespace(candidates=[], function_calls=None, text=None)
    fake({"a": [empty], "b": [text_resp("ok"), text_resp(answer_json(hubs_referenced=[], out_of_scope=True))]})
    assert loop.run_turn("hi").model_used == "b"


def test_missing_api_key_goes_straight_to_degraded(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    llm.client.cache_clear()
    monkeypatch.setattr(config, "env", lambda name, default=None: default)
    monkeypatch.setattr(loop.fallback, "answer", lambda msg, reason: (
        loop.AgentAnswer.model_validate_json(answer_json(answer=reason)), []))
    r = loop.run_turn("Why is Houston risky?")
    llm.client.cache_clear()
    assert r.degraded and "GEMINI_API_KEY" in r.warnings[0]


def test_followup_history_is_passed_to_model(fake):
    m = fake({"a": [text_resp("x"), text_resp(answer_json(hubs_referenced=[], out_of_scope=True)),
                    text_resp("y"), text_resp(answer_json(hubs_referenced=[], out_of_scope=True))]})
    loop.run_turn("first question", "s2")
    seen = {}
    orig = m.generate_content

    def spy(model, contents, config):
        seen.setdefault("n", len(contents))
        return orig(model, contents, config)
    m.generate_content = spy
    loop.run_turn("follow up", "s2")
    assert seen["n"] == 3  # previous user msg + previous answer + new question
