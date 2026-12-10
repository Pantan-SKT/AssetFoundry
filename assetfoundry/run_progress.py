"""Pure batch progress rules shared by the dashboard and the batch worker.

Per-run results are intentionally separate from persistent ComfyUI jobs: an
existing GLB can be skipped without changing an unrelated resumable job.
"""
from __future__ import annotations

VALID_RESULTS = frozenset({'generated', 'skipped', 'failed'})
VALID_OUTCOMES = frozenset({'none', 'running', 'completed', 'partial', 'failed', 'paused'})


def tally(results: dict[str, str], rels) -> dict[str, int]:
    selected = set(rels)
    valid = [status for rel, status in results.items() if rel in selected and status in VALID_RESULTS]
    generated = valid.count('generated')
    skipped = valid.count('skipped')
    failed = valid.count('failed')
    done = generated + skipped + failed
    return {'batch_total': len(selected), 'batch_done': done,
            'batch_generated': generated, 'batch_skipped': skipped,
            'batch_failed': failed, 'batch_pending': len(selected) - done}


def outcome(results: dict[str, str], rels, paused=False, crashed=False) -> str:
    counts = tally(results, rels)
    success = counts['batch_generated'] + counts['batch_skipped']
    if paused and counts['batch_pending'] and not crashed and not counts['batch_failed']:
        return 'paused'
    if crashed or counts['batch_failed'] or counts['batch_pending']:
        return 'partial' if success else 'failed'
    return 'completed'
