"""Gemini client: SDK-level HTTP retry (layer 1). Model fallback (layer 2) lives in loop.py."""
from __future__ import annotations

from functools import lru_cache

from google import genai
from google.genai import types

from app import config


class LLMNotConfigured(RuntimeError):
    pass


@lru_cache
def client() -> genai.Client:
    key = config.env("GEMINI_API_KEY")
    if not key:
        raise LLMNotConfigured("GEMINI_API_KEY is not set (copy .env.example to .env)")
    r = config.llm()["retry"]
    return genai.Client(
        api_key=key,
        http_options=types.HttpOptions(
            api_version=config.llm().get("api_version", "v1beta"),
            retry_options=types.HttpRetryOptions(
                attempts=r["attempts"], initial_delay=r["initial_delay"], max_delay=r["max_delay"],
            )
        ),
    )


def models() -> list[str]:
    return list(config.llm()["models"])


def tool_config(system: str, declarations: list[dict]) -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        system_instruction=system,
        tools=[types.Tool(function_declarations=[types.FunctionDeclaration(**d) for d in declarations])],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )


def answer_config(system: str, schema: dict) -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json",
        response_json_schema=schema,
    )
