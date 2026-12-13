import base64
import json
import os
from typing import Literal

import requests


def _make_request(payload: dict) -> dict:
    """
    Call the xAI Responses API and return the response.
    Currently extremely simple and includes no retry logic.
    """
    responses_url = "https://api.x.ai/v1/responses"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {os.getenv('XAI_API_KEY')}",
    }
    response = requests.post(responses_url, headers=headers, json=payload, timeout=300)
    if response.status_code != 200:
        raise Exception(f"Error making request: {response.status_code} {response.text}")
    return response.json()


def _output_text(data: dict) -> str:
    if data.get("output_text"):
        return data["output_text"]
    return "".join(
        block.get("text", "")
        for item in data.get("output", [])
        if item.get("type") == "message"
        for block in item.get("content", [])
        if block.get("type") == "output_text"
    )


def get_grok_search_json_response(
    prompt: str,
    schema: dict,
    model: str = "grok-4.3",
) -> dict:
    """
    One call that lets Grok search the web and X, and answer with JSON
    matching `schema`.
    """
    payload = {
        "model": model,
        "input": [{"role": "user", "content": prompt}],
        "tools": [
            {"type": "web_search", "enable_image_understanding": True},
            {
                "type": "x_search",
                "enable_image_understanding": True,
                "enable_video_understanding": True,
            },
        ],
        "text": {
            "format": {"type": "json_schema", "name": "note", "schema": schema, "strict": True}
        },
        "store": False,
    }
    return json.loads(_output_text(_make_request(payload)))


def get_grok_verified_json(prompt: str, schema: dict, *, search: bool, search_x: Literal["links", "video"] | None = None,
                           image: tuple[str, bytes] | None = None,
                           require_web_search: bool = False) -> tuple[str, int | None, bool]:
    """Run a verified-writer stage directly on the Grok API team's key."""
    content = [{"type": "input_text", "text": prompt}]
    if search and image:
        mime, data = image
        url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
        content.append({"type": "input_image", "image_url": url})

    payload = {
        "model": os.getenv("WSDM_GROK_MODEL", "grok-4.3"),
        "input": [{"role": "user", "content": content}],
        "max_output_tokens": 1800 if search else 450,
        "text": {"format": {"type": "json_schema", "name": "result", "schema": schema, "strict": True}},
        "store": False,
    }
    if search:
        tools = [{"type": "web_search"}]
        if require_web_search:
            payload["tool_choice"] = "required"
        elif search_x:
            x_tool = {"type": "x_search"}
            if search_x == "video":
                x_tool["enable_video_understanding"] = True
            tools.append(x_tool)
        payload.update(tools=tools, max_turns=8, parallel_tool_calls=False)
    response = _make_request(payload)
    ticks = (response.get("usage") or {}).get("cost_in_usd_ticks")
    searched_web = any(item.get("type") == "web_search_call" for item in response.get("output") or [])
    return _output_text(response), ticks if type(ticks) is int and ticks >= 0 else None, searched_web
