"""Conservative, bounded audio overlap candidate ranking.

This compares already authorized, timestamped acoustic receipts. Matches are
NOT proof of common music or permission to trim/mix source audio. A monotonous
or ambiguous signal never establishes a matching performance.
"""
import math


def _fields(bin_value):
    get = bin_value.get if isinstance(bin_value, dict) else lambda name, default=None: getattr(bin_value, name, default)
    try:
        start = get("start_us")
        end = get("end_us")
        rms = float(get("rms"))
        bands = tuple(float(x) for x in get("bands"))
        chroma = tuple(float(x) for x in (get("chroma") or ()))
    except (TypeError, ValueError, OverflowError):
        return None
    if (type(start) is not int or type(end) is not int
            or not 0 <= start < end <= 86_400_000_000
            or not 900_000 <= end-start <= 1_010_000
            or not math.isfinite(rms) or not .015 <= rms <= 1
            or len(bands) != 8 or any(not math.isfinite(x) or x < 0 for x in bands)
            or (chroma and (len(chroma) != 12 or any(not math.isfinite(x) or x < 0 for x in chroma)))):
        return None
    energy=sum(bands)
    if not math.isfinite(energy) or energy <= 1e-9:
        return None
    bands=tuple(x/energy for x in bands)
    if chroma:
        chroma_energy=sum(chroma)
        chroma=tuple(x/chroma_energy for x in chroma) if math.isfinite(chroma_energy) and chroma_energy > 1e-9 else ()
    return start, bands, chroma, end


def _signature_difference(left, right):
    return sum(abs(a-b) for a,b in zip(left,right))/2


def _score(left, right):
    band_score=1-_signature_difference(left[1],right[1])
    if left[2] and right[2]:
        chroma_score=1-_signature_difference(left[2],right[2])
        return .65*band_score+.35*chroma_score
    return band_score


def align_bins(left, right, approximate_offset_us, max_lag_seconds=2):
    """Return an unverified overlap candidate only if unique and nonstationary.

    Source-relative 1 s observations are constrained to the capture-time
    vicinity; alignment cannot prove two files share a performance. Require a
    ≥4-second exact consecutive match, informative temporal changes on both
    sides, high similarity, and a decisive winning offset.
    """
    if type(approximate_offset_us) is not int or not 0 <= approximate_offset_us <= 86_402_000_000:
        return None
    if not isinstance(left,(list,tuple)) or not isinstance(right,(list,tuple)):
        return None
    if len(left)>200 or len(right)>200 or type(max_lag_seconds) is not int or max_lag_seconds not in (0,1,2):
        return None
    # Preserve exact endpoints; the coarse lookup must not silently collapse
    # duplicate observations or depend on input order.
    def unique_bins(rows,offset):
        indexed={}
        for row in rows:
            item=_fields(row)
            if item is None:continue
            stamp=round((item[0]+offset)/1_000_000)
            if stamp in indexed:return None
            indexed[stamp]=item
        return indexed
    l=unique_bins(left,0)
    r=unique_bins(right,approximate_offset_us)
    if l is None or r is None:return None
    if len(l)<4 or len(r)<4:
        return None
    candidates=[]
    for lag in range(-max_lag_seconds,max_lag_seconds+1):
        pairs=[]
        for stamp,b in r.items():
            stamp+=lag
            a=l.get(stamp)
            if a is not None:
                pairs.append((stamp,a,b,_score(a,b)))
        if len(pairs)<4:
            continue
        pairs.sort(key=lambda item:item[0])
        # Only contiguous aligned windows count: gaps cannot be bridged by
        # comparing unrelated portions of an event.
        runs=[]
        current=[]
        for pair in pairs:
            if current and (pair[0]!=current[-1][0]+1
                    or pair[1][0]!=current[-1][1][3]
                    or pair[2][0]!=current[-1][2][3]):
                runs.append(current)
                current=[]
            current.append(pair)
        if current:runs.append(current)
        for run in runs:
            if len(run)<4:
                continue
            scores=[pair[3] for pair in run]
            average=sum(scores)/len(scores)
            if average<.92 or min(scores)<.8:
                continue
            changes_a=[_signature_difference(a[1],b[1]) for (_,a,_,_),(_,b,_,_) in zip(run,run[1:])]
            changes_b=[_signature_difference(a[1],b[1]) for (_,_,a,_),(_,_,b,_) in zip(run,run[1:])]
            # Stationary spectra (e.g. fan noise, uniform tones) are not
            # distinctive enough to establish an overlap.
            if max(changes_a,default=0)<.15 or max(changes_b,default=0)<.15:
                continue
            candidates.append((average,lag,len(run),run[0][0],
                [run[0][1][0],run[-1][1][3]],
                [run[0][2][0],run[-1][2][3]]))
    candidates.sort(key=lambda x:(x[0],x[2]),reverse=True)
    if not candidates:
        return None
    best=candidates[0]
    others=[x for x in candidates[1:] if x[1]!=best[1]]
    if others and best[0]-others[0][0]<.04:
        return None
    return {
        "approximate_offset_us":approximate_offset_us+best[1]*1_000_000,
        "matched_bins":best[2],
        "first_interval_us":best[4],
        "second_interval_us":best[5],
        "similarity":round(best[0],3),
        "basis":"time_constrained_nonstationary_spectral_candidate",
        "verified":False,
        "alignment_verified":False,
        "uncertainty":"Signal match requires independent listening and source-time verification",
    }


def _shared_origin_suspected(left, right, match):
    """Identical rich receipts suggest shared media, not independent capture."""
    if (match['approximate_offset_us']!=0 or
            match['first_interval_us']!=match['second_interval_us']):
        return False
    start,end=match['first_interval_us']
    def complete(rows):
        result={}
        for row in rows:
            get=row.get if isinstance(row,dict) else lambda k,d=None:getattr(row,k,d)
            stamp=get('start_us')
            if type(stamp) is not int or not start<=stamp<end:continue
            if stamp in result:return None
            fields=_fields(row)
            z=get('zero_crossing')
            chroma=get('chroma');onset=get('energy_onset')
            if (fields is None or type(z) not in (int,float) or not 0<=z<=1
                    or not isinstance(chroma,(list,tuple)) or len(chroma)!=12
                    or not isinstance(onset,(list,tuple)) or not 1<=len(onset)<=10):
                return None
            if any(type(v) not in (float,int) or not math.isfinite(v) or not 0<=v<=1
                   for v in (*chroma,*onset)):return None
            # Compare unnormalized measurements, not only cosine/spectral scores.
            result[stamp]=(get('end_us'),get('rms'),z,tuple(get('bands')),
                           tuple(chroma),tuple(onset))
        return result
    a,b=complete(left),complete(right)
    return bool(a and b and len(a)==match['matched_bins'] and a==b)


def event_overlap_candidates(sources, records, *, max_pairs=400, limit=40):
    """Compare overlapping observed recordings, not merely chronological neighbors.

    Capture time is only a search constraint. Restrict each comparison to
    observed bins near the common capture window, and bound total work.
    """
    if type(max_pairs) is not int or not 1<=max_pairs<=400 or type(limit) is not int or not 1<=limit<=40:
        raise ValueError('Invalid overlap budget')
    usable=[];seen=set()
    for source in sources[:200]:
        key=(source.get('asset_id'),source.get('revision'))
        stamp=source.get('capture_time_ms');duration=source.get('duration_seconds')
        if (key in seen or key not in records or type(stamp) is not int or
                type(duration) not in (int,float) or not math.isfinite(duration) or duration<=0):
            continue
        seen.add(key);usable.append((stamp,key,duration))
    usable.sort()
    pairs=[];examined=0
    for i,(stamp,ka,duration) in enumerate(usable):
        for later,kb,other_duration in usable[i+1:]:
            offset=(later-stamp)*1000
            if offset>=duration*1_000_000+2_000_000:break
            if ka[0]==kb[0]:continue
            examined+=1
            # Crop using source-relative intervals, not guessed shared content.
            left=[];right=[]
            for row in records[ka]:
                v=_fields(row)
                if v and v[3]>offset-2_000_000 and v[0]<offset+other_duration*1_000_000+2_000_000:left.append(row)
            for row in records[kb]:
                v=_fields(row)
                if v and v[0]+offset<duration*1_000_000+2_000_000:right.append(row)
            if len(left)>=4 and len(right)>=4:
                pairs.append((offset,ka,kb,left,right))
            if examined>=max_pairs:break
        if examined>=max_pairs:break
    matches=[];truncated=len(sources)>200 or examined>=max_pairs
    for offset,ka,kb,left,right in pairs:
        if len(left)>200 or len(right)>200:truncated=True
        # Retain the original bounded matcher, report incomplete scan scope.
        match=align_bins(left[:200],right[:200],offset)
        if match:
            suspected=offset==0 and _shared_origin_suspected(left[:200],right[:200],match)
            match['source_origin_state']='shared_origin_suspected' if suspected else 'unverified'
            match['independent_recordings_verified']=False
            match['duplicate_verified']=False
            matches.append({'first_asset_id':ka[0],'first_revision':ka[1],
                'second_asset_id':kb[0],'second_revision':kb[1],**match})
    matches.sort(key=lambda m:(-m['similarity'],-m['matched_bins'],m['first_asset_id'],m['second_asset_id']))
    return matches[:limit],{'compared_pairs':len(pairs),'truncated':truncated or len(matches)>limit}


def _fft(values, inverse=False):
    """In-place radix-2 FFT, bounded by the caller's PCM interval budget."""
    n=len(values);j=0
    for i in range(1,n):
        bit=n>>1
        while j&bit:j^=bit;bit>>=1
        j^=bit
        if i<j:values[i],values[j]=values[j],values[i]
    size=2
    while size<=n:
        half=size//2;angle=(2 if inverse else -2)*math.pi/size
        roots=[complex(math.cos(angle*k),math.sin(angle*k)) for k in range(half)]
        for start in range(0,n,size):
            for k,root in enumerate(roots):
                i=start+k;j=i+half
                u=values[i];v=values[j]*root
                values[i]=u+v;values[j]=u-v
        size*=2
    if inverse:
        for i in range(n):values[i]/=n


def waveform_correspondence(first, second, *, sample_rate=8000, max_lag_ms=1000, check=None):
    """Bounded PCM correspondence; positive lag means second occurs later.

    Two disjoint anchors must agree on a unique lag. This verifies signal
    correspondence, not musical identity, continuity or permission to splice.
    """
    check=check or (lambda:None)
    if type(sample_rate) is not int or sample_rate!=8000 or type(max_lag_ms) is not int or not 1<=max_lag_ms<=1000:
        raise ValueError('Invalid waveform review budget')
    if len(first)!=len(second) or not 4*sample_rate<=len(first)<=12*sample_rate:
        raise ValueError('Waveform review requires equal bounded 4–12 second intervals')
    a=[float(x) for x in first];b=[float(x) for x in second]
    if any(not math.isfinite(x) or abs(x)>2 for x in a+b):raise ValueError('Invalid PCM')
    lag=max_lag_ms*sample_rate//1000
    middle=len(a)//2
    results=[]
    for start,end in ((lag,middle),(middle,len(a)-lag)):
        check()
        x=a[start:end];mean=sum(x)/len(x);x=[v-mean for v in x]
        y=b[start-lag:end+lag];n=len(x);energy=sum(v*v for v in x)
        if energy/n<1e-6:return None
        size=1<<(len(y)+n-2).bit_length()
        u=[complex(v) for v in y]+[0j]*(size-len(y))
        v=[complex(t) for t in reversed(x)]+[0j]*(size-n)
        _fft(u);check();_fft(v);check()
        for i in range(size):u[i]*=v[i]
        del v
        _fft(u,True);check()
        sums=[0.];sq=[0.]
        for t in y:sums.append(sums[-1]+t);sq.append(sq[-1]+t*t)
        scores=[]
        for i in range(2*lag+1):
            variance=sq[i+n]-sq[i]-(sums[i+n]-sums[i])**2/n
            scores.append(u[i+n-1].real/math.sqrt(energy*variance) if variance/n>=1e-6 else -1.)
        best=max(range(len(scores)),key=scores.__getitem__);peak=min(1.,scores[best])
        radius=sample_rate//50
        runner=max((score for i,score in enumerate(scores) if abs(i-best)>radius),default=-1.)
        if peak<.80 or peak-runner<.08:return None
        results.append((best-lag,peak,peak-runner))
    if abs(results[0][0]-results[1][0])>sample_rate//200:return None
    return {'basis':'two_anchor_normalized_pcm_correlation','lag_samples':round(sum(r[0] for r in results)/2),
            'sample_rate':sample_rate,'anchor_lags_samples':[r[0] for r in results],
            'minimum_correlation':round(min(r[1] for r in results),6),
            'minimum_peak_margin':round(min(r[2] for r in results),6),
            'waveform_correspondence_verified':True,'musical_continuity_verified':False,
            'splice_authorized':False}
