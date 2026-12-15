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


def music_overlap_reviews(passages, overlaps, limit=40):
    """Return paired listening windows supported by both label and overlap evidence.

    These are source-time review anchors, not an executable splice plan.
    Never bridge an unobserved interval or assert sample-accurate alignment.
    """
    if type(limit) is not int or not 1<=limit<=40:return []
    by_source={}
    for passage in passages[:80]:
        if passage.get('basis')!='native_music_sound_classification':continue
        start,end=passage.get('start_us'),passage.get('end_us')
        if type(start) is not int or type(end) is not int or not 0<=start<end:continue
        by_source.setdefault((passage['asset_id'],passage['revision']),[]).append((start,end))
    result=[];seen=set()
    for match in overlaps[:40]:
        if match.get('basis')!='time_constrained_nonstationary_spectral_candidate':continue
        if match.get('source_origin_state')=='shared_origin_suspected':continue
        a=(match['first_asset_id'],match['first_revision'])
        b=(match['second_asset_id'],match['second_revision'])
        x,y=match['first_interval_us'],match['second_interval_us']
        if a==b or len(x)!=2 or len(y)!=2 or any(type(t) is not int for t in [*x,*y]):continue
        if not (0<=x[0]<x[1] and 0<=y[0]<y[1]) or x[1]-x[0]!=y[1]-y[0]:continue
        offset=x[0]-y[0]
        for left in by_source.get(a,[]):
            for right in by_source.get(b,[]):
                start=max(x[0],left[0],right[0]+offset)
                end=min(x[1],left[1],right[1]+offset)
                if end-start<4_000_000:continue
                identity=(a,b,start,end,offset)
                if identity in seen:continue
                seen.add(identity)
                result.append({'first_asset_id':a[0],'first_revision':a[1],
                    'second_asset_id':b[0],'second_revision':b[1],
                    'first_interval_us':[start,end],'second_interval_us':[start-offset,end-offset],
                    'basis':'paired_music_overlap_listening_candidate',
                    'similarity':match['similarity'],'requires_review':True,
                    'alignment_verified':False,'complete_passage_verified':False,
                    'render_authorized':False,'source_original_preserved':True})
                if len(result)>=limit:return result
    return result


def capture_coverage(sources):
    """Union of source capture windows, not evidence of continuous music.

    Report uncovered wall-clock intervals without filling or treating them
    as silence. Capture timestamps remain approximate provider metadata.
    """
    import math
    windows=[];invalid=0;seen=set()
    for s in sources[:200]:
        key=(s.get('asset_id'),s.get('revision'))
        stamp=s.get('capture_time_ms');duration=s.get('duration_seconds')
        if key in seen:continue
        if (not all(isinstance(k,str) and k for k in key) or type(stamp) is not int or
                type(duration) not in (int,float) or not math.isfinite(duration) or not 0<duration<=86400):
            invalid+=1;continue
        seen.add(key);end=stamp*1000+round(duration*1000000)
        if end>stamp*1000:windows.append((stamp*1000,end))
    windows.sort()
    base=windows[0][0] if windows else 0
    merged=[];gaps=[];overlap_us=0
    for start,end in windows:
        if not merged or start>merged[-1][1]:
            if merged:gaps.append({'start_us':merged[-1][1]-base,'end_us':start-base,
                                    'duration_us':start-merged[-1][1]})
            merged.append([start,end])
        else:
            overlap_us+=min(merged[-1][1],end)-start
            merged[-1][1]=max(merged[-1][1],end)
    return {'basis':'provider_capture_window_union_not_music_continuity',
            'recording_count':len(windows),'coverage_span_us':merged[-1][1]-base if merged else 0,
            'covered_us':sum(end-start for start,end in merged),
            'gap_count':len(gaps),'uncovered_us':sum(g['duration_us'] for g in gaps),
            'overlapping_recording_time_us':overlap_us,'gaps':gaps[:80],
            'scope_truncated':len(sources)>200 or len(gaps)>80,
            'invalid_source_count':invalid,'continuity_verified':False,'render_authorized':False}

def splice_review_content(receipt, cut_us):
    """Lower a verified pair into a bounded audition, never a complete performance.

    The cut is in first-source time. The second-source cut follows measured
    signed lag. Only previously decoded intervals may contribute samples.
    """
    import re
    import math
    e=receipt.get('audio_alignment') or {}
    if (receipt.get('state')!='completed' or receipt.get('kind')!='fragmented_stream' or
            e.get('state')!='matched' or e.get('basis')!='two_anchor_normalized_pcm_correlation' or
            e.get('waveform_correspondence_verified') is not True or e.get('sample_rate')!=8000):
        raise ValueError('Completed waveform correspondence receipt required')
    anchors=e.get('anchor_lags_samples');lag=e.get('lag_samples')
    if (type(lag) is not int or abs(lag)>8000 or not isinstance(anchors,list) or len(anchors)!=2 or
            any(type(x) is not int or abs(x)>8000 for x in anchors) or
            abs(anchors[0]-anchors[1])>40 or lag!=round(sum(anchors)/2)):
        raise ValueError('Invalid alignment anchors')
    for key,minimum in [('minimum_correlation',.8),('minimum_peak_margin',.08)]:
        v=e.get(key)
        if type(v) not in (int,float) or not math.isfinite(v) or not minimum<=v<=2:
            raise ValueError('Insufficient waveform evidence')
    bindings=e.get('sources')
    if not isinstance(bindings,list) or len(bindings)!=2:raise ValueError('Two exact source bindings required')
    spans=[]
    for binding in bindings:
        source=binding['source'];interval=binding['interval']
        a,b=interval['start'],interval['end']
        if (not all(isinstance(source.get(k),str) and source[k] for k in ('asset_id','revision')) or
                not re.fullmatch(r'[a-f0-9]{64}',binding.get('source_sha256','')) or
                type(a) is not int or type(b) is not int or not 0<=a<b or
                not 4_000_000<=b-a<=12_000_000):
            raise ValueError('Invalid source binding')
        spans.append((a,b))
    if bindings[0]['source']['asset_id']==bindings[1]['source']['asset_id'] or spans[0][1]-spans[0][0]!=spans[1][1]-spans[1][0]:
        raise ValueError('Distinct equal-length source bindings required')
    (a,b),(c,d)=spans
    offset=c-a+lag*125
    left=max(a,c-offset)+250_000;right=min(b,d-offset)-250_000
    if type(cut_us) is not int or not left<=cut_us<=right:
        raise ValueError('Cut must remain within reviewed overlap with boundary margin')
    second_cut=cut_us+offset
    tracks=[];cursor=0
    for binding,start,end in ((bindings[0],a,cut_us),(bindings[1],second_cut,d)):
        item={**binding['source'],'start_us':start,'end_us':end,'duration_us':end-start,
              'timeline_start_us':cursor,'evidence_id':receipt['job_id'],
              'expected_source_sha256':binding['source_sha256']}
        tracks.append(item);cursor+=end-start
    return {'schema_version':1,'kind':'editorial_multitrack_draft','rate':1000000,
            'duration_us':cursor,'tracks':{'picture':tracks,'dialogue':[dict(x) for x in tracks],'broll':[]},
            'audio_policy':'waveform_bound_splice_audition','splice_review':{'receipt_id':receipt['job_id'],
                'cut_us':cut_us,'second_cut_us':second_cut,'lag_samples':lag,
                'sample_rate':8000,'waveform_evidence':e},
            'requires_review':True,'alignment_verified':True,'complete_passage_verified':False,
            'execution_authorized':False,'render_authorized':False,'publishing_allowed':False}
