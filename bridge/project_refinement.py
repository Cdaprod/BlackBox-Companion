def _ids(sources):
    return {
        (source["asset_id"],source["revision"],evidence["record_id"],evidence["channel"])
        for source in sources for evidence in source["evidence"]
    }

def refinement_action(original_sources, current_sources, preview_sources):
    """Classify a validated immutable project candidate without DB writes.

    The caller verifies original/current source authority and evidence fingerprints
    inside the same SQLite transaction before performing a write.
    """
    original=_ids(original_sources)
    proposed=_ids(preview_sources)
    previous=_ids(current_sources) if current_sources is not None else original
    if proposed==previous:return "unchanged"
    if proposed==original:return "revert_to_original" if current_sources is not None else "unchanged"
    return "publish"
