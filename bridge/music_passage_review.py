"""Conservative music-tagged source review intervals.

Machine sound classifications are not a verified score, performance identity,
phrase boundary, or permission to trim/merge underlying recordings.
"""
def music_review_intervals(labels,asset,revision,duration_us,limit=16):
    if (type(duration_us) is not int or duration_us<=0 or
            type(limit) is not int or not 1<=limit<=32):return []
    intervals=[]
    for evidence in labels:
        if getattr(evidence,"label",None) not in ("music","orchestra"):continue
        start=getattr(evidence,"start_us",None)
        end=getattr(evidence,"end_us",None)
        confidence=getattr(evidence,"confidence",None)
        if (type(start) is not int or type(end) is not int or
                type(confidence) not in (int,float) or not 0.7<=confidence<=1 or
                not 0<=start<end<=duration_us):
            continue
        intervals.append((start,end,confidence))
    if not intervals:return []
    intervals.sort()
    merged=[]
    for start,end,confidence in intervals:
        if merged and start<=merged[-1][1]:
            merged[-1]=(merged[-1][0],max(end,merged[-1][1]),
                        max(confidence,merged[-1][2]),merged[-1][3]+1)
        else:merged.append((start,end,confidence,1))
    return [
        {"asset_id":asset,"revision":revision,"start_us":start,"end_us":end,
         "basis":"native_music_sound_classification","observed_labels":count,
         "max_confidence":round(confidence,3),"requires_review":True,
         "complete_passage_verified":False,"alignment_verified":False,
         "source_original_preserved":True,"render_authorized":False}
        for start,end,confidence,count in merged[:limit]
    ]
