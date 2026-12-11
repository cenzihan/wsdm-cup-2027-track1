"""Run the authenticated Cursor Agent with public search and fetch permissions."""

import base64
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from note_writer.public_urls import returns_http_200


def cursor_command() -> list[str]:
    agent = os.environ.get("CURSOR_AGENT_PATH") or shutil.which("cursor-agent") or shutil.which("agent")
    if not agent or not Path(agent).is_file():
        raise RuntimeError("Install and sign in to Cursor Agent or set CURSOR_AGENT_PATH.")
    path = Path(agent).resolve()
    node, entrypoint = path.with_name("node.exe"), path.with_name("index.js")
    if node.is_file() and entrypoint.is_file():
        return [str(node), str(entrypoint), "acp"]
    return [str(path), "acp"]


def _read_lines(source, messages):
    try:
        for line in source:
            messages.put(line)
    finally:
        messages.put(None)


def _permission(request: dict) -> dict:
    tool = request["toolCall"]
    title = tool.get("title", "")
    kind = tool.get("kind")
    if kind == "fetch" and title.startswith("Fetch "):
        allowed = returns_http_200(title.removeprefix("Fetch "))
    else:
        allowed = kind == "search" and title.lower().startswith("web search:")
    preferred = "allow_once" if allowed else "reject_once"
    for option in request["options"]:
        if option["kind"] == preferred:
            return {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}
    return {"outcome": {"outcome": "cancelled"}}


def _run_prompt(process, cwd: str, prompt: str, *, allow_research: bool,
                image: tuple[str, bytes] | None = None) -> tuple[str, set[str]]:
    messages = queue.Queue()
    threading.Thread(target=_read_lines, args=(process.stdout, messages), daemon=True).start()
    timeout = 240 if allow_research else 120
    deadline = time.monotonic() + timeout
    chunks = []
    fetches = {}

    def send(**message):
        process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        process.stdin.flush()

    def request(request_id, method, **params):
        send(id=request_id, method=method, params=params)
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                line = messages.get(timeout=remaining)
            except queue.Empty:
                break
            if line is None:
                raise RuntimeError("Cursor Agent ended the session. Check the local Cursor sign-in.")
            message = json.loads(line)
            incoming_method = message.get("method")
            if incoming_method and "id" in message:
                if incoming_method == "session/request_permission":
                    outcome = _permission(message["params"]) if allow_research else {"outcome": {"outcome": "cancelled"}}
                    send(id=message["id"], result=outcome)
                else:
                    send(id=message["id"], error={"code": -32601, "message": "Unsupported client method"})
            elif incoming_method == "session/update":
                update = message["params"]["update"]
                if update["sessionUpdate"] == "agent_message_chunk":
                    chunks.append(update["content"].get("text", ""))
                elif update["sessionUpdate"] in ("tool_call", "tool_call_update"):
                    state = fetches.setdefault(update["toolCallId"], {})
                    state.update(update)
            elif message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(f"Cursor Agent {method} failed: {message['error'].get('message', 'unknown error')}")
                return message["result"]
        raise TimeoutError(f"Cursor Agent did not finish within {timeout} seconds.")

    init = request(1, "initialize", protocolVersion=1, clientCapabilities={})
    session = {"sessionId": request(2, "session/new", cwd=cwd, mcpServers=[])["sessionId"]}
    request(3, "session/set_config_option", **session, configId="mode", value="ask")
    request(4, "session/set_config_option", **session, configId="model", value=os.getenv("CURSOR_AGENT_MODEL", "default[]"))
    content = [{"type": "text", "text": prompt}]
    capabilities = init.get("agentCapabilities", {}).get("promptCapabilities", {})
    if allow_research and image and capabilities.get("image"):
        mime_type, data = image
        content.append({"type": "image", "mimeType": mime_type, "data": base64.b64encode(data).decode("ascii")})
    result = request(5, "session/prompt", **session, prompt=content)
    if result.get("stopReason") != "end_turn":
        raise RuntimeError(f"Cursor Agent stopped: {result.get('stopReason')}")
    fetched_urls = set()
    for state in fetches.values():
        value = state.get("rawInput") or {}
        raw_output = state.get("rawOutput") or {}
        url = value.get("url") if isinstance(value, dict) else None
        if url and state.get("status") == "completed" and isinstance(raw_output, dict) and raw_output.get("success") is True:
            fetched_urls.add(url)
    return "".join(chunks), fetched_urls


def _child_environment() -> dict[str, str]:
    return {
        name: value for name, value in os.environ.items()
        if not name.upper().startswith(("XAI_", "X_API_", "X_ACCESS_", "CURSOR_API_KEY", "CURSOR_AUTH_TOKEN"))
    }


def _run_named_draft(prompt: str, model: str) -> str:
    with tempfile.TemporaryDirectory(prefix="note-writer-draft-") as cwd:
        config = Path(cwd, ".cursor")
        config.mkdir()
        (config / "cli.json").write_text(json.dumps({"permissions": {
            "allow": [], "deny": ["Read(**)", "Write(**)", "Shell(*)", "WebFetch(*)", "Mcp(*:*)"],
        }}), encoding="utf-8")
        process = subprocess.run(
            [*cursor_command()[:-1], "--trust", "--mode", "ask", "--model", model,
             "--print", "--output-format", "stream-json", prompt], cwd=cwd,
            env=_child_environment(), capture_output=True, encoding="utf-8", errors="replace", timeout=120,
        )
    if process.returncode:
        raise RuntimeError(f"Cursor drafting model {model} was unavailable or exceeded its allowance.")
    events = [json.loads(line) for line in process.stdout.splitlines() if line.startswith("{")]
    if any(event.get("type") == "tool_call" for event in events):
        raise RuntimeError("The drafting session attempted to use a tool.")
    result = next((event for event in reversed(events) if event.get("type") == "result"), None)
    if result is None or result.get("is_error") or not isinstance(result.get("result"), str):
        raise RuntimeError(f"Cursor drafting model {model} did not return a result.")
    return result["result"]


def run_cursor_prompt(prompt: str, *, allow_research: bool,
                      image: tuple[str, bytes] | None = None) -> tuple[str, set[str]]:
    draft_model = os.getenv("CURSOR_DRAFT_MODEL")
    if draft_model and not allow_research:
        return _run_named_draft(prompt, draft_model), set()
    with tempfile.TemporaryDirectory(prefix="note-writer-cursor-") as cwd:
        with subprocess.Popen(cursor_command(), cwd=cwd, env=_child_environment(), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace") as process:
            try:
                return _run_prompt(process, cwd, prompt, allow_research=allow_research, image=image)
            finally:
                if process.poll() is None:
                    process.terminate()
