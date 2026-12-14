"""Run the verified writer's research and editing stages through Astra."""

import base64
import os
import re
import time

import requests

from note_writer.llm_util import _output_text

ASTRA_MODEL = "gpt-6.3-astra"
ASTRA_ATTEMPT_RESERVE_TICKS = 20_000_000_000
_RESPONSE_URL = "https://api.openai.com/v1/responses"
_INPUT_TOKEN_TICKS = 200_000  # $20 per million, including the higher short-lived cache write rate.
_OUTPUT_TOKEN_TICKS = 600_000  # $60 per million at the long-context rate.
_WEB_CALL_TICKS = 100_000_000  # $0.01 per call.
_WEB_CALL_LIMIT = 2
_WEB_ESTIMATE_TOKENS = 12_000


def astra_organization() -> str:
    org = os.getenv("OPENAI_ORG_ID", "").strip()
    if not re.fullmatch(r"org-[A-Za-z0-9_-]+", org):
        raise ValueError("Set OPENAI_ORG_ID to the organization that received the API grant.")
    return org


class AstraRequestError(RuntimeError):
    """A safe operational category, without any request or response body."""

    def __init__(self, stage: str, reason: str):
        self.category = f"astra_{stage}_{reason}"
        super().__init__(self.category)


def _request(url: str, payload: dict, *, session: requests.Session) -> dict:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required for the Astra writer.")
    headers = {"Authorization": f"Bearer {api_key}", "OpenAI-Organization": astra_organization()}
    stage = "count" if url == f"{_RESPONSE_URL}/input_tokens" else "generate"
    # Only retry the read-only estimate. Leave time for a broken connection to recover.
    delays = (0, 2, 8) if stage == "count" else (0,)
    for attempt, delay in enumerate(delays):
        if delay:
            time.sleep(delay)
        retryable = attempt + 1 < len(delays)
        try:
            response = session.post(url, json=payload, headers=headers,
                                    timeout=(25, 30 if stage == "count" else 180), allow_redirects=False)
        except (requests.Timeout, requests.ConnectionError) as exc:
            if retryable:
                continue
            raise AstraRequestError(stage, type(exc).__name__) from None
        if response.status_code == 200:
            return response.json()
        if retryable and response.status_code in (502, 503, 504):
            continue
        raise AstraRequestError(stage, f"http_{response.status_code}")
    raise AstraRequestError(stage, "unavailable")


def _token_count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("OpenAI usage did not contain a token count.")
    return value


class AstraResearch:
    """Apply a per-post planning allowance and track a conservative usage estimate."""

    def __init__(self) -> None:
        self.spent_ticks = 0

    def run(self, prompt: str, schema: dict, *, search: bool, require_web_search: bool = False,
            image: tuple[str, bytes] | None = None) -> tuple[str, int, bool]:
        content = [{"type": "input_text", "text": prompt}]
        if search and image:
            mime, data = image
            image_url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
            content.append({"type": "input_image", "image_url": image_url})
        inputs = {
            "model": ASTRA_MODEL,
            "input": [{"role": "user", "content": content}],
            "text": {"format": {"type": "json_schema", "name": "note_stage", "schema": schema, "strict": True}},
        }
        if search:
            inputs["tools"] = [{"type": "web_search", "search_context_size": "low"}]
        # Keep the connection between counting and generation within one stage.
        with requests.Session() as session:
            counted = _request(f"{_RESPONSE_URL}/input_tokens", inputs, session=session)
            input_tokens = _token_count(counted.get("input_tokens"))
            output_limit = 2200 if search else 850
            estimate = input_tokens * _INPUT_TOKEN_TICKS + output_limit * _OUTPUT_TOKEN_TICKS
            if search:
                estimate += (_WEB_ESTIMATE_TOKENS * _INPUT_TOKEN_TICKS + _WEB_CALL_LIMIT * _WEB_CALL_TICKS)
            if self.spent_ticks + estimate > ASTRA_ATTEMPT_RESERVE_TICKS:
                raise RuntimeError("The remaining Astra allowance is too small for this research stage.")

            payload = inputs | {
                "reasoning": {"effort": "medium" if search else "low"},
                "max_output_tokens": output_limit,
                "store": False,
                "service_tier": "default",
            }
            if search:
                payload.update(max_tool_calls=_WEB_CALL_LIMIT, parallel_tool_calls=False)
                if require_web_search:
                    payload["tool_choice"] = "required"
            self.spent_ticks += estimate
            response = _request(_RESPONSE_URL, payload, session=session)
        if not re.fullmatch(r"gpt-6\.3-astra(?:-\d{4}-\d{2}-\d{2})?", response.get("model") or ""):
            raise RuntimeError("OpenAI returned an unrecognized model for the Astra writer.")
        usage = response.get("usage") or {}
        input_tokens = _token_count(usage.get("input_tokens"))
        output_tokens = _token_count(usage.get("output_tokens"))
        web_calls = sum(item.get("type") == "web_search_call" for item in response.get("output") or [])
        ticks = input_tokens * _INPUT_TOKEN_TICKS + output_tokens * _OUTPUT_TOKEN_TICKS + web_calls * _WEB_CALL_TICKS
        self.spent_ticks += ticks - estimate
        if response.get("status") != "completed" or self.spent_ticks > ASTRA_ATTEMPT_RESERVE_TICKS:
            raise RuntimeError("Astra stopped before completing the current stage within its allowance.")
        return _output_text(response), ticks, bool(web_calls)
