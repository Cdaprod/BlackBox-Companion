"""Poster-layer admission distinct from other visual intelligence coverage.

A current source can already have sampled frames or a semantic summary while
still lacking an L0 poster. Reusing the local-only PhotoKit thumbnail lane to
fill that missing layer does not grant another network acquisition. Callers
must independently check source authorization, existing attempts, cooldowns,
stop states, and one-time legacy recovery receipts.
"""


def needs_poster(coverage):
    """Only full current-revision coverage objects with a missing poster qualify."""
    return (
        isinstance(coverage, dict)
        and all(type(coverage.get(key)) is bool
                for key in ("poster", "description", "sampled", "summary"))
        and coverage["poster"] is False
    )
