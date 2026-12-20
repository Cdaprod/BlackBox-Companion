"""Concrete private PhotoKit source leases for the existing RenderExecutor.

An operator grants one exact saved plan/request. Acquisition uses the shared
policy and current Photos representation, not previews or an original export.
No grant survives restart; buffer reservations survive until actual cleanup.
"""
import base64
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import time

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal, Any

try:
    from .render_executor import RenderExecutor, RenderDeferred, probe, file_digest
    from .render_request import build_render_request, PROFILE
    from .render_plan import digest
    from .multitrack_render import build_track_render_plan
except ImportError:
    from render_executor import RenderExecutor, RenderDeferred, probe, file_digest
    from render_request import build_render_request, PROFILE
    from render_plan import digest
    from multitrack_render import build_track_render_plan

TOKEN = r'[a-f0-9]{48}'
SOURCE_PARTIAL = 'source.mov.partial'
SOURCE_VERIFIED = 'source.mov'
CHUNK = 512 * 1024
JIT_CHUNK = 2 * 1024 * 1024
LEASE_SECONDS = 180
TRANSFER_IDLE_SECONDS = 45
GRANT_SECONDS = 1800
BUFFER_TABLE = """CREATE TABLE IF NOT EXISTS render_source_buffers(
    id TEXT PRIMARY KEY, root TEXT NOT NULL, reserved INTEGER NOT NULL,
    owner TEXT NOT NULL, acquisition TEXT)"""


class Confirm(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    plan_id: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirmed: bool


class ManagedSourceApproval(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    asset_id: str = Field(pattern=r'^[a-f0-9]{64}$')
    revision: str = Field(min_length=1,max_length=200)

class CompositionConfirm(Confirm):
    mode: Literal['source_transfer','native_local','native_managed'] = 'source_transfer'
    managed_sources: list[ManagedSourceApproval] = Field(default_factory=list)
    managed_confirmed: bool = False
    managed_max_source_bytes: int = Field(default=0,ge=0,le=256*1024**2)
    # The operator supplies a cumulative ceiling; the live policy imposes the
    # tighter rolling budget. The default grants no bytes.
    managed_total_bytes: int = Field(default=0,ge=0,le=2**53-1)


class TrackConfirm(CompositionConfirm):
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')


class ResumeConfirm(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    plan_id:str=Field(pattern=r'^[a-f0-9]{64}$')
    grant_id:str=Field(pattern=r'^[a-f0-9]{48}$')
    confirmed:bool


class NativeClaim(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    native_local: bool = False
    native_multitrack: bool = False
    native_managed: bool = False
    jit_source_transfer: bool = False


class Chunk(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, hide_input_in_errors=True)
    offset: int = Field(ge=0)
    data: str = Field(min_length=1, max_length=4*((JIT_CHUNK+2)//3))


class FailureReceipt(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    reason: str = Field(default='unavailable',max_length=100,pattern=r'^[a-z0-9_:-]+$')
    phase: str|None = Field(default=None,max_length=40,pattern=r'^[a-z0-9_]+$')
    acquisition_id: str|None = Field(default=None,pattern=r'^[a-f0-9]{48}$')
    operation: str|None = Field(default=None,max_length=40,pattern=r'^[a-z0-9_]+$')
    status: int|None = Field(default=None,ge=0,le=599)
    elapsed_ms: int|None = Field(default=None,ge=0,le=3600000)
    confirmed_bytes: int|None = Field(default=None,ge=0,le=1073741824)
    reconciliation: str|None = Field(default=None,max_length=40,pattern=r'^[a-z0-9_]+$')


class FidelityFrame(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    offset_us:int=Field(ge=0)
    source_actual_us:int=Field(ge=0)
    output_actual_us:int=Field(ge=0)
    rgb_mae_ppm:int=Field(ge=0,le=1000000)
    source_requested_us:int|None=Field(default=None,ge=0)
    output_requested_us:int|None=Field(default=None,ge=0)
    source_mapped_output_us:int|None=Field(default=None,ge=0)
    channel_mae_ppm:list[int]|None=Field(default=None,min_length=3,max_length=3)
    source_mean_rgb:list[int]|None=Field(default=None,min_length=3,max_length=3)
    output_mean_rgb:list[int]|None=Field(default=None,min_length=3,max_length=3)
    border_mae_ppm:int|None=Field(default=None,ge=0,le=1000000)
    center_mae_ppm:int|None=Field(default=None,ge=0,le=1000000)
    source_geometry:dict[str,Any]|None=None
    output_geometry:dict[str,Any]|None=None


class FidelityAudio(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    state:Literal['insufficient','silent','mismatch','ambiguous','matched','removed','no_track']
    offset_us:int=Field(ge=0)
    duration_us:int=Field(ge=0,le=1200000)
    correlation_ppm:int|None=Field(default=None,ge=-1000000,le=1000000)
    lag_us:int|None=Field(default=None,ge=-80000,le=80000)
    rms_ratio_ppm:int|None=Field(default=None,ge=0,le=10000000)
    peak_margin_ppm:int|None=Field(default=None,ge=0,le=2000000)


class FidelitySegment(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    asset_id:str=Field(pattern=r'^[a-f0-9]{64}$')
    revision:str=Field(min_length=1,max_length=200)
    source_start_us:int=Field(ge=0)
    timeline_start_us:int=Field(ge=0)
    duration_us:int=Field(gt=0,le=120000000)
    role:Literal['picture','dialogue']|None=None
    frames:list[FidelityFrame]=Field(max_length=3)
    audio:FidelityAudio|None=None
    source_stream:dict[str,Any]|None=None
    output_stream:dict[str,Any]|None=None


class FidelityEvidence(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    schema_version:Literal[1,2]
    method:Literal['native_decoded_interval_samples_v1','native_independent_tracks_v2']
    segments:list[FidelitySegment]=Field(min_length=1,max_length=32)


def bound_fidelity(evidence,manifest,artifact_hash):
    """Revalidate sample identity and derive acceptance, not native success flags."""
    independent=manifest.get('schema_version')==2
    if (evidence.schema_version,evidence.method)!=((2,'native_independent_tracks_v2') if independent else (1,'native_decoded_interval_samples_v1')):
        raise ValueError('Native fidelity contract changed')
    intervals=[(s,'picture' if independent else None) for s in manifest['segments']]
    if independent:intervals.extend((s,'dialogue') for s in manifest['dialogue_segments'])
    if len(evidence.segments)!=len(intervals):
        raise ValueError('Native fidelity segment count changed')
    states=[]
    for row,(seg,role) in zip(evidence.segments,intervals):
        if row.role!=role or len(row.frames)!=(0 if role=='dialogue' else 3) or (row.audio is None)!=(role=='picture'):
            raise ValueError('Native fidelity track role changed')
        if (row.asset_id,row.revision,row.source_start_us,row.timeline_start_us,row.duration_us)!=(
                seg['source']['asset_id'],seg['source']['revision'],seg['source_start_us'],
                seg['timeline_start_us'],seg['duration_us']):
            raise ValueError('Native fidelity source interval changed')
        if (row.source_stream is None)!=(row.output_stream is None):
            raise ValueError('Incomplete bounded stream diagnostic')
        for i,frame in enumerate(row.frames,1):
            diagnostic_fields=('source_requested_us','output_requested_us','source_mapped_output_us',
                'channel_mae_ppm','source_mean_rgb','output_mean_rgb','border_mae_ppm',
                'center_mae_ppm','source_geometry','output_geometry')
            flags=[getattr(frame,key) is not None for key in diagnostic_fields]
            if any(flags) or row.source_stream is not None:
                if not independent or role!='picture' or not all(flags) or row.source_stream is None:
                    raise ValueError('Incomplete bounded picture diagnostic')
                mapped=row.source_start_us+frame.output_actual_us-row.timeline_start_us
                if (frame.output_requested_us!=row.timeline_start_us+frame.offset_us
                        or frame.source_requested_us!=mapped or frame.source_mapped_output_us!=mapped
                        or abs(frame.source_actual_us-mapped)>50000):
                    raise ValueError('Picture diagnostic mapping changed')
                if (any(type(x) is not int or not 0<=x<=1000000 for x in frame.channel_mae_ppm)
                        or any(type(x) is not int or not 0<=x<=255 for x in frame.source_mean_rgb+frame.output_mean_rgb)
                        or abs(sum(frame.channel_mae_ppm)/3-frame.rgb_mae_ppm)>2):
                    raise ValueError('Invalid bounded picture metrics')
                geometry_keys={'decoded_width','decoded_height','sample_width','sample_height',
                    'content_width_milli','content_height_milli','comparison_space'}
                for geometry in (frame.source_geometry,frame.output_geometry):
                    if (set(geometry)!=geometry_keys or geometry['comparison_space']!='sRGB_8bit_contain'
                            or any(type(geometry[k]) is not int or not 1<=geometry[k]<=32768000
                                   for k in geometry_keys-{'comparison_space'})):
                        raise ValueError('Invalid bounded picture geometry')
                if (frame.source_geometry['sample_width']!=frame.output_geometry['sample_width']
                        or frame.source_geometry['sample_height']!=frame.output_geometry['sample_height']):
                    raise ValueError('Picture diagnostic sample geometry changed')
                stream_keys={'natural_width_milli','natural_height_milli','oriented_width_milli',
                    'oriented_height_milli','transform_ppm','primaries','transfer','matrix'}
                for stream in (row.source_stream,row.output_stream):
                    if (set(stream)!=stream_keys
                            or any(type(stream[k]) is not int or not 1<=stream[k]<=32768000
                                for k in ('natural_width_milli','natural_height_milli','oriented_width_milli','oriented_height_milli'))
                            or type(stream['transform_ppm']) is not list or len(stream['transform_ppm'])!=6
                            or any(type(n) is not int or abs(n)>32768000000 for n in stream['transform_ppm'])
                            or any(stream[k] is not None and (type(stream[k]) is not str or len(stream[k])>80)
                                for k in ('primaries','transfer','matrix'))):
                        raise ValueError('Invalid bounded stream metadata')
            offset=row.duration_us*i//4
            if (frame.offset_us!=offset or abs(frame.source_actual_us-row.source_start_us-offset)>50000
                    or abs(frame.output_actual_us-row.timeline_start_us-offset)>50000
                    or not row.source_start_us<=frame.source_actual_us<row.source_start_us+row.duration_us
                    or not row.timeline_start_us<=frame.output_actual_us<row.timeline_start_us+row.duration_us):
                raise ValueError('Native fidelity sample outside exact interval')
            states.append('matched' if frame.rgb_mae_ppm<=80000 and
                abs((frame.source_actual_us-row.source_start_us)-(frame.output_actual_us-row.timeline_start_us))<=50000
                else 'mismatch')
        a=row.audio
        if role=='picture':continue
        if role=='dialogue' and a.state in ('removed','no_track'):
            raise ValueError('Native dialogue evidence missing')
        legacy_length=min(1200000,row.duration_us//2)
        length=legacy_length
        if role=='dialogue' and length<240000 and row.duration_us>=280000:
            length=min(400000,row.duration_us-40000)
        metrics=[a.correlation_ppm,a.lag_us,a.rms_ratio_ppm,a.peak_margin_ppm]
        # Older v2 workers may report their shorter window as insufficient,
        # but cannot claim a passing measurement from that window.
        legacy_insufficient=(length!=legacy_length and a.state=='insufficient'
            and all(x is None for x in metrics)
            and (a.duration_us,a.offset_us)==(legacy_length,(row.duration_us-legacy_length)//2))
        if not legacy_insufficient and (a.duration_us,a.offset_us)!=(length,(row.duration_us-length)//2):
            raise ValueError('Native fidelity audio window changed')
        if role=='dialogue' and length<240000 and (a.state!='insufficient' or any(x is not None for x in metrics)):
            raise ValueError('Native dialogue window too short for fidelity')
        if a.state in ('matched','ambiguous') or any(x is not None for x in metrics):
            if any(x is None for x in metrics):
                raise ValueError('Incomplete native fidelity audio metrics')
            state=('mismatch' if a.correlation_ppm<900000 or abs(a.lag_us)>40000
                   or not 500000<=a.rms_ratio_ppm<=2000000 else
                   'ambiguous' if a.peak_margin_ppm<10000 else 'matched')
            if a.state!=state:raise ValueError('Native fidelity audio state mismatch')
        if (manifest['audio']=='remove') != (a.state=='removed'):
            raise ValueError('Native fidelity audio policy changed')
        states.append(a.state)
    status='mismatch' if 'mismatch' in states else (
        'sampled_match' if all(x in ('matched','removed','no_track') for x in states) else 'inconclusive')
    return {**evidence.model_dump(exclude_none=True),'status':status,
            'artifact_sha256':artifact_hash,'verification':'authenticated_native_measurement'}


class Complete(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    native_copy_removed: bool
    source_hashes: dict[str,str] | None = Field(default=None,max_length=12)
    fidelity: FidelityEvidence|None=None


def request_for(plan):
    if plan['plan'].get('kind') == 'editorial_multitrack_render':
        return digest({'kind': 'multitrack_render_request', 'plan_id': plan['plan_id']})
    return build_render_request(plan, plan['plan_id'], PROFILE,
        'sidecar_vtt' if plan['plan']['captions'] else 'none', True)['request_id']


def intervals_for(plan):
    result = {}
    for segment in plan['plan']['segments'] + plan['plan'].get('dialogue_segments', []):
        source = segment['source']
        interval = segment['source_interval']
        identity = (source['asset_id'], source['revision'])
        result.setdefault(identity, set()).add((interval['start'], interval['end']))
    if not result or len({a for a, _ in result}) != len(result):
        raise ValueError('Ambiguous render source revisions')
    return {identity: tuple(sorted(intervals)) for identity, intervals in result.items()}


@dataclass
class Lease:
    key: str
    scope: dict
    owner: str
    local: str
    acquisition: dict
    path: Path
    check: object
    expires: float
    expected_duration: float
    state: str = 'queued'
    received: int = 0
    checksum: object = field(default_factory=hashlib.sha256)
    native_output: bool = False
    maximum: int = 0
    source_hashes: dict = field(default_factory=dict)
    failure_reason: str = 'unavailable'
    fidelity: dict|None=None
    jit: bool=False
    deferred_until: float|None=None
    deferred_reason: str='rolling_acquisition_quota'
    io_lock: object = field(
        default_factory=threading.RLock,
        repr=False,
        compare=False
    )
    # Phase clocks are monotonic; expires is the immutable resource cap.
    authorization_deadline: float|None=None
    queue_deadline: float|None=None
    acquisition_deadline: float|None=None
    transfer_deadline: float|None=None
    idle_deadline: float|None=None
    execution_deadline: float|None=None
    deadline_phase: str='queue'

    def deadline_failure(self, now: float) -> str|None:
        """Return the first expired applicable clock without extending any grant."""
        clocks=[('authorization',self.authorization_deadline),('lease',self.expires)]
        phases={
            'queue': [('queue',self.queue_deadline)],
            'acquisition': [('acquisition',self.acquisition_deadline)],
            'transfer': [('transfer',self.transfer_deadline),('idle',self.idle_deadline)],
            'execution': [('execution',self.execution_deadline)],
        }
        if self.deadline_phase not in phases:
            return 'invalid deadline phase'
        clocks.extend(phases[self.deadline_phase])
        for name,deadline in clocks:
            if deadline is not None and now>=deadline:
                return name
        return None


class PhotoKitRenderSources:
    def __init__(self, native, root, output):
        self.native = native
        self.r = native.r
        self.acquisition = native.acquisition
        self.lock = threading.RLock()
        self.sessions = {}
        self.workers = {}
        self.native_workers = {}
        self.multitrack_workers = {}
        self.managed_workers = {}
        self.jit_workers = {}
        self.grant = None
        root = Path(root)
        if not root.is_absolute() or root.is_symlink():
            raise ValueError('Private absolute render spool required')
        root.mkdir(mode=0o700, exist_ok=True)
        self.root = root.resolve(strict=True)
        if not self.root.is_dir() or self.root.stat().st_mode & 0o077:
            raise ValueError('Render spool must be private')
        for served in [Path(output), *(Path(value) for value in self.r.sources().values())]:
            served = served.resolve()
            if self.root.is_relative_to(served) or served.is_relative_to(self.root):
                raise ValueError('Render source spool must be outside served storage')
        with self.r.db() as db:
            db.execute(BUFFER_TABLE)
            db.execute("""CREATE TABLE IF NOT EXISTS render_source_outcomes(
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, asset TEXT NOT NULL,
                revision TEXT NOT NULL, acquisition TEXT, state TEXT NOT NULL,
                receipt TEXT, failure TEXT, updated REAL NOT NULL)""")
            # Execution authority never survives a process restart.
            db.execute("UPDATE render_source_outcomes SET state='interrupted',updated=? WHERE state='pending'",(time.time(),))
            self._prune_outcomes(db)
            old = db.execute('SELECT id,owner,acquisition FROM render_source_buffers WHERE root=?',
                             (str(self.root),)).fetchall()
        for key, owner, acquisition in old:
            self._release(key, owner, acquisition, 0, 'failed')
        # The process can die between private-file creation and ledger commit.
        # Reclaim only exact source buffer identities with no unknown contents.
        for entry in self.root.iterdir():
            if not re.fullmatch(TOKEN, entry.name) or entry.is_symlink() or not entry.is_dir():
                raise ValueError('Unexpected private source spool entry')
            self._remove_source_directory(entry)

    @staticmethod
    def _prune_outcomes(db):
        # Keep bounded terminal evidence; never evict an active session.
        db.execute("DELETE FROM render_source_outcomes WHERE state!='pending' AND updated<?",(time.time()-86400,))
        db.execute("""DELETE FROM render_source_outcomes WHERE id IN
            (SELECT id FROM render_source_outcomes WHERE state!='pending'
             ORDER BY updated DESC LIMIT -1 OFFSET 4096)""")

    def _outcome(self, owner, key):
        with self.r.db() as db:
            return db.execute("""SELECT acquisition,state,receipt,failure FROM render_source_outcomes
                WHERE id=? AND owner=?""",(key,owner)).fetchone()

    @staticmethod
    def _receipt_identity(body):
        return hashlib.sha256(body.model_dump_json().encode()).hexdigest()

    def _record_ready(self, db, lease, body):
        changed=db.execute("""UPDATE render_source_outcomes SET state='ready',receipt=?,updated=?
            WHERE id=? AND owner=? AND state='pending'""",
            (self._receipt_identity(body),time.time(),lease.key,lease.owner))
        if changed.rowcount!=1:raise ValueError('Source outcome is not pending')

    def _remove_source_directory(self, directory):
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError('Private source directory changed')

        entries = list(directory.iterdir())
        for entry in entries:
            if (
                entry.name not in (SOURCE_PARTIAL, SOURCE_VERIFIED)
                or entry.is_symlink()
                or not entry.is_file()
            ):
                raise ValueError('Unexpected private source buffer entry')

        for entry in entries:
            entry.unlink()

        directory.rmdir()

    def _source(self, db, identity, owner=None, local=None):
        asset, revision = identity
        sql = """SELECT n.agent_id,n.local_id,json_extract(n.payload,'$.duration')
            FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
            JOIN media_assets a ON a.id=n.asset_id AND a.revision=? AND a.source='apple_photos'
            WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision
            AND json_extract(n.payload,'$.media_type')='video'
            AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id
              AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)"""
        args = [revision, asset]
        if owner is not None:
            sql += ' AND n.agent_id=? AND n.local_id=?'
            args += [owner, local]
        else:
            sql += ' AND g.last_seen>?'
            args.append(time.time()-120)
        return db.execute(sql+' ORDER BY g.last_seen DESC', args).fetchall()

    def _current_track_report(self,db,plan):
        p=plan['plan'];revision=p['composition_revision']
        if p.get('kind')!='editorial_multitrack_render':
            raise ValueError('Current multitrack draft required')
        current=db.execute('SELECT current_revision FROM editorial_track_drafts WHERE id=?',(p['draft_id'],)).fetchone()
        if not current or current[0]!=revision:
            raise ValueError('Current track draft revision changed')
        draft=self.native.production._read_track_revision(db,p['draft_id'],revision)
        if draft['content'].get('profile')!='personal_story' or p.get('splice_review'):
            raise ValueError('Current personal non-splice draft required')
        if build_track_render_plan(draft,p['output'])['plan_id']!=plan['plan_id']:
            raise ValueError('Current track render plan changed')
        return p

    def _current_staging_report(self,db,plan):
        if plan['plan'].get('kind')=='editorial_multitrack_render':
            return self._current_track_report(db,plan)
        p=plan['plan']
        current=db.execute('SELECT current_revision FROM compositions WHERE id=?',(p['composition_id'],)).fetchone()
        if p.get('destination')!='personal' or not current or current[0]!=p['composition_revision']:
            raise ValueError('Current personal composition required')
        if self.native.production._render_plan(db,p['composition_revision'])['plan_id']!=plan['plan_id']:
            raise ValueError('Current composition render plan changed')
        return p

    def _native_report(self,db,plan):
        p=plan['plan'];revision=p['composition_revision']
        if p.get('kind')!='editorial_multitrack_render':
            if len(p['segments'])>12:raise ValueError('Native composition exceeds bounded timeline')
            report,_=self.native.production._playback_snapshot(db,revision,time.time())
            if report['manifest']['plan_id']!=plan['plan_id']:
                raise ValueError('Current composition manifest changed')
            return report
        p=self._current_track_report(db,plan)
        segments=p['segments'];dialogue=p['dialogue_segments']
        if not 0<p['duration']<=120000000 or len(segments)+len(dialogue)>32 or len(intervals_for(plan))>12:
            raise ValueError('Native track render exceeds bounded timeline')
        def interval(s):
            return {'source':s['source'],'source_start_us':s['source_interval']['start'],
                'source_end_us':s['source_interval']['end'],'timeline_start_us':s['timeline_start'],'duration_us':s['duration']}
        # Captions remain exact plan-bound sidecar data, not native playback cues.
        manifest={'schema_version':2,'surface':'native_apple_render','network_allowed':False,
            'composition_revision':revision,'plan_id':plan['plan_id'],'duration_us':p['duration'],'rate':1000000,
            'canvas':{k:p['output'][k] for k in ('width','height','fit')},'audio':p['audio'],
            'segments':[interval(s) for s in segments],'dialogue_segments':[interval(s) for s in dialogue],'captions':[]}
        return {'manifest':manifest,'manifest_id':digest(manifest)}

    def issue(self, plan, confirmed, mode='source_transfer', approval=None):
        if confirmed is not True:
            raise PermissionError('Explicit render source transfer authorization required')
        if mode not in ('source_transfer','native_local','native_managed'):
            raise ValueError('Unsupported render execution mode')
        multitrack=plan['plan'].get('kind')=='editorial_multitrack_render'
        if mode in ('native_local','native_managed') and not multitrack and plan['plan'].get('destination')!='personal':
            raise ValueError('Native local encoding requires a personal composition')
        intervals = intervals_for(plan)
        with self.lock, self.r.db() as db:
            if (self.grant and self.grant['state']=='issued'
                    and self.grant['expires']<=time.monotonic()):
                self.grant=None
            if self.sessions or (self.grant and
                    (self.grant['state'] in ('issued','executing') or self.grant['job_id'] is not None)):
                raise ValueError('Another render execution grant is active')
            cap = self.acquisition.read(db)
            if not self.acquisition.enabled(db) or self.native.maintenance:
                raise PermissionError('Shared acquisition capability unavailable')
            native_mode=mode in ('native_local','native_managed')
            approved=set()
            # Explicit managed confirmation on a non-splice track transfer
            # opts into the existing bounded interval-staging executor.
            jit=bool(mode=='source_transfer' and approval and approval.managed_confirmed)
            if jit:
                if plan['plan'].get('splice_review'):
                    raise ValueError('JIT transfer requires a non-splice plan')
                # The bridge stages one exact source at a time. Native encoder
                # timeline limits do not apply to this different execution path.
                self._current_staging_report(db,plan)
            if (mode=='source_transfer' and not jit
                    and (len(intervals)>12 or not multitrack and len(plan['plan']['segments'])>12)):
                raise ValueError('Large compositions require sequential staging authorization')
            if mode=='native_managed' or jit:
                if not approval or not approval.managed_confirmed:
                    raise PermissionError('Separate exact managed acquisition confirmation required')
                if not cap['policy']['unmetered_only']:
                    raise PermissionError('Managed native acquisition requires unmetered policy')
                approved={(s.asset_id,s.revision) for s in approval.managed_sources}
                maximum=approval.managed_max_source_bytes
                total=approval.managed_total_bytes
                if (not approved or len(approved)!=len(approval.managed_sources)
                        or not approved.issubset(intervals)
                        or not 8*1024**2<=maximum<=cap['policy']['max_source_bytes']
                        or not maximum<=total<=2**53-1):
                    raise ValueError('Managed source scope or budget is invalid')
            elif approval and (approval.managed_sources or approval.managed_confirmed):
                raise ValueError('Managed acquisition requires its own execution mode')
            common = None
            locations = {}
            for identity, spans in intervals.items():
                rows = [(a,l,d) for a,l,d in self._source(db, identity)
                        if time.monotonic()-self.workers.get(a,float('-inf'))<120]
                eligible = {a:l for a,l,duration in rows if type(duration) in (int,float)
                            and max(b for _,b in spans)<=duration*1e6+1
                            and duration<=cap['policy']['max_source_seconds']
                            and (not native_mode or time.monotonic()-self.native_workers.get(a,float('-inf'))<120)
                            and (mode!='native_managed' or time.monotonic()-self.managed_workers.get(a,float('-inf'))<120)
                            and (not native_mode or not multitrack or time.monotonic()-self.multitrack_workers.get(a,float('-inf'))<120)
                            and (not jit or time.monotonic()-self.jit_workers.get(a,float('-inf'))<120)}
                if not eligible:
                    raise ValueError('Current eligible Photos source unavailable')
                common = set(eligible) if common is None else common & set(eligible)
                locations[identity]=eligible
            if (native_mode or jit) and not common:
                raise ValueError('No common qualified native provider for all exact sources')
            if native_mode:
                self._native_report(db,plan)
            owner=sorted(common)[0] if native_mode or jit else None
            bound={identity:(owner,locations[identity][owner]) for identity in intervals} if owner else {}
            grant = {'id': secrets.token_hex(24), 'plan_id': plan['plan_id'],
                     'request_id': request_for(plan), 'revision': plan['plan']['composition_revision'],
                     'intervals': intervals, 'agents': bound, 'epoch': cap['epoch'],
                     'mode':mode, 'jit':jit,'native_owner':owner,'native_plan':plan if native_mode or jit else None,
                     'managed_approved':approved,'managed_attempts':{},
                     'managed_total':approval.managed_total_bytes if mode=='native_managed' or jit else 0,
                     'managed_maximum':approval.managed_max_source_bytes if mode=='native_managed' or jit else 0,
                     'managed_reserved':0,
                     'expires': time.monotonic()+GRANT_SECONDS, 'state': 'issued', 'job_id': None}
            self.grant = grant
            return {'grant_id': grant['id'], 'plan_id': grant['plan_id'], 'request_id': grant['request_id'],
                    'revision': grant['revision'], 'expires_in': GRANT_SECONDS,
                    'source_count': len(intervals), 'temporary_processing_copy': mode=='source_transfer',
                    'mode':mode, 'jit_source_transfer':jit,'network_allowed':mode in ('source_transfer','native_managed'),
                    'publication_allowed': False, 'original_modification_allowed': False}

    def _valid(self, plan_id, request_id, state):
        import logging

        def reject(reason):
            logging.getLogger(__name__).warning(
                'render_authority_rejected reason=%s '
                'plan_id=%s request_id=%s expected_state=%s',
                reason, plan_id, request_id, state)
            return False

        g = self.grant

        if not g:
            return reject('grant_missing')

        if g['state'] != state:
            return reject('grant_state_changed')

        if (g['plan_id'],g['request_id']) != (plan_id,request_id):
            return reject('grant_identity_changed')

        if g['expires'] <= time.monotonic():
            return reject('grant_expired')

        if self.native.maintenance:
            return reject('maintenance_active')

        with self.r.db() as db:
            cap = self.acquisition.read(db)

            if cap['epoch'] != g['epoch']:
                return reject('acquisition_epoch_changed')

            if not self.acquisition.enabled(db):
                return reject('acquisition_disabled')

            if g['mode'] in ('native_local','native_managed') or g.get('jit'):
                try:
                    if g.get('jit'):self._current_staging_report(db,g['native_plan'])
                    else:self._native_report(db,g['native_plan'])
                except ValueError:
                    return reject('native_plan_changed')

            for pair,acquisition in g.get('managed_attempts',{}).items():
                if not (
                    self.acquisition.active_in(
                        db,g['native_owner'],acquisition)
                    or self._managed_released(
                        db,g,pair,acquisition)
                ):
                    return reject('managed_acquisition_inactive')

            for identity, spans in g['intervals'].items():
                bound = g['agents'].get(identity)
                rows = (
                    self._source(db,identity,*bound)
                    if bound else self._source(db,identity)
                )

                if not any(
                    type(d) in (int,float)
                    and max(b for _,b in spans)<=d*1e6+1
                    and d<=cap['policy']['max_source_seconds']
                    for _,_,d in rows
                ):
                    return reject('source_identity_or_duration_changed')

        return True

    @staticmethod
    def _managed_released(db,grant,pair,acquisition):
        # An authenticated positive cleanup receipt ends storage residency,
        # not the exact source grant or its cumulative acquisition charge.
        return bool(db.execute("""SELECT 1 FROM acquisition_leases
            WHERE id=? AND owner=? AND asset=? AND revision=? AND epoch=?
            AND purpose='native_render' AND state='completed' AND actual>0""",
            (acquisition,grant['native_owner'],*pair,grant['epoch'])).fetchone())

    def reserve_managed(self, owner, key, identity):
        """Reserve once for an explicitly approved source of this executing job."""
        with self._locked_lease(owner, key):
            with self.lock:
                lease=self._active(owner,key)
                g=self.grant
                pair=(identity.asset_id,identity.revision)
                jit=bool(g and g.get('jit') and lease.jit and not lease.native_output
                         and lease.state=='claimed' and lease.received==0 and not lease.acquisition
                         and pair==(lease.scope['asset_id'],lease.scope['revision']))
                if (not g or not (jit or (lease.native_output and g['mode']=='native_managed'))
                        or g['native_owner']!=owner or pair not in g['managed_approved']
                        or pair in g['managed_attempts']):
                    raise PermissionError('Exact unused managed source approval required')
                with self.r.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    if not self._source(db,pair,*g['agents'][pair]):
                        raise ValueError('Managed source revision changed')
                    # Native originals are acquired sequentially. Retained copies remain
                    # on the shared storage ledger until their cleanup is acknowledged.
                    charged=0
                    for previous_pair,previous in g['managed_attempts'].items():
                        row=db.execute('SELECT state,reserved,actual FROM acquisition_leases WHERE id=?',(previous,)).fetchone()
                        retained=bool(row and row[0]=='retained' and self.acquisition.active_in(db,owner,previous))
                        if not retained and not self._managed_released(db,g,previous_pair,previous):
                            raise ValueError('Previous managed acquisition has not completed')
                        # Retained copies still occupy their full reservation.
                        # A completed receipt may release the unused portion;
                        # its actual bytes remain charged to this grant.
                        charged+=row[1] if retained else row[2]
                    if jit:
                        charged=self.acquisition.render_charged(db,g['job_id'])
                    maximum=min(g['managed_maximum'],g['managed_total']-charged)
                    if maximum<8*1024**2:
                        if jit:
                            lease.deferred_until=0
                            lease.deferred_reason='authorization_exhausted'
                            raise HTTPException(403,{'reason':'authorization_exhausted'})
                        raise ValueError('Managed acquisition total exceeded')
                    reservation=self.acquisition.reserve(db,owner,*pair,'native_render',maximum_bytes=maximum)
                    if not reservation:
                        retry=self.acquisition.quota_retry_at(db,maximum)
                        if jit and retry is not None:
                            lease.deferred_until=retry
                            raise HTTPException(429,{'reason':'rolling_acquisition_quota','retry_at':retry})
                        if jit and self.acquisition.capacity_busy(db,maximum):
                            lease.deferred_until=0
                            lease.deferred_reason='acquisition_capacity'
                            raise HTTPException(409,{'reason':'acquisition_capacity'})
                        raise ValueError('Shared acquisition admission unavailable')
                    if jit:
                        db.execute('INSERT INTO render_managed_charges VALUES(?,?,?,?)',
                                   (g['job_id'],reservation['id'],*pair))
                        updated=db.execute('UPDATE render_source_buffers SET acquisition=? WHERE id=? AND owner=? AND acquisition IS NULL',
                                           (reservation['id'],key,owner))
                        if updated.rowcount!=1:raise ValueError('Missing JIT transfer buffer reservation')
                        updated=db.execute("""UPDATE render_source_outcomes SET acquisition=?,updated=?
                            WHERE id=? AND owner=? AND state='pending' AND acquisition IS NULL""",
                            (reservation['id'],time.time(),key,owner))
                        if updated.rowcount!=1:raise ValueError('Missing source outcome')
                if jit:lease.acquisition=reservation
                g['managed_attempts'][pair]=reservation['id']
                g['managed_reserved']=charged+reservation['max_source_bytes']
                return reservation

    def authorize(self, plan_id, request_id):
        with self.lock:
            return self._valid(plan_id, request_id, 'executing')

    def begin(self, plan, confirmed, submit, mode='source_transfer'):
        if confirmed is not True:
            raise ValueError('Explicit render confirmation required')
        pair = (plan['plan_id'], request_for(plan))
        with self.lock:
            if not self._valid(*pair, 'issued') or self.grant['mode']!=mode:
                raise PermissionError('Separate exact render execution grant required')
            grant = self.grant
            grant['state'] = 'executing'
            try:
                job = submit()
                grant['job_id'] = job['job_id']
                if job['state'] in ('completed','failed','cancelled'):
                    self.grant = None
                return job
            except BaseException:
                self.grant = None
                raise

    def retire(self, plan_id, request_id):
        with self.lock:
            g = self.grant
            if g and (g['plan_id'],g['request_id'])==(plan_id,request_id):
                self.grant = None

    def revoke(self, key):
        with self.lock:
            if not self.grant or self.grant['id'] != key:
                raise ValueError('Render grant unavailable')
            self.grant['state'] = 'revoked'
            return {'revoked': True}

    def _release(self, key, owner, acquisition, actual, state):
        if not re.fullmatch(TOKEN,key):
            raise ValueError('Invalid private render buffer identity')
        path = self.root/key
        if path.is_symlink():
            raise ValueError('Render source directory changed')
        if path.exists():
            # Remove only recognized private source artifacts.
            self._remove_source_directory(path)
        # An unacknowledged native failure retains its reservation until expiry.
        if acquisition and state in ('completed','unused'):
            self.acquisition.finish(owner, acquisition, actual, state)
        with self.r.db() as db:
            db.execute('DELETE FROM render_source_buffers WHERE id=? AND root=?',(key,str(self.root)))

    def _assert_source_available(self, identity):
        # Caller holds self.lock. Failed and ready sessions
        # retain ownership until their cleanup completes.
        for existing in self.sessions.values():
            if existing.native_output:
                continue
            existing_identity = (
                existing.scope.get('asset_id'),
                existing.scope.get('revision'),
            )
            if existing_identity == identity:
                raise ValueError(
                    'Source revision already has an active buffer owner'
                )

    @contextmanager
    def resolve(self, scope, check):
        identity = (scope['asset_id'],scope['revision'])
        key = secrets.token_hex(24)
        lease = None
        # Wait for an existing acquisition to drain, not for daily quota renewal.
        # Never sleep while holding the source lock or SQLite writer transaction.
        deadline = time.monotonic() + LEASE_SECONDS + 5
        while lease is None:
            with self.lock:
                check()
                g = self.grant
                if (not g or g['mode']!='source_transfer' or g['revision']!=scope['composition_revision']
                        or (g['plan_id'],g['request_id'])!=(scope['plan_id'],scope['request_id'])
                        or g['intervals'].get(identity)!=scope['intervals_us']
                        or g['job_id']!=scope['job_id']):
                    raise PermissionError('Source outside exact execution grant')

                # A source revision has one exclusive private-buffer
                # owner until its physical cleanup succeeds.
                self._assert_source_available(identity)

                with self.r.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    cap = self.acquisition.read(db)['policy']
                    jit=bool(g.get('jit'))
                    rows=self._source(db,identity,*g['agents'][identity]) if jit else self._source(db,identity)
                    candidates = [(a,l,d) for a,l,d in rows
                                  if time.monotonic()-self.workers.get(a,float('-inf'))<120
                                  and (not jit or time.monotonic()-self.jit_workers.get(a,float('-inf'))<120)
                                  and type(d) in (int,float) and max(b for _,b in scope['intervals_us'])<=d*1e6+1]
                    if not candidates:
                        raise ValueError('No current render-capable Photos agent')
                    owner, local, duration = candidates[0]
                    maximum = cap['max_source_bytes']
                    # JIT reserves only bridge staging initially. The worker
                    # must try local originals with the network disabled.
                    acquisition = {} if jit else self.acquisition.reserve(db,owner,*identity,'render_source')
                    if jit:
                        self.acquisition.reserve_buffer(db,key,self.root,maximum,owner)
                    elif not acquisition:
                        active = db.execute("SELECT 1 FROM acquisition_leases WHERE state='active' AND expires>? LIMIT 1",
                                            (time.time(),)).fetchone()
                        if not active or time.monotonic() >= deadline:
                            raise ValueError('Shared acquisition resource admission unavailable')
                    else:
                        self.acquisition.reserve_buffer(db,key,self.root,maximum,owner,acquisition['id'])
                if jit or acquisition:
                    try:
                        directory = self.root/key
                        directory.mkdir(mode=0o700)
                        path = directory/SOURCE_PARTIAL
                        fd = os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
                        os.close(fd)
                        with self.r.db() as db:
                            self._prune_outcomes(db)
                            db.execute("""INSERT INTO render_source_outcomes
                                (id,owner,asset,revision,acquisition,state,updated)
                                VALUES(?,?,?,?,?,'pending',?)""",
                                (key,owner,*identity,acquisition.get('id'),time.time()))
                        lease = Lease(key,dict(scope),owner,local,acquisition,path,check,
                                      time.monotonic()+min(LEASE_SECONDS,acquisition.get('expires_in',LEASE_SECONDS)),duration,
                                      maximum=maximum,jit=jit,
                                      authorization_deadline=g['expires'],
                                      queue_deadline=time.monotonic()+LEASE_SECONDS)
                        self.sessions[key] = lease
                        g['agents'][identity]=(owner,local)
                    except BaseException:
                        self._release(key,owner,acquisition.get('id'),0,'unused')
                        raise
            if lease is None:
                time.sleep(.25)
        try:
            while True:
                with lease.io_lock, self.lock:
                    # Preserve terminal evidence before checking
                    # authority for further execution.
                    if lease.deferred_until is not None:
                        raise RenderDeferred(lease.deferred_until,lease.deferred_reason)
                    if lease.state=='failed':
                        raise ValueError('Native render source failed: '+lease.failure_reason)
                    check()
                    if lease.state=='ready':
                        break
                    if (expired:=lease.deadline_failure(time.monotonic())):
                        raise ValueError(f'Native render source expired: phase={expired}, state={lease.state}, '
                                         f'received_bytes={lease.received}')
                time.sleep(.2)
            # Verify the retained file, not just the native claim or container header.
            if lease.path.stat().st_size!=lease.received or file_digest(lease.path)!=lease.checksum.hexdigest():
                raise ValueError('Received render source content changed')
            measured=probe(lease.path)
            videos=[stream for stream in measured['streams'] if stream['codec_type']=='video']
            duration=float(measured['format']['duration'])
            if len(videos)!=1 or not abs(duration-lease.expected_duration)<=.1:
                raise ValueError('Received source does not match current Photos duration')
            check()
            yield lease.path
        finally:
            self._cleanup_source_lease(lease)

    def _cleanup_source_lease(self, lease):
        # Wait for durable I/O without holding the registry lock.
        with lease.io_lock:
            with self.lock:
                if self.sessions.get(lease.key) is not lease:
                    return

                with self.r.db() as db:
                    db.execute("""UPDATE render_source_outcomes SET state='interrupted',updated=?
                        WHERE id=? AND owner=? AND state='pending'""",
                        (time.time(),lease.key,lease.owner))

                # Retain ownership and accounting until physical
                # cleanup succeeds.
                self._release(
                    lease.key,lease.owner,
                    lease.acquisition.get('id'),lease.received if lease.state=='ready' else 0,
                    'completed' if lease.state=='ready' else 'failed')
                self.sessions.pop(lease.key,None)

    def receive_native_output(self, job, plan, request, path, maximum, check):
        """Receive a derivative into the executor's already reserved private work dir."""
        with self.lock:
            check()
            g=self.grant
            if (not g or g['mode'] not in ('native_local','native_managed') or g['job_id']!=job['job_id']
                    or (g['plan_id'],g['request_id'])!=(plan['plan_id'],request['request_id'])):
                raise PermissionError('Exact native render execution grant required')
            owner=g['native_owner']
            with self.r.db() as db:
                report=self._native_report(db,plan)
            refs=[{'asset_id':asset,'revision':rev,'local_identifier':local}
                  for (asset,rev),(_,local) in sorted(g['agents'].items())]
            wire='render' if report['manifest']['schema_version']==2 else 'playback'
            scope={'job_id':job['job_id'],'composition_revision':g['revision'],
                   'plan_id':g['plan_id'],'request_id':g['request_id'],
                   wire:{'session_id':job['job_id'],'manifest_id':report['manifest_id'],
                               'manifest':report['manifest'],'sources':refs,'deadline_seconds':180}}
            key=secrets.token_hex(24)
            fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
            os.close(fd)
            lease=Lease(key,scope,owner,'',{},path,check,time.monotonic()+LEASE_SECONDS,
                        plan['plan']['duration']/1e6,native_output=True,maximum=maximum,
                        authorization_deadline=g['expires'],queue_deadline=time.monotonic()+LEASE_SECONDS)
            self.sessions[key]=lease
        try:
            while True:
                with lease.io_lock, self.lock:
                    check()
                    if lease.state=='ready':break
                    if lease.state=='failed':
                        raise ValueError('Native encoded output '+lease.failure_reason)
                    if (expired:=lease.deadline_failure(time.monotonic())):
                        raise ValueError('Native encoded output expired: '+expired)
                time.sleep(.2)
            if path.stat().st_size!=lease.received or file_digest(path,check)!=lease.checksum.hexdigest():
                raise ValueError('Native encoded output receipt changed')
            check()
            if lease.fidelity is not None:job['native_fidelity']=lease.fidelity
            return {identity:(None,lease.source_hashes[identity[0]]) for identity in g['intervals']}
        finally:
            with lease.io_lock:
                with self.lock:
                    self.sessions.pop(key,None)

    @contextmanager
    def _locked_lease(self, owner, key):
        with self.lock:
            lease = self.sessions.get(key)
            if lease is None or lease.owner != owner:
                raise HTTPException(
                    404, 'Render source lease unavailable')

        with lease.io_lock:
            with self.lock:
                if self.sessions.get(key) is not lease:
                    raise HTTPException(
                        404, 'Render source lease unavailable')
            yield lease

    def _active(self, owner, key):
        lease = self.sessions.get(key)
        if not lease or lease.owner!=owner:
            raise HTTPException(404,'Render source lease unavailable')
        if lease.state not in ('queued','claimed') or lease.deadline_failure(time.monotonic()):
            raise HTTPException(410,'Render source lease inactive')
        try:
            lease.check()
            if not lease.native_output and lease.acquisition and lease.state!='ready' and not self.acquisition.active(owner,lease.acquisition['id']):
                raise ValueError('Acquisition lease inactive')
        except Exception:
            raise HTTPException(410,'Render source lease inactive') from None
        return lease

    def claim(self, owner, native_local=False,native_multitrack=False,native_managed=False,jit_source_transfer=False):
        with self.lock:
            now = time.monotonic()
            self.workers = {a:t for a,t in self.workers.items() if now-t<120}
            self.workers[owner] = now
            self.native_workers = {a:t for a,t in self.native_workers.items() if now-t<120}
            if native_local:self.native_workers[owner]=now
            self.managed_workers={a:t for a,t in self.managed_workers.items() if now-t<120}
            if native_local and native_managed:self.managed_workers[owner]=now
            self.multitrack_workers={a:t for a,t in self.multitrack_workers.items() if now-t<120}
            if native_local and native_multitrack:self.multitrack_workers[owner]=now
            self.jit_workers={a:t for a,t in self.jit_workers.items() if now-t<120}
            if jit_source_transfer:self.jit_workers[owner]=now
            for key, lease in self.sessions.items():
                if (lease.owner!=owner or lease.state!='queued' or (lease.native_output and not native_local)
                        or (lease.native_output and self.grant and self.grant['mode']=='native_managed' and not native_managed)
                        or (lease.jit and not jit_source_transfer)
                        or ('render' in lease.scope and not native_multitrack)):
                    continue
                try:
                    self._active(owner,key)
                except HTTPException:
                    continue
                lease.state='claimed'
                lease.deadline_phase='execution' if lease.native_output else 'acquisition'
                if lease.native_output:
                    lease.execution_deadline=now+LEASE_SECONDS
                else:
                    lease.acquisition_deadline=now+LEASE_SECONDS
                if lease.native_output:
                    return {'job':{**lease.scope,'session_id':key,'mode':self.grant['mode'],
                                   'execution_grant':self.grant['id'],'max_bytes':lease.maximum}}
                if lease.jit:
                    pair=(lease.scope['asset_id'],lease.scope['revision'])
                    return {'job':{**lease.scope,'session_id':key,'local_identifier':lease.local,
                        'jit_source_transfer':True,'max_bytes':lease.maximum,
                        'chunk_max_bytes':JIT_CHUNK,
                        'binary_source_transfer':True,
                        'network_approved':pair in self.grant['managed_approved'],
                        'execution_grant':self.grant['id']}}
                return {'job': {**lease.scope,'session_id':key,'local_identifier':lease.local,
                    'acquisition':lease.acquisition,'execution_grant':self.grant['id']}}
            return {'job':None}

    def active(self, owner, key):
        with self._locked_lease(owner, key):
            with self.lock:
                return {'active':self._active(owner,key).state=='claimed'}

    def offset(self, owner, key):
        with self._locked_lease(owner, key):
            with self.lock:
                lease = self._active(owner,key)
                if lease.state!='claimed':
                    raise HTTPException(409,'Render source state changed')
                return {'offset':lease.received}

    def chunk(self, owner, key, body):
        with self._locked_lease(owner,key):
            with self.lock:
                lease = self._active(owner,key)
                if lease.state!='claimed' or body.offset!=lease.received:
                    raise HTTPException(
                        409,'Render source offset or state changed')

            try:
                raw = base64.b64decode(body.data,validate=True)
            except ValueError:
                raise HTTPException(
                    422,'Invalid source chunk') from None

            return self._transfer_chunk(lease,raw)

    def binary_chunk(self, owner, key, offset, raw):
        with self._locked_lease(owner,key):
            with self.lock:
                lease = self._active(owner,key)
                if lease.state!='claimed' or offset!=lease.received:
                    raise HTTPException(
                        409,'Render source offset or state changed')

            return self._transfer_chunk(lease,raw)

    def _transfer_chunk(self, lease, raw):
        if lease.deadline_phase in ('acquisition','execution'):
            lease.deadline_phase='transfer'
            lease.transfer_deadline=time.monotonic()+LEASE_SECONDS
            if lease.execution_deadline is not None:
                lease.transfer_deadline=min(lease.transfer_deadline,lease.execution_deadline)
        receipt=self._write_chunk(lease,raw)
        with self.lock:
            now=time.monotonic()
            if (expired:=lease.deadline_failure(now)):
                lease.state='failed'
                lease.failure_reason='Transfer expired: '+expired
                raise HTTPException(410,lease.failure_reason)
            try:
                lease.check()
                if lease.state!='claimed':
                    raise ValueError('Source transfer no longer claimed')
                if not lease.native_output and lease.acquisition and not self.acquisition.active(lease.owner,lease.acquisition['id']):
                    raise ValueError('Acquisition lease inactive')
            except Exception:
                lease.state='failed'
                lease.failure_reason='Transfer authority lost during write'
                raise HTTPException(410,lease.failure_reason) from None
            lease.idle_deadline=min(now+TRANSFER_IDLE_SECONDS,lease.transfer_deadline,lease.expires,
                                    lease.authorization_deadline if lease.authorization_deadline is not None else float('inf'))
            return receipt

    def _write_chunk(self, lease, raw):
        maximum=lease.maximum if lease.native_output or lease.jit else lease.acquisition['max_source_bytes']
        chunk_maximum=JIT_CHUNK if lease.jit else CHUNK
        if not raw or len(raw)>chunk_maximum or lease.received+len(raw)>maximum:
            lease.state='failed'
            raise HTTPException(413,'Render source exceeds bounded reservation')
        original=lease.received
        expected=original+len(raw)
        fd=None
        rollback=False
        identity=None
        try:
            checksum=lease.checksum.copy()
            checksum.update(raw)
            fd=os.open(lease.path,os.O_WRONLY|os.O_APPEND|os.O_NOFOLLOW)
            info=os.fstat(fd)
            if info.st_size!=original:
                raise ValueError('Private source buffer changed')
            identity=(info.st_dev,info.st_ino)
            rollback=True
            if os.write(fd,raw)!=len(raw) or os.fstat(fd).st_size!=expected:
                raise OSError('Incomplete private source buffer write')
            os.fsync(fd)
            closing=fd
            fd=None
            os.close(closing)
        except (OSError,ValueError):
            lease.state='failed'
            lease.failure_reason='Private render buffer write failed'
            if rollback:
                try:
                    if fd is None:
                        fd=os.open(lease.path,os.O_WRONLY|os.O_NOFOLLOW)
                    info=os.fstat(fd)
                    if (info.st_dev,info.st_ino)!=identity or not original<=info.st_size<=expected:
                        raise OSError('Private source buffer identity or length changed')
                    os.ftruncate(fd,original)
                    os.fsync(fd)
                    if os.fstat(fd).st_size!=original:
                        raise OSError('Private source buffer rollback incomplete')
                except (OSError,ValueError):
                    lease.failure_reason='Private render buffer rollback failed'
            raise HTTPException(409,lease.failure_reason) from None
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    lease.state='failed'
                    lease.failure_reason='Private render buffer cleanup close failed'
                    raise HTTPException(409,lease.failure_reason) from None
        lease.checksum=checksum
        lease.received=expected
        return {'offset':lease.received}

    def _verify_partial_source(self, lease):
        partial = lease.path
        verified = partial.parent/SOURCE_VERIFIED

        if (
            partial.name != SOURCE_PARTIAL
            or partial.parent != self.root/lease.key
            or partial.parent.is_symlink()
            or partial.is_symlink()
            or not partial.is_file()
            or verified.exists()
            or verified.is_symlink()
        ):
            raise ValueError('Invalid private source promotion state')

        # Hashing a large source may visit hundreds of blocks. Rebuilding the
        # complete render plan for every block can consume the remaining lease
        # while doing no useful I/O. Check the local clocks on every block,
        # and revalidate the full authority at a bounded cadence and at the
        # promotion boundary. No deadline is extended by verification.
        next_authority_check = 0.0
        def verify_check():
            nonlocal next_authority_check
            now = time.monotonic()
            if lease.deadline_failure(now) or lease.state != 'claimed':
                raise HTTPException(410, 'Source promotion authority expired')
            if now >= next_authority_check:
                lease.check()
                next_authority_check = time.monotonic() + 1.0

        if (
            lease.received <= 0
            or partial.stat().st_size != lease.received
            or file_digest(partial, verify_check)
                != lease.checksum.hexdigest()
        ):
            raise ValueError('Private source integrity verification failed')

        # Verification may take time. Revalidate authority
        # immediately before publication.
        self._active(lease.owner, lease.key)

        return partial, verified

    def complete(self, owner, key, body):
        outcome=self._outcome(owner,key)
        if outcome and outcome[1]=='ready':
            if outcome[2]!=self._receipt_identity(body):
                raise HTTPException(409,'Conflicting source completion')
            return {'state':'ready','bytes':body.bytes}
        try:
            return self._complete_live(owner,key,body)
        except HTTPException as exc:
            # Cleanup can race a retry after the first response was lost.
            outcome=self._outcome(owner,key)
            if exc.status_code==404 and outcome and outcome[1]=='ready' and outcome[2]==self._receipt_identity(body):
                return {'state':'ready','bytes':body.bytes}
            raise

    def _complete_live(self, owner, key, body):
        with self._locked_lease(owner, key):
            with self.lock:
                lease = self._active(owner,key)
                if (lease.state!='claimed' or body.native_copy_removed is not True
                        or body.bytes!=lease.received or body.sha256!=lease.checksum.hexdigest()):
                    lease.state='failed'
                    raise HTTPException(409,'Render source receipt mismatch')
                if lease.native_output:
                    wire=lease.scope.get('render') or lease.scope['playback']
                    expected={s['asset_id'] for s in wire['sources']}
                    hashes=body.source_hashes
                    if not hashes or set(hashes)!=expected or not all(re.fullmatch(r'[a-f0-9]{64}',h) for h in hashes.values()):
                        lease.state='failed'
                        raise HTTPException(409,'Native original provenance mismatch')
                    lease.source_hashes=dict(hashes)
                    if 'render' in lease.scope and body.fidelity is None:
                        lease.state='failed'
                        raise HTTPException(409,'Native independent track fidelity required')
                    if body.fidelity is not None:
                        try:
                            lease.fidelity=bound_fidelity(body.fidelity,wire['manifest'],body.sha256)
                        except ValueError as exc:
                            lease.state='failed'
                            raise HTTPException(409,str(exc)) from None
                    lease.state='ready'
                    return {'state':'ready','bytes':body.bytes}
                if body.source_hashes is not None or body.fidelity is not None:
                    lease.state='failed'
                    raise HTTPException(409,'Unexpected native provenance for source transfer')
                try:
                    partial, verified = self._verify_partial_source(lease)
                except HTTPException:
                    lease.state='failed'
                    lease.failure_reason='Private source promotion authority lost'
                    raise
                except PermissionError:
                    lease.state='failed'
                    lease.failure_reason='Private source promotion authority lost'
                    raise HTTPException(410,lease.failure_reason) from None
                except (OSError, ValueError) as exc:
                    lease.state='failed'
                    lease.failure_reason='Private source promotion failed'
                    raise HTTPException(409,lease.failure_reason) from exc
                promoted = False
                try:
                    with self.r.db() as db:
                        db.execute('BEGIN IMMEDIATE')

                        # Validate the committed source and execution
                        # authority before changing acquisition state.
                        # The registry lock and SQLite writer transaction
                        # protect the subsequent promotion.
                        lease.check()

                        if lease.deadline_failure(time.monotonic()):
                            raise HTTPException(
                                410,'Source promotion authority expired')

                        if lease.jit and not lease.acquisition:
                            # Network-disabled original was read directly; no local
                            # acquisition reservation or source-byte charge is created.
                            updated=db.execute('UPDATE render_source_buffers SET reserved=? WHERE id=? AND root=? AND acquisition IS NULL',
                                               (body.bytes,key,str(self.root)))
                            if updated.rowcount!=1:raise ValueError('Missing local JIT transfer reservation')
                        else:
                            # Native posts an active actual-byte receipt before transfer.
                            row = db.execute('SELECT actual FROM acquisition_leases WHERE id=? AND owner=?',
                                             (lease.acquisition['id'],owner)).fetchone()
                            if (not row or row[0]!=body.bytes
                                    or not self.acquisition.active_in(db,owner,lease.acquisition['id'])):
                                lease.state='failed'
                                raise HTTPException(409,'Missing matching acquisition byte receipt')
                            # Transfer the existing reservation atomically. Releasing it in
                            # a separate transaction lets another scheduler admit bytes
                            # before this retained processing copy is accounted for.
                            updated=db.execute('UPDATE render_source_buffers SET reserved=? WHERE id=? AND root=? AND acquisition=?',
                                               (body.bytes,key,str(self.root),lease.acquisition['id']))
                            if updated.rowcount!=1:
                                raise ValueError('Missing retained source reservation')
                            db.execute("UPDATE acquisition_leases SET state='completed' WHERE id=? AND owner=?",
                                       (lease.acquisition['id'],owner))
                        self._record_ready(db,lease,body)
                        # Revalidate cancellation, maintenance and
                        # committed execution authority immediately
                        # before filesystem promotion.
                        lease.check()
                        if lease.deadline_failure(time.monotonic()):
                            raise HTTPException(410,'Source promotion authority expired')

                        os.replace(partial, verified)
                        promoted = True

                except BaseException:
                    if promoted:
                        try:
                            os.replace(verified, partial)
                        except OSError:
                            lease.state='failed'
                            lease.failure_reason='Source promotion rollback failed'
                            raise
                    raise

                lease.path = verified
                lease.state='ready'
                return {'state':'ready','bytes':body.bytes}

    def fail(self, owner, key, reason='unavailable'):
        # Terminal reporting is not execution authorization.
        # Ownership remains mandatory, but revoked or expired
        # execution authority must not suppress failure evidence.
        body=reason if isinstance(reason,FailureReceipt) else FailureReceipt(reason=reason)
        with self.lock:
            with self.r.db() as db:
                db.execute('BEGIN IMMEDIATE')
                row=db.execute("""SELECT acquisition,state FROM render_source_outcomes
                    WHERE id=? AND owner=?""",(key,owner)).fetchone()
                if not row:
                    # Native output sessions do not own a source buffer.
                    lease=self.sessions.get(key)
                    if lease and lease.owner==owner and lease.state not in ('claimed','failed'):
                        raise HTTPException(409,'Render source cannot report failure')
                    if not lease or lease.owner!=owner or not lease.native_output:
                        raise HTTPException(404,'Render source lease unavailable')
                else:
                    if body.acquisition_id is not None and body.acquisition_id!=row[0]:
                        raise HTTPException(409,'Source acquisition identity changed')
                    if row[1]=='ready':return {'state':'ready'}
                    db.execute("""UPDATE render_source_outcomes SET state='failed',
                        failure=coalesce(failure,?),updated=? WHERE id=? AND owner=?""",
                        (body.model_dump_json(exclude_none=True),time.time(),key,owner))
            lease=self.sessions.get(key)
            if lease and lease.owner==owner:
                if lease.state=='ready':return {'state':'ready'}
                if lease.state!='failed':lease.failure_reason=body.reason
                lease.state='failed'
            return {'state':'failed'}


class PhotoKitRenderExecutor(RenderExecutor):
    """One concrete executor, with the existing scoped resolver and grant checks."""
    def __init__(self, native, output, sources):
        self.sources = sources
        super().__init__(native.production,output,None,sources.authorize,scoped_resolver=sources.resolve,ephemeral=True,retention_seconds=1800)

    def list_jobs(self, revision, limit=20, offset=0):
        return {**super().list_jobs(revision,limit,offset),'source_transfer_grant_required':True}

    def checkpoint_budget(self,key):
        with self.sources.lock:
            grant=self.sources.grant
            if not grant or not grant.get('jit') or grant['job_id']!=key:return {}
            with self.r.db() as db:
                spent=self.sources.acquisition.render_charged(db,key)
                acquired=self.sources.acquisition.render_acquired(db,key)
            total=grant['managed_total']
            return {'acquired_bytes':acquired,'charged_bytes':spent,'authorized_total_bytes':total,
                    'remaining_authorized_bytes':max(0,total-spent)}

    def _check(self,plan,request,cancelled):
        try:
            return super()._check(plan,request,cancelled)
        except PermissionError:
            # An expired grant cannot authorize more work. Retain only the
            # already committed checkpoint for a separately authorized resume.
            with self.sources.lock:
                g=self.sources.grant
                if (g and g.get('jit') and g['state']=='executing' and g['expires']<=time.monotonic()
                        and (g['plan_id'],g['request_id'])==(plan['plan_id'],request['request_id'])
                        and g.get('job_id') and self.checkpoint(g['job_id'])):
                    with self.r.db() as db:
                        cap=self.sources.acquisition.read(db)
                        if cap['epoch']==g['epoch'] and self.sources.acquisition.enabled(db) and not self.sources.native.maintenance:
                            raise RenderDeferred(None,'grant_expired') from None
            raise

    def status(self,key):
        job=super().status(key)
        if job['state']=='waiting':
            saved=self.checkpoint(key)
            if saved:
                with self.r.db() as db:
                    spent=self.sources.acquisition.render_charged(db,key)
                    acquired=self.sources.acquisition.render_acquired(db,key)
                total=saved.get('authorized_total_bytes',0)
                job.update(acquired_bytes=acquired,charged_bytes=spent,authorized_total_bytes=total,
                           remaining_authorized_bytes=max(0,total-spent))
        return job

    def submit(self, revision, plan_id, confirmed, mode='source_transfer'):
        plan = self.production.render_plan(revision)
        if plan['plan_id']!=plan_id:
            raise ValueError('Saved render plan changed')
        return self.sources.begin(plan,confirmed,lambda:super(PhotoKitRenderExecutor,self).submit(revision,plan_id,confirmed,mode=mode),mode=mode)

    def submit_tracks(self, draft_id, revision, plan_id, confirmed, output=None,mode='source_transfer'):
        plan = build_track_render_plan(self.production.get_track_draft(draft_id,revision),output)
        if plan['plan_id']!=plan_id:
            raise ValueError('Saved track render plan changed')
        return self.sources.begin(plan,confirmed,lambda:super(PhotoKitRenderExecutor,self).submit_tracks(draft_id,revision,plan_id,confirmed,output,mode=mode),mode=mode)

    def resume(self,key,plan_id,grant_id,confirmed):
        if confirmed is not True:raise ValueError('Explicit resume confirmation required')
        job=self.status(key);saved=self.checkpoint(key)
        if not saved or job['state']!='waiting' or saved['plan_id']!=plan_id:
            raise ValueError('Current retained checkpoint required')
        if saved.get('draft_id'):
            draft=self.production.get_track_draft(saved['draft_id'],job['revision'])
            plan=build_track_render_plan(draft,saved['output'])
        else:plan=self.production.render_plan(job['revision'])
        if plan['plan_id']!=plan_id:raise ValueError('Checkpoint plan changed')
        with self.sources.lock:
            g=self.sources.grant
            if not g or g['id']!=grant_id or not g.get('jit') or g['mode']!='source_transfer':
                raise PermissionError('Fresh exact managed staging grant required')
            with self.r.db() as db:
                spent=self.sources.acquisition.render_charged(db,key)
                pending=db.execute("""SELECT 1 FROM render_managed_charges c
                    JOIN acquisition_leases l ON l.id=c.acquisition
                    WHERE c.job=? AND l.state IN ('active','retained') LIMIT 1""",(key,)).fetchone()
            if pending:
                raise ValueError('Previous native acquisition cleanup receipt required before resume')
            if spent>g['managed_total']:
                raise ValueError('New authorization is below cumulative acquisition charges')
            return self.sources.begin(plan,True,
                lambda:super(PhotoKitRenderExecutor,self).resume(key,plan_id,True),mode='source_transfer')

    def stream_saved(self, revision, plan_id, confirmed, sink, *, maximum_bytes=268435456, cancel_event=None, alignment_review=False):
        """No source may stream without the owner-issued exact PhotoKit grant."""
        plan=self.production.render_plan(revision)
        if plan['plan_id']!=plan_id:
            raise ValueError('Saved render plan changed')
        if confirmed is not True or not callable(sink):
            raise ValueError('Explicit streaming confirmation and sink required')
        if type(maximum_bytes) is not int or not 1 <= maximum_bytes <= 268435456:
            raise ValueError('Invalid streaming byte limit')
        if alignment_review is True:
            try:from .render_executor import alignment_review_segments
            except ImportError:from render_executor import alignment_review_segments
            alignment_review_segments(plan['plan'])
        elif alignment_review is not False:raise ValueError('Invalid alignment review option')
        with self.sources.lock:
            if not self.sources._valid(plan_id,request_for(plan),'issued') or self.sources.grant['mode']!='source_transfer':
                raise PermissionError('Separate exact render execution grant required')
            grant=self.sources.grant
            if grant.get('jit'):
                raise ValueError('Sequential staging requires a render job')
            grant['state']='executing'
            job_id=secrets.token_hex(16)
            grant['job_id']=job_id
        try:
            return super().stream_saved(revision,plan_id,confirmed,sink,
                                        maximum_bytes=maximum_bytes,
                                        _job_id=job_id,cancel_event=cancel_event,alignment_review=alignment_review)
        finally:
            self.sources.retire(plan_id,request_for(plan))

    def receive_native_output(self,job,plan,request,path,maximum,check):
        return self.sources.receive_native_output(job,plan,request,path,maximum,check)

    def _run(self, job, plan, request, cancelled):
        try:
            super()._run(job,plan,request,cancelled)
        finally:
            self.sources.retire(plan['plan_id'],request['request_id'])


def install(app, native, require_auth, output, root):
    sources = PhotoKitRenderSources(native,root,output)
    native.production.rendering = PhotoKitRenderExecutor(native,output,sources)
    def guarded(fn):
        try:
            return fn()
        except PermissionError as error:
            raise HTTPException(403,str(error)) from None
        except ValueError as error:
            raise HTTPException(409,str(error)) from None

    @app.post('/api/media/renders/{key}/resume')
    def resume(req:Request,key:str,body:ResumeConfirm):
        require_auth(req)
        return guarded(lambda:native.production.rendering.resume(
            key,body.plan_id,body.grant_id,body.confirmed))

    @app.post('/api/media/compositions/{revision}/render-grant')
    def grant(req:Request,revision:str,body:CompositionConfirm):
        require_auth(req)
        def issue():
            plan = native.production.render_plan(revision)
            if plan['plan_id']!=body.plan_id:
                raise ValueError('Saved render plan changed')
            return sources.issue(plan,body.confirmed,body.mode,body)
        return guarded(issue)

    @app.post('/api/media/editorial/track-drafts/{draft_id}/render-grant')
    def track_grant(req:Request,draft_id:str,body:TrackConfirm):
        require_auth(req)
        def issue():
            plan = build_track_render_plan(native.production.get_track_draft(draft_id,body.revision))
            if plan['plan_id']!=body.plan_id:
                raise ValueError('Saved track render plan changed')
            return sources.issue(plan,body.confirmed,body.mode,body)
        return guarded(issue)

    @app.delete('/api/media/render-grants/{key}')
    def revoke(req:Request,key:str):
        require_auth(req)
        return guarded(lambda:sources.revoke(key))

    @app.post('/api/media/agent/render-sources/claim')
    def claim(req:Request,body:NativeClaim|None=None):
        return sources.claim(native.authenticate(req),bool(body and body.native_local),bool(body and body.native_multitrack),bool(body and body.native_managed),bool(body and body.jit_source_transfer))

    @app.post('/api/media/agent/render-sources/{key}/managed')
    def managed(req:Request,key:str,body:ManagedSourceApproval):
        return guarded(lambda:sources.reserve_managed(native.authenticate(req),key,body))

    @app.post('/api/media/agent/render-sources/{key}/active')
    def active(req:Request,key:str):
        return sources.active(native.authenticate(req),key)

    @app.post('/api/media/agent/render-sources/{key}/chunk')
    def chunk(req:Request,key:str,body:Chunk):
        return sources.chunk(native.authenticate(req),key,body)

    @app.get('/api/media/agent/render-sources/{key}/offset')
    def offset(req:Request,key:str):
        return sources.offset(native.authenticate(req),key)

    @app.patch('/api/media/agent/render-sources/{key}/chunk')
    async def binary_chunk(req:Request,key:str):
        owner=native.authenticate(req)
        if req.headers.get('content-type','').split(';')[0].strip().lower()!='application/octet-stream':
            raise HTTPException(415,'Expected application/octet-stream')
        value=req.headers.get('upload-offset','')
        if not re.fullmatch(r'[0-9]{1,20}',value):
            raise HTTPException(422,'Invalid upload offset')
        offset=int(value)
        if sources.offset(owner,key)['offset']!=offset:
            raise HTTPException(409,'Render source offset changed')
        raw=bytearray()
        async for part in req.stream():
            if len(raw)+len(part)>JIT_CHUNK:
                raise HTTPException(413,'Source chunk exceeds transport limit')
            raw.extend(part)
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(sources.binary_chunk,owner,key,offset,bytes(raw))

    @app.post('/api/media/agent/render-sources/{key}/complete')
    def complete(req:Request,key:str,body:Complete):
        return sources.complete(native.authenticate(req),key,body)

    @app.post('/api/media/agent/render-sources/{key}/fail')
    def fail(req:Request,key:str,body:FailureReceipt|None=None):
        return sources.fail(native.authenticate(req),key,body or FailureReceipt())
    return sources
