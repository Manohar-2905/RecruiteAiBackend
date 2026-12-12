import logging
import time

import httpx
from pydantic import BaseModel, ValidationError

from app.config import settings
from app.errors import AppError

logger = logging.getLogger("recruitai.provider")


def provider_schema(schema):
    """Keep provider grammar small; enforce all original bounds with Pydantic after generation."""
    bounds = {"maxLength", "minLength", "maxItems", "minItems", "minimum", "maximum", "pattern", "format"}

    def compact(value):
        if isinstance(value, dict):
            return {key: compact(item) for key, item in value.items() if key not in bounds}
        if isinstance(value, list):
            return [compact(item) for item in value]
        return value

    return compact(schema.model_json_schema())


def recoverable(exc):
    from openai import APIConnectionError, APITimeoutError

    if isinstance(
        exc, (TimeoutError, httpx.TimeoutException, httpx.TransportError, APIConnectionError, APITimeoutError)
    ):
        return True
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    return isinstance(status, int) and (status in {408, 429} or 500 <= status <= 599)


def model_for(provider):
    cfg = settings()
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            api_key=cfg.openai_api_key, model=cfg.openai_model, timeout=cfg.provider_timeout, max_retries=0
        )
    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        api_key=cfg.google_api_key, model=cfg.google_model, timeout=cfg.provider_timeout, max_retries=0
    )


def structured[T: BaseModel](schema: type[T], messages, factory=model_for) -> T:
    cfg = settings()
    attempts: list[str] = []
    configured = {
        "openai": bool(cfg.openai_api_key and cfg.openai_model),
        "google": bool(cfg.google_api_key and cfg.google_model),
    }
    primary = cfg.ai_primary_provider
    secondary = "google" if primary == "openai" else "openai"
    if configured[primary]:
        attempts.extend([primary, primary])
    if configured[secondary]:
        attempts.append(secondary)
    if not attempts:
        raise AppError(
            503, "ai_unconfigured", "Configure an OpenAI or Gemini key and model to enable the assistant"
        )
    from langsmith import tracing_context

    last_non_recoverable = False
    for provider in attempts:
        started = time.monotonic()
        outcome = "failed"
        try:
            # Explicitly disable environmental tracing: prompts/completions may contain private candidate data.
            with tracing_context(enabled=False):
                llm = factory(provider)
                structured_llm = (
                    llm.with_structured_output(schema, method="json_schema")
                    if provider == "openai"
                    else llm.with_structured_output(provider_schema(schema))
                )
                result = structured_llm.invoke(messages, config={"callbacks": []})
            if result is None:
                raise AppError(422, "model_refusal", "The model did not return a permitted response")
            parsed = schema.model_validate(result)
            outcome = "ok"
            return parsed
        except (ValidationError, AppError):
            raise AppError(
                422, "model_output_invalid", "The model did not return a valid structured answer"
            ) from None
        except Exception as exc:
            last_non_recoverable = not recoverable(exc)
            if last_non_recoverable:
                raise AppError(
                    503,
                    "provider_rejected",
                    "The provider rejected the request; check configuration or revise the question",
                ) from None
        finally:
            logger.info(
                "provider=%s model=%s duration_ms=%d result=%s",
                provider,
                cfg.openai_model if provider == "openai" else cfg.google_model,
                int((time.monotonic() - started) * 1000),
                outcome,
            )
    if last_non_recoverable:
        raise AppError(
            503,
            "provider_rejected",
            "The provider rejected the request; check configuration or revise the question",
        )
    raise AppError(503, "providers_unavailable", "AI providers are temporarily unavailable; please try again")
