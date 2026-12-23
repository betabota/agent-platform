"""Network-less sandbox for A3/A5/A6/A8 computations (§11.3)."""
from __future__ import annotations

import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from functools import lru_cache

from ..config import get_settings
from ..errors import AgentError, PolicyViolation


@dataclass
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    network_isolated: bool
    timed_out: bool


@lru_cache
def network_isolation_available() -> bool:
    if not shutil.which("unshare"):
        return False
    r = subprocess.run(["unshare", "-rn", "true"], capture_output=True)
    return r.returncode == 0


def _limits(mem_mb: int, cpu_s: int):
    def apply():
        resource.setrlimit(resource.RLIMIT_AS, (mem_mb * 1024 * 1024, mem_mb * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
        resource.setrlimit(resource.RLIMIT_FSIZE, (10 * 1024 * 1024, 10 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        os.setsid()
    return apply


def run_python(code: str, input_data: dict | None = None, *, timeout_s: int | None = None) -> SandboxResult:
    cfg = get_settings()
    timeout_s = timeout_s or cfg.sandbox_timeout_s
    isolated = network_isolation_available()
    if not isolated and not cfg.sandbox_allow_unisolated:
        raise PolicyViolation("isolation réseau indisponible : bac à sable refusé", code="sandbox_unisolated")
    with tempfile.TemporaryDirectory(prefix="ap-sbx-") as tmp:
        script = os.path.join(tmp, "main.py")
        with open(script, "w") as f:
            f.write(code)
        cmd = [sys.executable, "-I", script]
        if isolated:
            cmd = ["unshare", "-rn", *cmd]
        try:
            r = subprocess.run(cmd, input=json.dumps(input_data or {}), capture_output=True, text=True, cwd=tmp,
                               timeout=timeout_s, env={"PATH": "/usr/bin:/bin", "HOME": tmp, "LANG": "C.UTF-8"},
                               preexec_fn=_limits(cfg.sandbox_memory_mb, timeout_s))
        except subprocess.TimeoutExpired as e:
            return SandboxResult(-9, (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""),
                                 "timeout", isolated, True)
        return SandboxResult(r.returncode, r.stdout[-200_000:], r.stderr[-20_000:], isolated, False)


def run_json(code: str, input_data: dict | None = None, **kw) -> dict:
    res = run_python(code, input_data, **kw)
    if res.timed_out:
        raise AgentError("timeout", "sandbox_timeout", "calcul interrompu (délai)")
    if res.exit_code != 0:
        raise AgentError("validation", "sandbox_error", res.stderr.strip()[-500:] or "échec du calcul")
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError as e:
        raise AgentError("validation", "sandbox_bad_output", "sortie non JSON") from e
