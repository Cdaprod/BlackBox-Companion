"""PMR-01: indexed prefix reuse stays bounded and revision/authorization checked."""
import json
import subprocess
import time

import pytest
from fastapi import HTTPException

from bridge.browser_previews import BrowserPreviews, OpenPreview
from bridge.media_representations import representation_key
from test_native_agents import native, reference
from test_acquisition_policy import setup, configure


def test_long_indexed_source_reuses_only_authorized_prefix(native, tmp_path):
    policy, owner, asset = setup(native)
    configure(policy, max_per_hour=1)
    discovery = reference()
    discovery.assets[0].duration = 60
    assert native.discover(owner, discovery)['assets'][0]['asset_id'] == asset
    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        grant = policy.reserve(db, owner, asset, 'r1', 'visual')
        assert grant
        payload = {'asset_id': asset, 'revision': 'r1', 'duration': 60.,
                   'purpose': 'perception', 'sampling': {'network_access': True},
                   'acquisition': grant}
        db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',
                   ('long-index', asset, 'r1', 'running', time.time(), None, None))
        db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',
                   ('long-index', owner, json.dumps(payload), time.time()+180))
    previews = BrowserPreviews(native.r, native)
    try:
        previews.claim(owner)
        opened = previews.open(OpenPreview(asset_id=asset, revision='r1', start=0.,
                                           profile='standard'), interactive=True)
        sid = opened['session_id']
        assert opened['end'] == 20
        assert previews.claim(owner)['job']['session_id'] == sid
        assert previews.network_required(owner, sid)['state'] == 'waiting_indexed'
        source = tmp_path/'source.mp4'
        subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
                        'testsrc2=size=160x90:rate=12','-t','20','-c:v','libx264',
                        '-pix_fmt','yuv420p',str(source)], check=True)
        assert previews.indexed_offer(owner, 'long-index')
        assert previews.publish_indexed(owner, 'long-index', source.read_bytes())
        assert previews.get(sid).state == 'ready'
        assert previews.get(sid).acquisition is None
        previews.remove(sid)
        assert policy.finish(owner, grant['id'], 1234, 'completed')
        previews.cache.close()
        previews = BrowserPreviews(native.r, native)
        key = representation_key(asset, 'r1', 0, 20, 'standard')
        assert previews.cache.acquire(key)
        previews.cache.release(key)
        window = previews.availability(asset, 'r1')['cached_window']
        assert window == {'start': 0., 'end': 20., 'source_duration': 60., 'complete_source': False}
        # A contained seek window is derived from the prefix, not the original.
        part = previews.open(OpenPreview(asset_id=asset, revision='r1', start=5.,
                                         end=9., profile='standard'), interactive=True)
        sid = part['session_id']
        deadline = time.monotonic()+20
        while previews.get(sid).state == 'preparing_proxy' and time.monotonic()<deadline:
            time.sleep(.05)
        assert previews.get(sid).state == 'ready'
        assert previews.get(sid).from_cached_source
        assert previews.get(sid).acquisition is None
        previews.remove(sid)
        # A later interval is not falsely reported as cached.
        with pytest.raises(HTTPException) as missing:
            previews.open(OpenPreview(asset_id=asset, revision='r1', start=30.,
                                     end=35., profile='standard', cache_only=True), interactive=True)
        assert missing.value.status_code == 409
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0] == 1
        native.retrieval.set_scope(asset, 'private')
        assert not previews.indexed_offer(owner, 'long-index')
    finally:
        for sid in list(previews.sessions):previews.remove(sid)
        previews.cache.close()
