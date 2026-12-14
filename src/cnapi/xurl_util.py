import json
import logging
import os
import re
import subprocess
from typing import Any

_LOGGER = logging.getLogger(__name__)


def run_xurl(cmd: list[str], verbose_if_failed: bool = False, *, retry_read: bool = False) -> dict[str, Any]:
    """Run xurl and optionally retry a read once after a connection error."""
    auth = os.getenv("WSDM_X_AUTH")
    if auth:
        if auth not in {"oauth1", "oauth2"}:
            raise ValueError("WSDM_X_AUTH must be oauth1 or oauth2.")
        cmd = [cmd[0], "--auth", auth, *cmd[1:]]
    while True:
        try:
            completed = subprocess.run(cmd, check=True, encoding="utf-8", capture_output=True, timeout=45)
        except subprocess.CalledProcessError as exc:
            message = (exc.stderr or "").casefold()
            tls_timeout = "tls" in message and "timeout" in message
            eof = re.search(r"\beof\b", message) is not None
            if retry_read and (tls_timeout or eof):
                reason = "a TLS timeout" if tls_timeout else "an interrupted connection"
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
