import json
import logging
import os
import re
import subprocess
from typing import Any

_LOGGER = logging.getLogger(__name__)


def interrupted_read_reason(error: subprocess.CalledProcessError) -> str | None:
    message = (error.stderr or "").casefold()
    if "tls" in message and "timeout" in message:
        return "a TLS timeout"
    if re.search(r"\beof\b", message):
        return "an interrupted connection"
    if "connection reset" in message or "forcibly closed" in message:
        return "a connection reset"
    if "i/o timeout" in message or "deadline exceeded" in message:
        return "a read timeout"
    return None


def run_xurl(cmd: list[str], verbose_if_failed: bool = False, *, retry_read: bool = False) -> dict[str, Any]:
    """Run xurl and optionally retry a read once after a connection error."""
    options = []
    app = os.getenv("WSDM_X_APP")
    if app:
        options.extend(("--app", app))
    auth = os.getenv("WSDM_X_AUTH")
    if auth:
        if auth not in {"oauth1", "oauth2"}:
            raise ValueError("WSDM_X_AUTH must be oauth1 or oauth2.")
        options.extend(("--auth", auth))
    cmd = [cmd[0], *options, *cmd[1:]]
    while True:
        try:
            completed = subprocess.run(cmd, check=True, encoding="utf-8", capture_output=True, timeout=45)
        except subprocess.CalledProcessError as exc:
            reason = interrupted_read_reason(exc) if retry_read else None
            if reason:
                _LOGGER.warning("Retrying X read %s after %s", cmd[-1].partition("?")[0], reason)
                retry_read = False
                continue
            if verbose_if_failed:
                print(exc.stderr)
                print(f"\n[ xurl failed with exit code {exc.returncode} ]", flush=True)
                if exc.stdout:
                    print("── stdout ──")
                    print(exc.stdout, end="", flush=True)
                if exc.stderr:
                    print("── stderr ──")
                    print(exc.stderr, end="", flush=True)
            raise
        return json.loads(completed.stdout)
