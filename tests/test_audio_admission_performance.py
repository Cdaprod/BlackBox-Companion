"""Catalog-scale audio admission must fit the native control-plane deadline."""
import json
import time
from contextlib import contextmanager

from test_native_agents import native, reference
from bridge.progressive import IndexingPolicy
from bridge.transcription import NativeAudio, AudioGrant


def test_existing_catalog_audio_claim_has_bounded_sql_work(native, monkeypatch):
    owner=native.pair('Synthetic catalog')['agent_id']
    seed=native.discover(owner,reference())['assets'][0]['asset_id']
    count=17_000
    with native.r.db() as db:
        payload=json.loads(db.execute('SELECT payload FROM native_assets WHERE asset_id=?',(seed,)).fetchone()[0])
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
        # Reproduce a maintained catalog whose older deployed schema omitted
        # asset-bound lookup indexes. No real media or runtime database involved.
        db.execute('DROP INDEX IF EXISTS media_analysis_asset_revision_state')
        db.execute('DROP INDEX IF EXISTS media_analysis_asset_state_revision')
        assets=[];refs=[];analysis=[];jobs=[];temporal=[]
        for i in range(count):
            asset=f'{i:064x}';local='fixture-'+str(i)
            assets.append((asset,'apple_photos',local,'fixture.mov','r1',None))
            refs.append((asset,owner,local,json.dumps(dict(payload,local_identifier=local))))
            for slot in range(3):
                key=asset+':'+str(slot)
                analysis.append((key,asset,'r1','completed',float(i*3+slot),None,None))
                jobs.append((key,owner,'{}',0))
            # Many stopped rows on unrelated revisions must not cause a
            # state-only scan for every eligible current revision.
            temporal.append((asset,'old',0,'fixture','stopped',0,None,0))
        db.executemany('INSERT INTO media_assets VALUES(?,?,?,?,?,?)',assets)
        db.executemany('INSERT INTO native_assets VALUES(?,?,?,?)',refs)
        db.executemany('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',analysis)
        db.executemany('INSERT INTO native_jobs VALUES(?,?,?,?)',jobs)
        db.executemany('INSERT INTO temporal_depth_jobs VALUES(?,?,?,?,?,?,?,?)',temporal)
    lane=NativeAudio(native)
    lane.grant(owner,AudioGrant(enabled=True,speech=True))
    original=native.r.db
    @contextmanager
    def budgeted_db():
        with original() as db:
            steps=[0]
            def budget():
                steps[0]+=10_000
                return int(steps[0]>40_000_000)
            db.set_progress_handler(budget,10_000)
            yield db
    monkeypatch.setattr(native.r,'db',budgeted_db)
    began=time.monotonic()
    result=lane.claim(owner)
    elapsed=time.monotonic()-began
    assert result['job']['asset_id']==f'{count-1:064x}'
    assert result['job']['network_allowed'] is False
    assert elapsed<5, 'Lease response must arrive within native five-second timeout'
    assert lane.active(owner,result['job']['lease'])
