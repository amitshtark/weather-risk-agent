"""Pydantic models. These are the JSON-schema contracts between the LLM, the code and the UI."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app import config

HubId = Literal[tuple(h["id"] for h in config.hubs())]  # type: ignore[valid-type]
Hazard = Literal["winter", "hurricane", "flood", "severe_storm"]
HazardOrOverall = Literal["overall", "winter", "hurricane", "flood", "severe_storm"]
Region = Literal["all", "midwest", "south", "west"]


# --- LLM -> code: final answer (structured output) ---------------------------

class AgentAnswer(BaseModel):
    """The only shape the LLM may use for its final answer."""
    answer: str = Field(description="Answer for the analyst, in the user's language. Use only numbers from tool results.")
    hubs_referenced: list[HubId] = Field(default_factory=list, description="hub_ids discussed in the answer")
    key_points: list[str] = Field(default_factory=list, max_length=6, description="Short reasoning bullets")
    assumptions: list[str] = Field(default_factory=list, max_length=6, description="Assumptions and definitions used")
    confidence: Literal["high", "medium", "low"]
    confidence_reason: str = Field(description="Why this confidence level (data quality, coverage, model limits)")
    out_of_scope: bool = Field(description="True if the question is outside hubs/weather risk scope")
    follow_up_suggestions: list[str] = Field(default_factory=list, max_length=3)


# --- API: UI <-> backend -----------------------------------------------------

class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None


class ToolCall(BaseModel):
    name: str
    args: dict[str, Any]
    ok: bool
    duration_ms: int
    result: Any = None
    error: str | None = None


class ChatResponse(BaseModel):
    session_id: str
    answer: AgentAnswer
    tool_trace: list[ToolCall]
    model_used: str | None
    degraded: bool = Field(description="True if the LLM was unavailable and a deterministic summary was returned")
    warnings: list[str] = Field(default_factory=list)
