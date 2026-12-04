"""Bounded, per-target health checks.

A health check is observational: it probes one target's ``/system_stats``
endpoint with a short timeout and reports the outcome. It never raises for an
unhealthy target — one down instance must not stop the caller from reporting
the rest — and it never mutates the session's selected target.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

# Error strings are bounded so a hostile or verbose server cannot flood a
# tool response (or an agent's context) with a giant traceback.
_MAX_ERROR_LENGTH = 200


def _bounded_error(exc: BaseException) -> str:
    """A single-line, length-capped description of a health failure."""
    text = " ".join(str(exc).split()) or exc.__class__.__name__
    if len(text) > _MAX_ERROR_LENGTH:
        text = text[: _MAX_ERROR_LENGTH - 1] + "…"
    return text


def _comfyui_version(raw: Any) -> str | None:
    """Extract the version from a ``/system_stats`` payload, if present."""
    if not isinstance(raw, dict):
        return None
    system = raw.get("system")
    if not isinstance(system, dict):
        return None
    version = system.get("comfyui_version")
    return str(version) if version else None


async def check_target(client: Any, timeout: float = 2.0) -> dict[str, Any]:
    """Probe one target and return its health without raising.

    Calls the client's ``/system_stats`` read (the same whitelisted surface the
    system-info tool uses) under ``asyncio.wait_for`` so a hung instance is
    bounded by ``timeout``. The result carries ``healthy``, ``latency_ms``,
    ``comfyui_version`` and a bounded ``error`` string (``None`` when healthy).
    """
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    started = time.perf_counter()
    try:
        raw = await asyncio.wait_for(client.get_system_stats(), timeout=timeout)
    except TimeoutError:
        return {
            "healthy": False,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "comfyui_version": None,
            "error": f"timed out after {timeout:g}s",
        }
    except Exception as exc:  # health must never propagate for one target
        return {
            "healthy": False,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "comfyui_version": None,
            "error": _bounded_error(exc),
        }

    return {
        "healthy": True,
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "comfyui_version": _comfyui_version(raw),
        "error": None,
    }
