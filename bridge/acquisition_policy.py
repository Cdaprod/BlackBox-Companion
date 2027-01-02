"""Revocable acquisition admission shared by existing native workers, never a queue.

Limits account for Companion-owned temporary files and admitted source bytes.
PhotoKit's private cache and physical wire traffic are not observable budgets.
"""
import json,secrets,time
import re,shutil
from typing import Literal
from pathlib import Path
from pydantic import BaseModel,ConfigDict,Field
from fastapi import HTTPException,Request
from fastapi.responses import JSONResponse

class Policy(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    enabled:bool=False
    paused:bool=False
    unmetered_only:bool=True
    max_concurrent:int=Field(default=1,ge=1,le=4)
    temporary_budget_bytes:int=Field(default=5*1024**3,ge=256*1024**2,le=20*1024**3)
    daily_source_bytes:int=Field(default=20*1024**3,ge=256*1024**2,le=100*1024**3)
    max_source_bytes:int=Field(default=256*1024**2,ge=8*1024**2,le=1024**3)
    max_source_seconds:int=Field(default=120,ge=1,le=86400)
    max_per_hour:int=Field(default=60,ge=1,le=240)

class Update(Policy):
    expected_epoch:int=Field(ge=0)
    confirmed:bool
    provenance:str=Field(min_length=1,max_length=500)

SCHEMA='''CREATE TABLE IF NOT EXISTS acquisition_policy(id INTEGER PRIMARY KEY CHECK(id=1),epoch INTEGER NOT NULL,payload TEXT NOT NULL,provenance TEXT NOT NULL,updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS acquisition_authorizations(epoch INTEGER PRIMARY KEY,payload TEXT NOT NULL,provenance TEXT NOT NULL,updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS acquisition_leases(id TEXT PRIMARY KEY,owner TEXT NOT NULL,asset TEXT NOT NULL,revision TEXT NOT NULL,purpose TEXT NOT NULL,epoch INTEGER NOT NULL,state TEXT NOT NULL,reserved INTEGER NOT NULL,actual INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL,expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS acquisition_measurements(
 acquisition TEXT PRIMARY KEY, kind TEXT NOT NULL, observed INTEGER NOT NULL, received REAL NOT NULL);
CREATE TABLE IF NOT EXISTS audio_acquisitions(audio_lease TEXT PRIMARY KEY,acquisition TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS acquisition_event_origin(acquisition TEXT PRIMARY KEY,event_id TEXT NOT NULL,requested REAL NOT NULL,expires REAL NOT NULL,priority_turn INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS render_source_buffers(id TEXT PRIMARY KEY,root TEXT NOT NULL,reserved INTEGER NOT NULL,owner TEXT NOT NULL,acquisition TEXT);
CREATE TABLE IF NOT EXISTS native_acquisition_outcomes(
 acquisition TEXT PRIMARY KEY, owner TEXT NOT NULL, state TEXT NOT NULL,
 actual INTEGER NOT NULL, received REAL NOT NULL);
CREATE INDEX IF NOT EXISTS acquisition_lease_window ON acquisition_leases(created,state);
CREATE INDEX IF NOT EXISTS acquisition_source_identity ON acquisition_leases(asset,revision,state,owner);
CREATE TABLE IF NOT EXISTS render_managed_charges(
 job TEXT NOT NULL, acquisition TEXT PRIMARY KEY, asset TEXT NOT NULL, revision TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS acquisition_source_active ON acquisition_leases(owner,asset,revision) WHERE state='active';'''

class AcquisitionPolicy:
    def __init__(self,native):
        self.n=native;self.r=native.r
        with self.r.db() as db:db.executescript(SCHEMA)
    def read(self,db):
        row=db.execute('SELECT epoch,payload,provenance,updated FROM acquisition_policy WHERE id=1').fetchone()
        return {'epoch':row[0],'policy':json.loads(row[1]),'provenance':row[2],'updated':row[3]} if row else {'epoch':0,'policy':Policy().model_dump(),'provenance':'not_authorized','updated':None}
    def enabled(self,db):
        p=self.read(db)['policy'];return p['enabled'] and not p['paused']
    def configure(self,b):
        if b.confirmed is not True:raise ValueError('Explicit capability authorization required')
        p=Policy.model_validate(b.model_dump(include=set(Policy.model_fields)))
        if p.max_source_bytes>p.temporary_budget_bytes or p.max_source_bytes>p.daily_source_bytes:raise ValueError('Source reservation exceeds budget')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE');old=self.read(db)
            if b.expected_epoch!=old['epoch']:raise ValueError('Policy changed; reload before editing')
            epoch=old['epoch']+1;stamp=time.time();raw=p.model_dump_json()
            db.execute('INSERT OR REPLACE INTO acquisition_policy VALUES(1,?,?,?,?)',(epoch,raw,b.provenance,stamp))
            db.execute('INSERT INTO acquisition_authorizations VALUES(?,?,?,?)',(epoch,raw,b.provenance,stamp))
            db.execute("UPDATE acquisition_leases SET state='retained' WHERE state='active' AND purpose='native_render'")
            db.execute("UPDATE acquisition_leases SET state='retained',expires=? WHERE state='active' AND purpose='interactive_preview'",(stamp+180,))
            db.execute("UPDATE acquisition_leases SET state='revoked' WHERE state='active'")
            db.execute("""UPDATE audio_chunks SET state='retry_pending',lease=NULL,lease_until=0,next_attempt=?,attempts=max(0,attempts-1)
                WHERE state='claimed' AND lease IN (SELECT a.audio_lease FROM audio_acquisitions a JOIN acquisition_leases l ON l.id=a.acquisition WHERE l.state='revoked')""",(stamp+60,))
            db.execute("""UPDATE media_analysis SET state='cancelled',updated=?,error='Acquisition policy changed'
                WHERE state IN ('queued','sampling') AND key IN (SELECT j.key FROM native_jobs j JOIN acquisition_leases l ON l.id=json_extract(j.payload,'$.acquisition.id') WHERE l.state='revoked')""",(stamp,))

            # A new network capability changes only previous local-only network failures.
            # Never reset corrupt/unsupported/no-track/recognition failures.
            if p.enabled and not p.paused:
                db.execute("UPDATE audio_chunks SET state='retry_pending',attempts=0,next_attempt=0 WHERE state IN ('blocked','retry_pending') AND json_extract(payload,'$.state')='network_required'")
        previews=getattr(self.n,'browser_previews',None)
        if previews:
            with previews.lock:
                for key,session in list(previews.sessions.items()):
                    if session.acquisition:previews.remove(key)
        return self.status()
    def has_capacity(self,db,now=None,*,purpose=None,maximum_bytes=None):
        """Read-only shared admission check; reserve repeats it in the writer transaction."""
        now=time.time() if now is None else now
        p=self.read(db)['policy']
        maximum=p['max_source_bytes'] if maximum_bytes is None else maximum_bytes
        if type(maximum) is not int or not 8*1024**2<=maximum<=p['max_source_bytes']:
            return False
        if (not p['enabled'] and purpose!='interactive_preview') or p['paused'] or self.n.maintenance:return False
        active=db.execute("SELECT count(*),coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='active' AND expires>?",(now,)).fetchone()
        # Native staging and the bridge transfer buffer coexist until native
        # cleanup is acknowledged. They are distinct copies, not an overlap.
        retained=db.execute('SELECT coalesce(sum(reserved),0) FROM render_source_buffers').fetchone()[0]
        held_count,held_bytes=db.execute("SELECT count(*),coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='retained' AND purpose='interactive_preview' AND expires>?",(now,)).fetchone()
        retained+=held_bytes
        retained+=db.execute("SELECT coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='retained' AND purpose IN ('native_render','background_materialization')").fetchone()[0]
        retained+=db.execute("SELECT coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='active' AND purpose='native_render' AND expires<=?",(now,)).fetchone()[0]
        if active[0]+held_count>=p['max_concurrent'] or active[1]+retained+maximum>p['temporary_budget_bytes']:return False
        # Failed or expired transfers may have consumed bytes; never treat them as free.
        used=db.execute("""SELECT coalesce(sum(CASE WHEN EXISTS (SELECT 1 FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id AND m.kind='unknown') THEN reserved
            WHEN EXISTS (SELECT 1 FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id AND m.kind IN ('pre_transfer','partial')) THEN actual
            WHEN state='unused' THEN 0 WHEN actual>0 THEN actual ELSE reserved END),0) FROM acquisition_leases WHERE created>?""",(now-86400,)).fetchone()[0]
        hourly=db.execute("SELECT count(*) FROM acquisition_leases WHERE created>? AND state!='unused'",(now-3600,)).fetchone()[0]
        # Protect ten percent of the unchanged rolling daily budget for
        # explicitly admitted native renders. Background callers cannot spend
        # this headroom; existing leases and all historical charges still count.
        # Storage and concurrency remain independent hard constraints.
        protected=min(p['daily_source_bytes']//10, max(0,p['daily_source_bytes']-p['max_source_bytes'])) if purpose!='native_render' else 0
        # Keep part of the existing hourly allowance available to explicit
        # playback and renders. All grants still count against the hard cap.
        reserve_hourly=min(p['max_per_hour']-1,max(1,p['max_per_hour']//10))
        hourly_limit=p['max_per_hour'] if purpose in ('interactive_preview','native_render') else p['max_per_hour']-reserve_hourly
        return used+maximum<=p['daily_source_bytes']-protected and hourly<hourly_limit

    def background_preview(self,db,maximum,now=None):
        """Dry-run a proposed background budget; never create or alter a lease."""
        now=time.time() if now is None else now
        p=self.read(db)['policy']
        if type(maximum) is not int or not 8*1024**2<=maximum<=p['max_source_bytes']:
            raise ValueError('Invalid source estimate')
        ceiling=p['daily_source_bytes']
        # Scale the proposed 10/8/2 GiB split down for a smaller configured cap.
        background_cap=ceiling//2
        interactive=ceiling*4//10
        safety=ceiling-background_cap-interactive
        rows=db.execute("""SELECT created,purpose,
            CASE WHEN EXISTS (SELECT 1 FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id AND m.kind='unknown') THEN reserved
                 WHEN EXISTS (SELECT 1 FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id AND m.kind IN ('pre_transfer','partial')) THEN actual
                 WHEN state='unused' THEN 0 WHEN actual>0 THEN actual ELSE reserved END
            FROM acquisition_leases WHERE created>? ORDER BY created""",(now-86400,)).fetchall()
        total=sum(r[2] for r in rows)
        # Unclassified historical work counts against background conservatively.
        bg=sum(r[2] for r in rows if r[1] not in ('interactive_preview','native_render'))
        bg_hour=sum(r[2] for r in rows if r[0]>now-3600 and r[1] not in ('interactive_preview','native_render'))
        hourly_cap=max(p['max_source_bytes'],background_cap//24)
        reasons=[]
        if not p['enabled'] or p['paused'] or self.n.maintenance:reasons.append('policy_disabled')
        if total+maximum>ceiling-interactive-safety:reasons.append('protected_headroom')
        if bg+maximum>background_cap:reasons.append('background_rolling_limit')
        if bg_hour+maximum>hourly_cap:reasons.append('background_smoothing')
        if not self.has_capacity(db,now,purpose='background_materialization',maximum_bytes=maximum):
            reasons.append('existing_admission')
        # This is a recheck hint, not a promise of admission at that instant.
        retry=None
        if reasons and 'policy_disabled' not in reasons:
            boundaries=[r[0]+86400 for r in rows if r[0]+86400>now]
            boundaries.extend(r[0]+3600 for r in rows if r[0]+3600>now)
            retry=min(boundaries,default=None)
        return {'dry_run':True,'eligible':not reasons,'reasons':reasons,'estimated_bytes':maximum,
                'rolling_seconds':86400,'ceiling_bytes':ceiling,'background_cap_bytes':background_cap,
                'interactive_headroom_bytes':interactive,'safety_bytes':safety,'accounted_bytes':total,
                'background_accounted_bytes':bg,'background_hour_accounted_bytes':bg_hour,'background_hourly_cap_bytes':hourly_cap,
                'next_quota_check_at':retry,'reservation_created':False}

    def interactive_capacity(self,db,now=None):
        """Bound an explicit preview to remaining quota without spending protected headroom."""
        now=time.time() if now is None else now
        p=self.read(db)['policy']
        maximum=p['max_source_bytes']
        result={'requested_bytes':maximum,'granted_bytes':0}
        if p['paused'] or self.n.maintenance:
            return {**result,'reason':'policy_paused'}
        active=db.execute("SELECT count(*),coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='active' AND expires>?",(now,)).fetchone()
        held=db.execute("SELECT count(*),coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='retained' AND purpose='interactive_preview' AND expires>?",(now,)).fetchone()
        retained=db.execute('SELECT coalesce(sum(reserved),0) FROM render_source_buffers').fetchone()[0]+held[1]
        retained+=db.execute("SELECT coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='retained' AND purpose IN ('native_render','background_materialization')").fetchone()[0]
        retained+=db.execute("SELECT coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='active' AND purpose='native_render' AND expires<=?",(now,)).fetchone()[0]
        used=db.execute("""SELECT coalesce(sum(CASE WHEN EXISTS (SELECT 1 FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id AND m.kind='unknown') THEN reserved
            WHEN EXISTS (SELECT 1 FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id AND m.kind IN ('pre_transfer','partial')) THEN actual
            WHEN state='unused' THEN 0 WHEN actual>0 THEN actual ELSE reserved END),0) FROM acquisition_leases WHERE created>?""",(now-86400,)).fetchone()[0]
        hourly=db.execute("SELECT count(*) FROM acquisition_leases WHERE created>? AND state!='unused'",(now-3600,)).fetchone()[0]
        protected=min(p['daily_source_bytes']//10,max(0,p['daily_source_bytes']-maximum))
        daily=max(0,p['daily_source_bytes']-protected-used)
        temporary=max(0,p['temporary_budget_bytes']-active[1]-retained)
        result.update(daily_available_bytes=daily,temporary_available_bytes=temporary,
                      protected_bytes=protected,accounted_bytes=used)
        if active[0]+held[0]>=p['max_concurrent']:return {**result,'reason':'concurrency_limit'}
        if hourly>=p['max_per_hour']:
            row=db.execute("SELECT created FROM acquisition_leases WHERE created>? AND state!='unused' ORDER BY created LIMIT 1 OFFSET ?",
                           (now-3600,hourly-p['max_per_hour'])).fetchone()
            return {**result,'reason':'hourly_limit','retry_at':row[0]+3600 if row else None}
        if temporary<8*1024**2:return {**result,'reason':'temporary_budget'}
        if daily<8*1024**2:return {**result,'reason':'daily_budget'}
        # Round down, so the grant can never exceed either remaining budget.
        grant=min(maximum,temporary,daily)//(1024**2)*(1024**2)
        return {**result,'granted_bytes':grant,'reason':None}

    def quota_retry_at(self,db,maximum,now=None):
        """Earliest rolling quota release, or None for a non quota rejection."""
        now=time.time() if now is None else now
        p=self.read(db)['policy']
        if not p['enabled'] or p['paused'] or self.n.maintenance:return None
        rows=db.execute("""SELECT created,state,reserved,actual,coalesce((SELECT kind FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id),'legacy') FROM acquisition_leases
            WHERE created>? AND state!='unused' ORDER BY created""",(now-86400,)).fetchall()
        used=sum(r[2] if r[4]=='unknown' else r[3] if r[4] in ('pre_transfer','partial') or r[3]>0 else r[2] for r in rows)
        hourly=[r for r in rows if r[0]>now-3600]
        daily_at=now
        if used+maximum>p['daily_source_bytes']:
            for created,state,reserved,actual,kind in rows:
                used-=reserved if kind=='unknown' else actual if kind in ('pre_transfer','partial') or actual>0 else reserved
                daily_at=created+86400
                if used+maximum<=p['daily_source_bytes']:break
            else:return None
        hourly_at=now
        if len(hourly)>=p['max_per_hour']:
            hourly_at=hourly[len(hourly)-p['max_per_hour']][0]+3600
        retry=max(daily_at,hourly_at)
        return retry if retry>now else None

    def capacity_busy(self,db,maximum,now=None):
        """Identify transient shared concurrency or storage reservation pressure."""
        now=time.time() if now is None else now
        p=self.read(db)['policy']
        if not p['enabled'] or p['paused'] or self.n.maintenance:return False
        count,active=db.execute("SELECT count(*),coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='active' AND expires>?",(now,)).fetchone()
        retained=db.execute('SELECT coalesce(sum(reserved),0) FROM render_source_buffers').fetchone()[0]
        retained+=db.execute("SELECT coalesce(sum(reserved),0) FROM acquisition_leases WHERE purpose='native_render' AND (state='retained' OR (state='active' AND expires<=?))",(now,)).fetchone()[0]
        return count>=p['max_concurrent'] or active+retained+maximum>p['temporary_budget_bytes']

    @staticmethod
    def render_charged(db,job):
        # Unfinished or failed transfers retain their full reservation.
        return db.execute("""SELECT coalesce(sum(CASE WHEN l.state='completed' AND l.actual>0
            THEN l.actual ELSE l.reserved END),0) FROM render_managed_charges c
            JOIN acquisition_leases l ON l.id=c.acquisition WHERE c.job=?""",(job,)).fetchone()[0]

    @staticmethod
    def render_acquired(db,job):
        # Confirmed bytes are distinct from conservative reservation charges.
        return db.execute("""SELECT coalesce(sum(l.actual),0) FROM render_managed_charges c
            JOIN acquisition_leases l ON l.id=c.acquisition WHERE c.job=?""",(job,)).fetchone()[0]

    def reserve_buffer(self,db,key,root,maximum_bytes,owner,acquisition=None,*,headroom_bytes=64*1024**2):
        """Reserve unwritten bytes on the existing processing-buffer ledger.

        Caller holds BEGIN IMMEDIATE through insertion. Files already allocated
        reduce filesystem free space; only outstanding unwritten bytes are
        subtracted again. This is storage accounting, not FFmpeg resident memory
        or an assertion about PhotoKit's private cache.
        """
        root=Path(root)
        if (not re.fullmatch(r'(?:[a-f0-9]{32}|[a-f0-9]{48})',key)
                or type(maximum_bytes) is not int or maximum_bytes<=0
                or type(headroom_bytes) is not int or headroom_bytes<0
                or not root.is_absolute() or root.is_symlink() or not root.is_dir()):
            raise ValueError('Invalid processing buffer reservation')
        root=root.resolve(strict=True)
        device=root.stat().st_dev
        outstanding=0
        for existing,location,reserved in db.execute('SELECT id,root,reserved FROM render_source_buffers'):
            location=Path(location)
            if (not re.fullmatch(r'(?:[a-f0-9]{32}|[a-f0-9]{48})',existing)
                    or location.is_symlink() or not location.is_dir()):
                raise ValueError('Invalid existing processing buffer')
            if location.stat().st_dev!=device:continue
            actual=0
            for directory in (location/existing,location/('.work-'+existing)):
                if directory.is_symlink():raise ValueError('Processing buffer replaced by symlink')
                if not directory.exists():continue
                for file in directory.iterdir():
                    if file.is_symlink() or not file.is_file():
                        raise ValueError('Unexpected processing buffer entry')
                    actual+=file.stat().st_size
            outstanding+=max(0,reserved-actual)
        if shutil.disk_usage(root).free<maximum_bytes+outstanding+headroom_bytes:
            raise ValueError('Insufficient shared processing storage capacity')
        policy=self.read(db)['policy']
        active=db.execute("SELECT coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='active' AND expires>?",(time.time(),)).fetchone()[0]
        retained=db.execute('SELECT coalesce(sum(reserved),0) FROM render_source_buffers').fetchone()[0]
        retained+=db.execute("SELECT coalesce(sum(reserved),0) FROM acquisition_leases WHERE purpose='native_render' AND (state='retained' OR (state='active' AND expires<=?))",(time.time(),)).fetchone()[0]
        if acquisition:
            row=db.execute("SELECT reserved FROM acquisition_leases WHERE id=? AND owner=? AND state='active' AND expires>?",(acquisition,owner,time.time())).fetchone()
            if not row:raise ValueError('Active source reservation required')
        if active+retained+maximum_bytes>policy['temporary_budget_bytes']:
            raise ValueError('Shared processing budget exhausted')
        db.execute('INSERT INTO render_source_buffers VALUES(?,?,?,?,?)',
                   (key,str(root),maximum_bytes,owner,acquisition))
    def reserve(self,db,owner,asset,revision,purpose,*,maximum_bytes=None):
        row=self.read(db);p=row['policy'];now=time.time()
        maximum=p['max_source_bytes'] if maximum_bytes is None else maximum_bytes
        # Managed renders and interactive previews may use a smaller bounded reservation.
        if (type(maximum) is not int or not 8*1024**2<=maximum<=p['max_source_bytes']
                or (maximum_bytes is not None and purpose not in ('native_render','interactive_preview'))):
            return None
        db.execute("UPDATE acquisition_leases SET state='retained' WHERE state='active' AND purpose='native_render' AND expires<=?",(now,))
        db.execute("UPDATE acquisition_leases SET state='expired' WHERE state='active' AND expires<=?",(now,))
        if (not p['enabled'] and purpose!='interactive_preview') or p['paused'] or self.n.maintenance:return None
        source=db.execute("""SELECT json_extract(n.payload,'$.duration') FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 JOIN media_assets a ON a.id=n.asset_id AND a.revision=? WHERE n.agent_id=? AND n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision AND json_extract(n.payload,'$.media_type')='video'""",(revision,owner,asset)).fetchone()
        if not source or not 0<source[0]<=p['max_source_seconds']:return None
        if purpose=='interactive_preview' and db.execute("SELECT 1 FROM asset_scopes WHERE asset_id=? AND visibility NOT IN ('personal','commercial_candidate')",(asset,)).fetchone():return None
        if db.execute("SELECT 1 FROM acquisition_leases WHERE owner=? AND asset=? AND revision=? AND (state='active' OR (state='retained' AND (purpose='native_render' OR (purpose='interactive_preview' AND expires>?))))",(owner,asset,revision,now)).fetchone():return None
        cloud=getattr(getattr(self.n,'durable',None),'cloud',None)
        if cloud and purpose in ('interactive_preview','native_render') and cloud.yield_to_foreground(db):
            return None
        if not self.has_capacity(db,now,purpose=purpose,maximum_bytes=maximum):return None
        key=secrets.token_hex(24)
        db.execute("INSERT INTO acquisition_leases(id,owner,asset,revision,purpose,epoch,state,reserved,created,expires) VALUES(?,?,?,?,?,?,'active',?,?,?)",(key,owner,asset,revision,purpose,row['epoch'],maximum,now,now+180))
        return {'id':key,'epoch':row['epoch'],'max_source_bytes':maximum,'unmetered_only':p['unmetered_only'],'expires_in':180,'network_allowed':True}
    def active_in(self,db,owner,key):
        p=self.read(db)
        row=db.execute("SELECT asset,revision,purpose FROM acquisition_leases WHERE id=? AND owner=? AND epoch=? AND (state='active' OR (state='retained' AND purpose IN ('native_render','background_materialization'))) AND expires>?",(key,owner,p['epoch'],time.time())).fetchone()
        if row and row[2]=='background_materialization':
            cloud=getattr(getattr(self.n,'durable',None),'cloud',None)
            if not cloud or not cloud.valid(db,owner,key) or self.n.maintenance:return False
            return bool(db.execute("""SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                JOIN media_assets a ON a.id=n.asset_id AND a.revision=? WHERE n.agent_id=? AND n.asset_id=?
                AND json_extract(n.payload,'$.revision')=a.revision
                AND NOT EXISTS(SELECT 1 FROM asset_scopes s WHERE s.asset_id=a.id
                  AND s.visibility NOT IN ('personal','commercial_candidate'))""",(row[1],owner,row[0])).fetchone())
        if not row or (not p['policy']['enabled'] and row[2]!='interactive_preview') or p['policy']['paused'] or self.n.maintenance:return False
        if row[2]=='interactive_preview' and db.execute("SELECT 1 FROM asset_scopes WHERE asset_id=? AND visibility NOT IN ('personal','commercial_candidate')",(row[0],)).fetchone():return False
        return bool(db.execute("SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 JOIN media_assets a ON a.id=n.asset_id AND a.revision=? WHERE n.agent_id=? AND n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision",(row[1],owner,row[0])).fetchone())
    def active(self,owner,key):
        with self.r.db() as db:return self.active_in(db,owner,key)
    def cancel_interactive(self,owner,key):
        # Revoke authority immediately; reserve capacity while the native
        # watchdog cancels and removes its temporary source.
        with self.r.db() as db:
            db.execute("UPDATE acquisition_leases SET state='retained',expires=? WHERE id=? AND owner=? AND purpose='interactive_preview' AND state='active'",(time.time()+180,key,owner))
    def abandoned_native(self,owner):
        # Native copies are only recoverable by the owning Mac. An hour exceeds
        # both the acquisition and native encoding deadlines.
        with self.r.db() as db:
            return [row[0] for row in db.execute(
                "SELECT id FROM acquisition_leases WHERE owner=? AND purpose IN ('native_render','background_materialization') "
                "AND state IN ('active','retained','expired','revoked') AND created<? ORDER BY created LIMIT 20",
                (owner,time.time()-3600))]
    def finish(self,owner,key,actual,state='completed',measurement=None,pilot_observation=None):
        if type(actual) is not int or actual<0 or state not in ('completed','failed','cancelled','unused','active','retained'):raise ValueError('Invalid acquisition receipt')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT reserved,state,actual,purpose FROM acquisition_leases WHERE id=? AND owner=?',(key,owner)).fetchone()
            if not row:raise ValueError('Unknown acquisition')
            if row[3]=='background_materialization':
                cloud=getattr(getattr(self.n,'durable',None),'cloud',None)
                if cloud and db.execute("SELECT 1 FROM unknown_size_pilot_jobs WHERE lease=?",(key,)).fetchone():
                    try:from . import unknown_pilot_qualification as representative
                    except ImportError:import unknown_pilot_qualification as representative
                    if state=="retained" and pilot_observation is not None and pilot_observation.get("outcome")!="acquired":
                        raise ValueError("Successful source observation required")
                    if pilot_observation is not None:
                        representative.observation(db,owner,key,actual,pilot_observation)
                    elif state=="retained" and representative.enabled(db):
                        raise ValueError("Representative acquisition observation required")
                    return cloud.finish_unknown(db,owner,key,actual,state,measurement)
            if actual>row[0]:raise ValueError('Acquisition receipt exceeds reservation')
            if row[3]=='background_materialization':
                job=db.execute("SELECT expected FROM cloud_materialization_jobs WHERE lease=? AND owner=?",(key,owner)).fetchone()
                if not job:raise ValueError('Unknown background acquisition')
                if row[1] in ('completed','failed','cancelled','unused'):
                    return {'recorded':False,'state':row[1]}
                if state=='retained':
                    if actual!=job[0] or not self.active_in(db,owner,key):raise ValueError('Background source identity or grant changed')
                    db.execute("UPDATE acquisition_leases SET actual=?,state='retained',expires=? WHERE id=?",
                               (actual,time.time()+900,key))
                elif state=='completed':
                    if row[1]!='retained' or actual!=job[0] or row[2]!=actual:
                        raise ValueError('Background completion requires a verified source receipt')
                    db.execute("UPDATE acquisition_leases SET state='completed' WHERE id=?",(key,))
                elif state in ('failed','cancelled'):
                    # A failed or interrupted transfer may have consumed the full reservation.
                    db.execute("INSERT OR REPLACE INTO acquisition_measurements VALUES(?,'unknown',?,?)",
                               (key,min(actual,row[0]),time.time()))
                    db.execute("UPDATE acquisition_leases SET actual=0,state=? WHERE id=?",(state,key))
                    job_state=db.execute("SELECT state FROM cloud_materialization_jobs WHERE lease=?",(key,)).fetchone()[0]
                    if job_state=='preempting':
                        db.execute("UPDATE cloud_materialization_jobs SET state='deferred',updated=? WHERE lease=?",(time.time(),key))
                    elif job_state in ('claimed','staged'):
                        db.execute("UPDATE cloud_materialization_jobs SET state='failed',updated=? WHERE lease=?",(time.time(),key))
                        db.execute("UPDATE cloud_materialization_control SET enabled=0 WHERE id=1")
                else:raise ValueError('Invalid background receipt')
                return {'recorded':True}
            if row[3]=='interactive_preview' and state=='unused' and measurement!='pre_transfer':
                raise ValueError('Unused preview requires confirmed pre-transfer measurement')
            # A cancellation revokes authority immediately, but its native receipt
            # may arrive after the lease was retained or expired. Accept only
            # terminal measurements; never restore an active lease.
            late_interactive=(row[3]=='interactive_preview' and row[1] in ('retained','expired','failed','cancelled')
                and measurement is not None and state in ('failed','cancelled','unused'))
            if late_interactive:
                prior=db.execute('SELECT kind,observed FROM acquisition_measurements WHERE acquisition=?',(key,)).fetchone()
                if prior:
                    return {'recorded':tuple(prior)==(measurement,actual),'state':row[1]}
            if measurement is not None:
                if measurement not in ('pre_transfer','partial','unknown') or state not in ('failed','cancelled','unused'):
                    raise ValueError('Invalid acquisition measurement')
                if state=='unused' and measurement!='pre_transfer':
                    raise ValueError('Unused requires confirmed pre-transfer measurement')
                if measurement=='pre_transfer' and (actual!=0 or row[2]!=0):
                    raise ValueError('Pre-transfer receipt conflicts with observed bytes')
                if row[1]=='active' or (row[1]=='retained' and row[3]=='native_render') or late_interactive:
                    db.execute('INSERT OR IGNORE INTO acquisition_measurements VALUES(?,?,?,?)',
                               (key,measurement,actual,time.time()))
            if row[3]=='native_render' and state in ('completed','failed','cancelled','unused'):
                # Reporting survives revocation and expiry; it never restores
                # active authority or changes an earlier terminal receipt.
                db.execute("DELETE FROM native_acquisition_outcomes WHERE received<?",(time.time()-86400,))
                db.execute("""DELETE FROM native_acquisition_outcomes WHERE acquisition IN
                    (SELECT acquisition FROM native_acquisition_outcomes ORDER BY received DESC
                     LIMIT -1 OFFSET 8192)""")
                db.execute("""INSERT OR IGNORE INTO native_acquisition_outcomes
                    VALUES(?,?,?,?,?)""",(key,owner,state,actual,time.time()))
                recorded=db.execute('SELECT state,actual FROM native_acquisition_outcomes WHERE acquisition=? AND owner=?',
                                    (key,owner)).fetchone()
                if tuple(recorded)!=(state,actual):
                    return {'recorded':False,'state':recorded[0]}
            if state=='retained' and (row[3]!='native_render' or not self.active_in(db,owner,key)):
                raise ValueError('Active native render acquisition required')
            if row[1]=='active' and state=='retained':
                db.execute("UPDATE acquisition_leases SET actual=?,state='retained',expires=? WHERE id=?",
                           (max(actual,row[2]),time.time()+600,key))
            elif row[1]=='active' or late_interactive or (row[1]=='retained' and row[3]=='native_render' and state in ('completed','failed','cancelled')):
                db.execute('UPDATE acquisition_leases SET actual=?,state=? WHERE id=?',(max(actual,row[2]),state,key))
        return {'recorded':True}
    def shared_windows(self,owner,parent_key,*,reserve=False):
        """Read-only offer for at most two canonical windows on a live visual source.

        A reserved offer pins at most two visual windows to the active parent.
        It does not reserve a child job, accept frames or authorize a second
        download. Submission requires the completed source receipt.
        """
        if self.n.maintenance or self.n.keyword_busy or self.n.inflight or self.n.retrieval.governor.active:return None
        try:from .temporal_depth import windows
        except ImportError:from temporal_depth import windows
        now=time.time()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE' if reserve else 'BEGIN')
            row=db.execute("""SELECT j.payload,l.id,min(j.lease_until,l.expires),n.payload
                FROM native_jobs j JOIN media_analysis m ON m.key=j.key
                JOIN acquisition_leases l ON l.id=json_extract(j.payload,'$.acquisition.id')
                JOIN native_assets n ON n.agent_id=j.agent_id AND n.asset_id=m.asset_id
                JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision
                WHERE j.key=? AND j.agent_id=? AND m.state='sampling'
                AND l.owner=j.agent_id AND l.asset=m.asset_id AND l.revision=m.revision AND l.purpose='visual'
                AND json_extract(j.payload,'$.purpose')='perception'
                AND json_extract(j.payload,'$.sampling.automatic_network_retry')='v1'
                AND json_extract(j.payload,'$.sampling.network_access')=1
                AND json_extract(n.payload,'$.revision')=a.revision
                AND n.local_id=json_extract(j.payload,'$.local_identifier')
                AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)""",
                (parent_key,owner)).fetchone()
            if not row or row[2]<=now+50 or not self.active_in(db,owner,row[1]):return None
            p,ref=json.loads(row[0]),json.loads(row[3])
            asset,rev,duration=p['asset_id'],p['revision'],p['duration']
            if ref.get('duration')!=duration or ref.get('media_type')!='video' or duration<=20:return None
            policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            if not policy.get('enabled') or policy.get('mode')!='perception' or not policy.get('temporal_depth'):return None
            if policy.get('asset_ids') and asset not in policy['asset_ids']:return None
            if not policy.get('include_screen_media') and ref.get('capture_kind') in ('screenshot','screen_recording'):return None
            if any(db.execute('SELECT 1 FROM '+table+" WHERE asset_id=? AND revision=? AND state='stopped'",(asset,rev)).fetchone()
                   for table in ('indexing_progress','semantic_enrichment','temporal_depth_jobs')):return None
            if db.execute("SELECT 1 FROM media_analysis WHERE state IN ('sampling','running') AND key!=? LIMIT 1",(parent_key,)).fetchone():return None
            states={(slot,kind):(state,attempts,retry) for slot,kind,state,attempts,retry in db.execute(
                'SELECT slot,kind,state,attempts,next_attempt FROM temporal_depth_jobs WHERE asset_id=? AND revision=?',(asset,rev))}
            offered=[]
            for slot,(start,end) in enumerate(windows(duration)):
                kinds=[]
                for kind in (('perception',) if reserve else ('perception','understanding')):
                    state,attempts,retry=states.get((slot,kind),('pending',0,0))
                    if state=='pending' or (state=='retry_pending' and attempts<3 and retry<=now):kinds.append(kind)
                if kinds:offered.append({'slot':slot,'start':start,'end':end,'kinds':kinds})
                if len(offered)==2:break
            if not offered:return None
            plan={'parent_key':parent_key,'acquisition_id':row[1],'asset_id':asset,'revision':rev,
                    'local_identifier':p['local_identifier'],'duration':duration,'windows':offered,
                    'expires_at':row[2],'network_allowed':False,'publication_authorized':False,
                    'coverage':'sampled_windows_not_continuous','max_windows':2}
            if reserve:
                if p.get('shared_window_offer') is not None:
                    return p['shared_window_offer'] if p['shared_window_offer']==plan else None
                p['shared_window_offer']=plan
                db.execute('UPDATE native_jobs SET payload=? WHERE key=? AND agent_id=?',(json.dumps(p),parent_key,owner))
            return plan


    def shared_visual_source(self,db,owner,parent_key,slot,now):
        """Revalidate the immutable offer and completed byte receipt in the caller's transaction."""
        row=db.execute("""SELECT j.payload,l.id,l.epoch,l.expires,n.payload,n.local_id
            FROM native_jobs j JOIN media_analysis m ON m.key=j.key
            JOIN acquisition_leases l ON l.id=json_extract(j.payload,'$.acquisition.id')
            JOIN native_assets n ON n.agent_id=j.agent_id AND n.asset_id=m.asset_id
            JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision
            JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
            WHERE j.key=? AND j.agent_id=? AND m.state='completed'
            AND l.owner=j.agent_id AND l.asset=m.asset_id AND l.revision=m.revision
            AND l.state='completed' AND l.actual>0 AND l.purpose='visual' AND l.expires>?
            AND json_extract(n.payload,'$.revision')=a.revision
            AND n.local_id=json_extract(j.payload,'$.local_identifier')
            AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)""",
            (parent_key,owner,now)).fetchone()
        if not row or self.n.maintenance:return None
        p,ref=json.loads(row[0]),json.loads(row[4])
        cap=self.read(db);policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
        if cap['epoch']!=row[2] or not cap['policy']['enabled'] or cap['policy']['paused']:return None
        if not policy.get('enabled') or policy.get('mode')!='perception' or not policy.get('temporal_depth'):return None
        if p['sampling'].get('automatic_network_retry')!='v1' or p['sampling'].get('network_access') is not True or p.get('purpose')!='perception':return None
        asset,rev,duration=p['asset_id'],p['revision'],p['duration']
        if ref.get('duration')!=duration or ref.get('media_type')!='video' or ref.get('local_identifier')!=row[5]:return None
        if policy.get('asset_ids') and asset not in policy['asset_ids']:return None
        if not policy.get('include_screen_media') and ref.get('capture_kind') in ('screenshot','screen_recording'):return None
        if any(db.execute('SELECT 1 FROM '+table+" WHERE asset_id=? AND revision=? AND state='stopped'",(asset,rev)).fetchone()
               for table in ('indexing_progress','semantic_enrichment','temporal_depth_jobs')):return None
        offer=p.get('shared_window_offer') or {}
        if (offer.get('acquisition_id')!=row[1] or offer.get('parent_key')!=parent_key
            or offer.get('revision')!=rev or offer.get('asset_id')!=asset or offer.get('duration')!=duration
            or offer.get('local_identifier')!=row[5] or offer.get('expires_at',0)<=now):return None
        matches=[w for w in offer.get('windows',[]) if w['slot']==slot and 'perception' in w['kinds']]
        if len(matches)!=1:return None
        try:from .temporal_depth import windows
        except ImportError:from temporal_depth import windows
        canonical=windows(duration)
        if type(slot) is not int or not 0<=slot<len(canonical):return None
        start,end=canonical[slot]
        if (matches[0]['start'],matches[0]['end'])!=(start,end):return None
        return p,{'parent_key':parent_key,'acquisition_id':row[1],'acquisition_epoch':row[2],
                  'slot':slot,'start':start,'end':end,'coverage':'sampled_frames'}

    def shared_window_ready(self,owner,parent_key,slot):
        """Read-only admission hint; actual submission repeats all guards."""
        if self.n.maintenance or self.n.keyword_busy or self.n.inflight or self.n.retrieval.governor.active:return False
        with self.r.db() as db:
            now=time.time()
            if not self.shared_visual_source(db,owner,parent_key,slot,now):return False
            if db.execute("SELECT 1 FROM media_analysis WHERE state IN ('sampling','running') LIMIT 1").fetchone():return False
            if db.execute("SELECT 1 FROM audio_chunks WHERE state='claimed' AND lease_until>? LIMIT 1",(now,)).fetchone():return False
            return True

    def shared_visual_allowed(self,db,key,p):
        origin=p.get('shared_source_evidence')
        if not origin:return False
        job=db.execute("SELECT j.agent_id,j.payload FROM native_jobs j JOIN media_analysis m ON m.key=j.key WHERE j.key=? AND m.state='running'",(key,)).fetchone()
        if not job or json.loads(job[1])!=p:return False
        source=self.shared_visual_source(db,job[0],origin['parent_key'],origin['slot'],time.time())
        if not source or source[1]!=origin:return False
        parent=source[0]
        if any(p.get(k)!=parent.get(k) for k in ('asset_id','revision','local_identifier','duration','space','digest')):return False
        if (p['sampling'].get('window_start'),p['sampling'].get('window_end'))!=(origin['start'],origin['end']):return False
        return bool(db.execute("""SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND slot=?
            AND kind='perception' AND state='queued' AND job_key=?""",(p['asset_id'],p['revision'],origin['slot'],key)).fetchone())

    def status(self):
        with self.r.db() as db:
            row=self.read(db);now=time.time()
            active=[dict(lease_id=k,purpose=p,reserved_bytes=b,expires_at=e) for k,p,b,e in db.execute("SELECT id,purpose,reserved,expires FROM acquisition_leases WHERE state='active' AND expires>? ORDER BY created LIMIT 4",(now,))]
            buffers=db.execute('SELECT coalesce(sum(reserved),0) FROM render_source_buffers').fetchone()[0]
            states=dict(db.execute('SELECT state,count(*) FROM acquisition_leases GROUP BY state'))
            measurements={}
            for kind,count,observed in db.execute("""SELECT coalesce(m.kind,
                    CASE WHEN l.state='completed' AND l.actual>0 THEN 'complete'
                         WHEN l.state='active' THEN 'active' ELSE 'legacy_unknown' END),
                    count(*),coalesce(sum(coalesce(m.observed,l.actual)),0)
                    FROM acquisition_leases l LEFT JOIN acquisition_measurements m ON m.acquisition=l.id
                    WHERE l.created>? GROUP BY 1""",(now-86400,)):
                measurements[kind]={'requests':count,'observed_bytes':observed}
            used=db.execute("""SELECT coalesce(sum(CASE WHEN EXISTS (SELECT 1 FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id AND m.kind='unknown') THEN reserved
            WHEN EXISTS (SELECT 1 FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id AND m.kind IN ('pre_transfer','partial')) THEN actual
            WHEN state='unused' THEN 0 WHEN actual>0 THEN actual ELSE reserved END),0) FROM acquisition_leases WHERE created>?""",(now-86400,)).fetchone()[0]
        return {**row,'active':active,'states':states,'daily_accounted_source_bytes':used,'recent_measurements':measurements,
            'processing_buffer_reserved_bytes':buffers,
            'temporary_accounted_bytes':sum(item['reserved_bytes'] for item in active)+buffers,
            'measurement':'App-received source bytes; settled partial and confirmed pre-transfer receipts use measured bytes. Unknown and expired attempts retain the full reservation. Native staging and bridge processing copies are separately reserved until native cleanup is acknowledged. PhotoKit private cache and wire bytes are not observable.','external_uploads_allowed':False,'original_modification_allowed':False,'publication_allowed':False}

class Receipt(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    actual_bytes:int=Field(ge=0)
    state:str='completed'
    measurement:Literal['pre_transfer','partial','unknown']|None=None
    pilot_observation:dict|None=None

class Control(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    expected_epoch:int=Field(ge=0)
    action:str

def install(app,native,require_auth):
    broker=AcquisitionPolicy(native);native.acquisition=broker
    def response(fn):
        try:return JSONResponse(fn(),headers={'Cache-Control':'private, no-store'})
        except ValueError as e:raise HTTPException(409,str(e))
    @app.get('/api/media/acquisition/policy')
    def policy(req:Request):require_auth(req);return response(broker.status)
    @app.get('/api/media/acquisition/background-preview')
    def background_preview(req:Request,maximum_bytes:int):
        require_auth(req)
        def preview():
            with native.r.db() as db:return broker.background_preview(db,maximum_bytes)
        return response(preview)
    @app.post('/api/media/acquisition/policy')
    def update(req:Request,b:Update):require_auth(req);return response(lambda:broker.configure(b))
    @app.get('/api/media/agent/acquisition/policy')
    @app.post('/api/media/agent/acquisition/policy')
    def agent_policy(req:Request):native.authenticate(req);return response(broker.status)
    @app.post('/api/media/agent/acquisition/abandoned-native')
    def abandoned_native(req:Request):
        return response(lambda:{'ids':broker.abandoned_native(native.authenticate(req))})
    @app.post('/api/media/agent/acquisition/control')
    def agent_control(req:Request,b:Control):
        native.authenticate(req)
        if b.action not in ('pause','resume','revoke'):raise HTTPException(422,'Invalid control')
        with native.r.db() as db:current=broker.read(db)
        p=current['policy'];p['paused']=b.action=='pause'
        if b.action=='revoke':p['enabled']=False
        if b.action=='resume' and not p['enabled']:raise HTTPException(409,'Revoked capability requires operator authorization')
        return response(lambda:broker.configure(Update(**p,expected_epoch=b.expected_epoch,confirmed=True,provenance='Native owner control: '+b.action)))
    @app.post('/api/media/agent/acquisition/shared-windows/{parent_key}')
    def shared_windows(req:Request,parent_key:str):return response(lambda:{'offer':broker.shared_windows(native.authenticate(req),parent_key)})
    @app.post('/api/media/agent/acquisition/reserve-windows/{parent_key}')
    def reserve_windows(req:Request,parent_key:str):return response(lambda:{'offer':broker.shared_windows(native.authenticate(req),parent_key,reserve=True)})
    @app.post('/api/media/agent/acquisition/shared-window-ready/{parent_key}/{slot}')
    def shared_window_ready(req:Request,parent_key:str,slot:int):
        return response(lambda:{'ready':broker.shared_window_ready(native.authenticate(req),parent_key,slot)})
    @app.post('/api/media/agent/acquisition/{key}/active')
    def active(req:Request,key:str):return {'active':broker.active(native.authenticate(req),key)}
    @app.post('/api/media/agent/acquisition/{key}/receipt')
    def receipt(req:Request,key:str,b:Receipt):return response(lambda:broker.finish(native.authenticate(req),key,b.actual_bytes,b.state,b.measurement,b.pilot_observation))
