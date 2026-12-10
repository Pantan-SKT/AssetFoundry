"""Persisted active-duration measurements for independent scene-to-2D runs.

Wall-clock start anchors allow the UI to update without writing the scene manifest
once a second. Snapshots never count offline or paused time; if a worker crashes,
only durations durably checkpointed during the run are guaranteed.
"""
from __future__ import annotations

import math
import time


def _elapsed(record):
    value = record.get('active_seconds', 0)
    try:
        seconds = float(value)
    except (ValueError, TypeError):
        return 0.0
    return seconds if math.isfinite(seconds) and seconds >= 0 else 0.0


def begin(record, now=None):
    """Open a new active segment, without charging offline time after a restart."""
    now = time.time() if now is None else float(now)
    record['active_seconds'] = _elapsed(record)
    record['active_since'] = now
    record.pop('finished_at', None)


def checkpoint(record, now=None):
    """Persist elapsed work since the last anchor; preserve a running timer."""
    anchor = record.get('active_since')
    if not isinstance(anchor, (int, float)) or anchor <= 0:
        return
    now = time.time() if now is None else float(now)
    record['active_seconds'] = _elapsed(record) + max(0.0, now - anchor)
    record['active_since'] = now


def finish(record, now=None, *, final=False):
    """Freeze a segment; mark a completion timestamp only on a terminal result."""
    now = time.time() if now is None else float(now)
    checkpoint(record, now)
    record['active_since'] = None
    if final:
        record['finished_at'] = now
