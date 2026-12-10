"""Cost-aware recovery routing. Only existing, policy-admitted workers execute.

Costs estimate seconds per successfully published vector, not raw job throughput.
Durable outcomes influence future route selection; idle scans are not failures.
"""
from dataclasses import dataclass
from heapq import heappop,heappush
import math
import time

SCHEMA="""CREATE TABLE IF NOT EXISTS recovery_route_stats(
route TEXT PRIMARY KEY,attempts INTEGER NOT NULL,successes INTEGER NOT NULL,
failures INTEGER NOT NULL,deferrals INTEGER NOT NULL,published INTEGER NOT NULL,
mean_seconds REAL NOT NULL,mean_yield REAL NOT NULL,streak INTEGER NOT NULL,
last_attempt REAL NOT NULL,next_attempt REAL NOT NULL);"""

@dataclass(frozen=True)
class Route:
    name:str
    evidence:str
    goal:str
    seconds:float
    yield_count:float
    benefit:float=1.0

# Conservative cold-start priors; no claim of measured throughput.
ROUTES=(
    Route('repair','immutable_observations','missing_text_vector',2,6,1.5),
    Route('summary','admitted_captions','missing_summary',3,6,1),
    Route('caption','cached_frames','missing_frame_semantics',12,3,1.5),
    Route('poster','cached_posters','missing_visual_evidence',6,6,2),
    Route('description','admitted_poster','missing_poster_description',8,3,.75),
)
BY_NAME={r.name:r for r in ROUTES}

def shortest_paths(edges,start):
    """Dijkstra with nonnegative edge weights and deterministic ties."""
    adjacency={}
    for a,b,cost in edges:
        if not math.isfinite(cost) or cost<0:raise ValueError('Nonnegative finite cost required')
        adjacency.setdefault(a,[]).append((b,cost))
    best={start:(0.,(start,))}
    queue=[(0.,(start,),start)]
    while queue:
        distance,path,node=heappop(queue)
        if best[node]!=(distance,path):continue
        for dest,cost in sorted(adjacency.get(node,[])):
            if dest in path:continue
            candidate=(distance+cost,path+(dest,))
            if dest not in best or candidate<best[dest]:
                best[dest]=candidate
                heappush(queue,(*candidate,dest))
    return best

def stats(db):
    return {r[0]:dict(zip(('attempts','successes','failures','deferrals','published',
        'mean_seconds','mean_yield','streak','last_attempt','next_attempt'),r[1:]))
        for r in db.execute('SELECT * FROM recovery_route_stats')}

def choose(available,history,now):
    """Rank feasible routes by expected cost; overdue routes receive one turn.

    Availability means an existing worker may probe. Its actual gap, source,
    revision, qualification, policy and resource guards remain authoritative.
    """
    edges=[];eligible=[]
    for r in ROUTES:
        if r.name not in available:continue
        h=history.get(r.name,{})
        if h.get('next_attempt',0)>now:continue
        # Beta prior avoids zero or one success probabilities on tiny samples.
        probability=(h.get('successes',0)+2)/(h.get('successes',0)+h.get('failures',0)+3)
        seconds=max(.05,h.get('mean_seconds',r.seconds))
        count=max(1.,h.get('mean_yield',r.yield_count))
        cost=seconds/(count*probability*r.benefit)
        action='action:'+r.name
        edges.extend([('frontier',r.evidence,0.),(r.evidence,action,cost),(action,r.goal,0.)])
        eligible.append(r)
    paths=shortest_paths(edges,'frontier')
    if not eligible:return None
    # Bound starvation without pretending an idle scan is a failed inference.
    overdue=[r for r in eligible if now-history.get(r.name,{}).get('last_attempt',now)>90]
    unexplored=[r for r in eligible if r.name not in history]
    if overdue:
        chosen=min(overdue,key=lambda r:(history[r.name]['last_attempt'],r.name))
        reason='fairness'
    elif unexplored:
        chosen=min(unexplored,key=lambda r:(paths[r.goal][0],r.name))
        reason='exploration'
    else:
        chosen=min(eligible,key=lambda r:(paths[r.goal][0],r.name))
        reason='lowest_expected_cost'
    cost,path=paths[chosen.goal]
    return {'route':chosen.name,'path':list(path),'expected_cost':round(cost,5),'reason':reason}

def record(db,name,published,elapsed,failed,now=None):
    if name not in BY_NAME:raise ValueError('Unknown recovery route')
    if type(published) is not int or published<0 or not math.isfinite(elapsed) or elapsed<0:raise ValueError('Invalid recovery result')
    now=time.time() if now is None else now
    r=BY_NAME[name];h=stats(db).get(name,{})
    success=published>0
    failure=bool(failed and not success)
    deferred=not success and not failure
    streak=h.get('streak',0)+1 if failure else (0 if success else h.get('streak',0))
    mean_seconds=h.get('mean_seconds',r.seconds)
    mean_yield=h.get('mean_yield',r.yield_count)
    if success or failure:mean_seconds=.75*mean_seconds+.25*max(.05,elapsed)
    if success:mean_yield=.75*mean_yield+.25*published
    if failure:
        delay=min(300,10*2**min(streak-1,5))
    elif deferred:delay=30 if name in ('repair','summary') else 10
    else:delay=1
    db.execute("""INSERT OR REPLACE INTO recovery_route_stats VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (name,h.get('attempts',0)+1,h.get('successes',0)+int(success),h.get('failures',0)+int(failure),
         h.get('deferrals',0)+int(deferred),h.get('published',0)+published,mean_seconds,mean_yield,streak,now,now+delay))
