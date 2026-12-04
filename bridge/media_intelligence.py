"""Destination-independent observation contracts and immutable evidence persistence."""
import hashlib
import json
import math
from contextlib import contextmanager
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


def analysis_identity(asset_id, content_revision, representation, representation_revision,
                      model_digest, analysis_version, sampling):
    payload={'asset_id':asset_id,'content_revision':content_revision,'representation':representation,
             'representation_revision':representation_revision,'model_digest':model_digest,
             'analysis_version':analysis_version,'sampling':sampling}
    if not all(isinstance(x,str) and x.strip() for x in (asset_id,content_revision,representation,representation_revision,model_digest,analysis_version)):
        raise ValueError('Versioned asset, representation and model identities are required')
    return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


class Observation(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    schema_version: Literal[1]=1
    asset_id:str=Field(min_length=1,max_length=200)
    content_revision:str=Field(min_length=1,max_length=200)
    analysis_key:str=Field(pattern=r'^[0-9a-f]{64}$')
    representation:Literal['thumbnail','fast','medium','original']
    representation_revision:str=Field(min_length=1,max_length=200)
    level:Literal['L0','L1','L2','L3']
    start_seconds:float=Field(ge=0)
    end_seconds:float=Field(ge=0)
    predicate:str=Field(min_length=1,max_length=200)
    value:str=Field(min_length=1,max_length=4000)
    epistemic_state:Literal['observed','inferred','operator_confirmed']
    evidence_ids:list[str]=Field(min_length=1,max_length=32)
    confidence:float|None=Field(default=None,ge=0,le=1)
    confidence_basis:str=Field(default='unmeasured',max_length=300)
    coverage:Literal['sampled_frames','continuous_interval','operator_attestation']
    producer:str=Field(min_length=1,max_length=200)

    @model_validator(mode='after')
    def valid_interval(self):
        if self.end_seconds<self.start_seconds: raise ValueError('Observation interval is reversed')
        if self.epistemic_state=='operator_confirmed' and self.coverage!='operator_attestation':
            raise ValueError('Operator confirmation requires an explicit attestation')
        if self.confidence is not None and self.confidence_basis=='unmeasured':
            raise ValueError('Confidence must identify its basis; it is not implicitly calibrated')
        return self


class ObservationStore:
    def __init__(self,inventory):
        self.inventory=inventory
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS semantic_observations(id TEXT PRIMARY KEY,asset_id TEXT,analysis_key TEXT,start REAL,end REAL,payload TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS observation_asset_interval ON semantic_observations(asset_id,start,end)')

    @contextmanager
    def db(self):
        db=self.inventory.connect()
        try:
            with db:yield db
        finally:db.close()

    def append(self,observation:Observation,*,operator_attestation=False):
        if observation.epistemic_state=='operator_confirmed' and not operator_attestation:
            raise ValueError('A model cannot assert operator confirmation')
        payload=json.dumps(observation.model_dump(),sort_keys=True,separators=(',',':'),allow_nan=False)
        identity=hashlib.sha256(payload.encode()).hexdigest()
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO semantic_observations VALUES(?,?,?,?,?,?)',
                       (identity,observation.asset_id,observation.analysis_key,observation.start_seconds,observation.end_seconds,payload))
        return {'id':identity,**observation.model_dump()}

    def list(self,asset_id,analysis_key=None,start=0,end=None,limit=100):
        if not math.isfinite(start) or start<0 or (end is not None and (not math.isfinite(end) or end<start)):
            raise ValueError('Invalid evidence interval')
        query='SELECT id,payload FROM semantic_observations WHERE asset_id=? AND end>=?';args=[asset_id,start]
        if analysis_key:query+=' AND analysis_key=?';args.append(analysis_key)
        if end is not None:query+=' AND start<=?';args.append(end)
        query+=' ORDER BY start,id LIMIT ?';args.append(max(1,min(limit,500)))
        with self.db() as db:rows=db.execute(query,args).fetchall()
        return [{'id':r[0],**json.loads(r[1])} for r in rows]
