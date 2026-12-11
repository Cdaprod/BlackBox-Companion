"""Visible posters share bounded native admission without resetting retries."""
import time
from bridge.native_agents import Discovery
from bridge.prepared_media import PreparedMedia
from bridge.progressive import IndexingPolicy
from test_native_agents import native, reference


def test_visible_poster_admission_is_bounded_and_preserves_attempts(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    refs=reference().model_dump()['assets']
    refs=[dict(refs[0],local_identifier='local'+str(i),cloud_identifier='cloud'+str(i)) for i in range(1,7)]
    assets=native.discover(agent,Discovery(assets=refs))['assets']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,include_screen_media=True,prepared_media=True).model_dump_json(),))
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
    def request(i):
        return native.prepared.request_visible_poster(agent,assets[i-1]['asset_id'],'r1','local'+str(i))
    assert [request(i) for i in range(1,5)]==['queued']*4
    assert request(5)=='capacity'
    assert request(1)=='retry_pending'
    with native.prepared.db() as db:
        assert db.execute("SELECT sum(attempts) FROM prepared WHERE kind='poster'").fetchone()[0]==0
    jobs=native.thumbnails.claim(agent)['items']
    assert len(jobs)==4
    native.prepared.poster_claimed(agent,jobs)
    native.prepared.poster_claimed(agent,jobs)
    with native.prepared.db() as db:
        assert db.execute("SELECT sum(attempts) FROM prepared WHERE kind='poster'").fetchone()[0]==4
        db.execute("UPDATE prepared SET state='blocked',attempts=3,next_retry=0 WHERE asset=?",(assets[0]['asset_id'],))
    assert request(1)=='blocked'
    native.maintenance=True
    assert request(6)=='pending'
    native.maintenance=False
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(agent,))
    assert request(6)=='agent_offline'
