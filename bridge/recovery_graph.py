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
last_attempt REAL NOT NULL,next_attempt REAL NOT NULL);
CREATE TABLE IF NOT EXISTS recovery_route_idle(
route TEXT PRIMARY KEY,streak INTEGER NOT NULL,elapsed_seconds REAL NOT NULL);
CREATE TABLE IF NOT EXISTS recovery_route_deferrals(
route TEXT NOT NULL,reason TEXT NOT NULL,count INTEGER NOT NULL,elapsed_seconds REAL NOT NULL,
PRIMARY KEY(route,reason));"""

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
    Route('speech','completed_transcripts','missing_speech_vector',2,4,1),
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
    result={r[0]:dict(zip(('attempts','successes','failures','deferrals','published',
        'mean_seconds','mean_yield','streak','last_attempt','next_attempt'),r[1:]))
        for r in db.execute('SELECT * FROM recovery_route_stats')}
    for route,streak,elapsed in db.execute('SELECT route,streak,elapsed_seconds FROM recovery_route_idle'):
        if route in result:result[route].update(idle_streak=streak,idle_seconds=elapsed)
    for route,reason,count,elapsed in db.execute('SELECT route,reason,count,elapsed_seconds FROM recovery_route_deferrals'):
        if route in result:result[route].setdefault('deferral_reasons',{})[reason]={'count':count,'elapsed_seconds':elapsed}
    return result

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

def record(db,name,published,elapsed,failed,now=None,*,deferral_reason='unclassified'):
    if name not in BY_NAME:raise ValueError('Unknown recovery route')
    if type(published) is not int or published<0 or not math.isfinite(elapsed) or elapsed<0:raise ValueError('Invalid recovery result')
    now=time.time() if now is None else now
    r=BY_NAME[name];h=stats(db).get(name,{})
    success=published>0
    failure=bool(failed and not success)
    deferred=not success and not failure
    if deferral_reason not in ('unclassified','scan_progress','sweep_empty','reservation_blocked','no_candidates','no_publication'):
        raise ValueError('Unknown recovery deferral reason')
    idle_deferred=deferred and deferral_reason not in ('scan_progress','reservation_blocked')
    streak=h.get('streak',0)+1 if failure else (0 if success else h.get('streak',0))
    mean_seconds=h.get('mean_seconds',r.seconds)
    mean_yield=h.get('mean_yield',r.yield_count)
    if success or failure:mean_seconds=.75*mean_seconds+.25*max(.05,elapsed)
    if success:mean_yield=.75*mean_yield+.25*published
    if failure:
        delay=min(300,10*2**min(streak-1,5))
    elif deferred:
        # A completed probe with no publication is not an inference failure.
        # Repeated empty probes nevertheless occupy the shared scheduler.
        if deferral_reason=='scan_progress':delay=2
        elif deferral_reason=='reservation_blocked':delay=10
        else:
            idle=h.get('idle_streak',0)+1
            delay=min(120,(30 if name in ('repair','summary') else 10)*2**min(idle-1,4))
    else:delay=1
    db.execute("""INSERT OR REPLACE INTO recovery_route_stats VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (name,h.get('attempts',0)+1,h.get('successes',0)+int(success),h.get('failures',0)+int(failure),
         h.get('deferrals',0)+int(deferred),h.get('published',0)+published,mean_seconds,mean_yield,streak,now,now+delay))
    db.execute('INSERT OR REPLACE INTO recovery_route_idle VALUES(?,?,?)',
        (name,(h.get('idle_streak',0)+int(idle_deferred)) if deferred else 0,
         h.get('idle_seconds',0.)+(elapsed if deferred else 0.)))
    if deferred:
        db.execute('''INSERT INTO recovery_route_deferrals VALUES(?,?,1,?)
            ON CONFLICT(route,reason) DO UPDATE SET count=count+1,elapsed_seconds=elapsed_seconds+excluded.elapsed_seconds''',
            (name,deferral_reason,elapsed))

def asset_plan(coverage,*,duration,local_observed=False,failures=0,network_required=False,
               cached_frames=False,caption_enabled=False,cloud_authorized=False):
    """Estimate alternative paths to a sampled-evidence gap for ONE revision.

    Cache readiness is a scheduling hint, not an evidence receipt. The existing
    workers must validate derivatives and permissions again before publishing.
    A cloud path is NEVER introduced without an explicit authorization input.
    """
    if coverage is None or coverage.get('sampled') or coverage.get('summary'):return None
    if not math.isfinite(duration) or duration<=0:return None
    breadth=2. if not any(coverage.values()) else 1.
    locality=.85 if local_observed else (.05 if network_required else .4)
    locality/=1+min(max(failures,0),8)*.25
    # Duration is a bounded proxy, not a byte-count or actual execution time.
    effort=3+min(duration,120)/20
    local_cost=effort/(locality*breadth)
    edges=[('gap','local_probe',local_cost),('local_probe','sampled_evidence',0.)]
    if cached_frames and caption_enabled:
        edges.extend([('gap','cached_frame_caption',12/breadth),('cached_frame_caption','sampled_evidence',0.)])
    if cloud_authorized and network_required:
        edges.extend([('gap','authorized_cloud', (30+duration)/breadth),('authorized_cloud','sampled_evidence',0.)])
    cost,route=shortest_paths(edges,'gap')['sampled_evidence']
    return {'route':route[1],'path':list(route),'cost':cost,'local_cost':local_cost,
            'breadth':breadth,'locality':locality}


def frontier_priority(plan, *, cache_offer):
    """Score a cache opportunity without mispricing native fallback.

    A cached-frame offer uses the shortest admitted path. If it is declined,
    the asset can only be ranked by its local-only acquisition cost.
    Neither score conveys source availability or download consent.
    """
    if cache_offer and plan['route']=='cached_frame_caption':
        return plan['cost']
    return plan['local_cost']
