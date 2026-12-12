import json
import os
import subprocess
from typing import Any, Dict, List


def run_xurl(cmd: List[str], verbose_if_failed: bool = False) -> Dict[str, Any]:
    """
    Run `xurl` and return its JSON stdout as a Python dict.
    Currently extremely simple without any retry logic.
    """
    auth = os.getenv("WSDM_X_AUTH")
    if auth:
        if auth not in {"oauth1", "oauth2"}:
            raise ValueError("WSDM_X_AUTH must be oauth1 or oauth2.")
        cmd = [cmd[0], "--auth", auth, *cmd[1:]]
    try:
        completed = subprocess.run(cmd, check=True, encoding="utf-8", capture_output=True, timeout=45)
    except subprocess.CalledProcessError as exc:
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
