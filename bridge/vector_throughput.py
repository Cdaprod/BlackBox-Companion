"""Measured, owner-and-policy-scoped *net* vector growth.

Samples are durable counts of active, current-revision vectors. This is
not an inference benchmark, a count of model forwards, or gross publications.
With fewer than thirty minutes of fresh samples it reports no rate.
"""
import math


def observed_vector_rate(history,now):
    if type(now) not in (int,float) or not math.isfinite(now):return None
    entries=[]
    for point in history:
        at=point.get('observedAt') if isinstance(point,dict) else None
        total=point.get('vectorCount') if isinstance(point,dict) else None
        if (type(at) not in (int,float) or not math.isfinite(at)
                or type(total) is not int or total<0 or not now-3600<=at<=now):
            continue
        entries.append((at,total))
    if len(entries)<2:return None
    entries.sort()
    end=entries[-1]
    if now-end[0]>300:return None
    start=entries[0]
    seconds=end[0]-start[0]
    if not 1800<=seconds<=3600:return None
    delta=end[1]-start[1]
    if delta<0:return None
    return {'ratePerHour':round(delta*3600/seconds,2),'spanSeconds':round(seconds,3),
        'netVectors':delta,'basis':'current_video_source_scoped_net_vector_growth_v1'}
