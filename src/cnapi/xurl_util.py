import json
import logging
import os
import subprocess
from typing import Any

_LOGGER = logging.getLogger(__name__)


def run_xurl(cmd: list[str], verbose_if_failed: bool = False, *, retry_tls_read: bool = False) -> dict[str, Any]:
    """Run xurl and optionally retry a read once after a TLS timeout."""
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
            if retry_tls_read and "tls" in message and "timeout" in message:
                _LOGGER.warning("Retrying X read %s after a TLS timeout", cmd[-1].partition("?")[0])
                retry_tls_read = False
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
