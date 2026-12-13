"""Agent turn: tool-calling loop, structured final answer, validation, model fallback, degraded mode.

Each turn runs entirely on one model. If any step fails, the whole turn restarts on the next model,
so model-specific state (e.g. Gemini thought signatures) never crosses models. Conversation memory is
stored as plain text (question + final answer), which any model can read.
"""
from __future__ import annotations

import json
import logging
import uuid

from google.genai import errors, types
from pydantic import ValidationError

from app import config
from app.agent import fallback, llm, prompts, tools
from app.data import cache
from app.schemas import AgentAnswer, ChatResponse, ToolCall

log = logging.getLogger(__name__)
ANSWER_SCHEMA = AgentAnswer.model_json_schema()


class TurnFailed(RuntimeError):
    pass


def _history_contents(session_id: str) -> list[types.Content]:
    contents = []
    for m in cache.session_history(session_id):
        role = "user" if m["role"] == "user" else "model"
        contents.append(types.Content(role=role, parts=[types.Part.from_text(text=m["content"])]))
    return contents


def _hubs_in(trace: list[ToolCall]) -> set[str]:
    """Every hub_id that appears anywhere in successful tool results or arguments."""
    blob = json.dumps([(c.args, c.result) for c in trace if c.ok])
    return {h["id"] for h in config.hubs() if f'"{h["id"]}"' in blob}


def _generate(model: str, contents: list, cfg: types.GenerateContentConfig):
    try:
        return llm.client().models.generate_content(model=model, contents=contents, config=cfg)
    except errors.APIError as exc:
        detail = (exc.message or "")[:160]
        raise TurnFailed(f"{model}: API error {exc.code} {exc.status or ''} {detail}".strip()) from exc
    except Exception as exc:  # network errors, timeouts, SDK bugs: fail this model, try the next
        raise TurnFailed(f"{model}: {type(exc).__name__}: {str(exc)[:160]}") from exc


def _run_with_model(model: str, history: list, message: str) -> tuple[AgentAnswer, list[ToolCall], list[str]]:
    system = prompts.system_prompt()
    contents = history + [types.Content(role="user", parts=[types.Part.from_text(text=message)])]
    trace: list[ToolCall] = []
    warnings: list[str] = []
    tool_cfg = llm.tool_config(system, tools.declarations())

    # 1) tool loop: the model picks tools + args, the code runs them
    for _ in range(config.llm()["max_tool_rounds"]):
        resp = _generate(model, contents, tool_cfg)
        if not resp.candidates or not resp.candidates[0].content:
            raise TurnFailed(f"{model}: empty response")
        contents.append(resp.candidates[0].content)  # keep model parts as-is (thought signatures)
        calls = resp.function_calls or []
        if not calls:
            break
        parts = []
        for fc in calls:
            call = tools.execute(fc.name, dict(fc.args or {}))
            trace.append(call)
            payload = {"result": call.result} if call.ok else {"error": call.error}
            parts.append(types.Part.from_function_response(name=fc.name, response=payload))
        contents.append(types.Content(role="user", parts=parts))
    else:
        warnings.append("Tool-call limit reached; answer is based on the tools called so far.")

    # 2) structured final answer, validated against the JSON schema and the tool results
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=prompts.FINAL_INSTRUCTION)]))
    answer_cfg = llm.answer_config(system, ANSWER_SCHEMA)
    for attempt in range(2):
        resp = _generate(model, contents, answer_cfg)
        text = resp.text or ""
        try:
            answer = AgentAnswer.model_validate_json(text)
        except ValidationError as exc:
            if attempt == 1:
                raise TurnFailed(f"{model}: final answer failed schema validation twice") from exc
            contents += [types.Content(role="model", parts=[types.Part.from_text(text=text)]),
                         types.Content(role="user", parts=[types.Part.from_text(
                             text=f"That JSON is invalid: {exc.errors()[:3]}. Return corrected JSON only.")])]
            continue
        ungrounded = set(answer.hubs_referenced) - _hubs_in(trace)
        if ungrounded and not answer.out_of_scope:
            if attempt == 0:
                contents += [types.Content(role="model", parts=[types.Part.from_text(text=text)]),
                             types.Content(role="user", parts=[types.Part.from_text(
                                 text=f"hubs_referenced contains {sorted(ungrounded)} but no tool returned data for "
                                      "them. Call no new tools; fix the answer to use only hubs from tool results.")])]
                continue
            answer.hubs_referenced = [h for h in answer.hubs_referenced if h not in ungrounded]
            warnings.append(f"Removed hubs not backed by tool data: {sorted(ungrounded)}")
        return answer, trace, warnings
    raise TurnFailed(f"{model}: could not produce a valid answer")


def run_turn(message: str, session_id: str | None = None) -> ChatResponse:
    session_id = session_id or uuid.uuid4().hex
    history = _history_contents(session_id)
    warnings: list[str] = []

    try:
        model_list = llm.models()
        llm.client()
    except llm.LLMNotConfigured as exc:
        model_list, warnings = [], [str(exc)]

    for model in model_list:  # layer 2: model fallback
        try:
            answer, trace, w = _run_with_model(model, history, message)
            response = ChatResponse(session_id=session_id, answer=answer, tool_trace=trace,
                                    model_used=model, degraded=False, warnings=warnings + w)
            break
        except TurnFailed as exc:
            log.warning("Turn failed on %s: %s", model, exc)
            warnings.append(f"{exc} -> trying next option")
    else:  # layer 3: degraded mode, no LLM
        reason = warnings[-1] if warnings else "no model available"
        answer, trace = fallback.answer(message, reason)
        response = ChatResponse(session_id=session_id, answer=answer, tool_trace=trace,
                                model_used=None, degraded=True, warnings=warnings)

    cache.append_message(session_id, "user", message)
    cache.append_message(session_id, "assistant", response.answer.answer)
    return response
