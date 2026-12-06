import base64
from types import SimpleNamespace
from bridge.preview_cache import PreviewCache

def frame(t):
    return SimpleNamespace(actual_seconds=t,jpeg=base64.b64encode(b'frame').decode())

def test_merge_same_revision_without_cross_revision_leak():
    cache=PreviewCache()
    cache.put('a','r1',[frame(1),frame(2)])
    cache.put('a','r1',[frame(2),frame(3)])
    assert [f['seconds'] for f in cache.get('a','r1',0,4)]==[1,2,3]
    cache.put('a','r2',[frame(4)])
    assert [f['seconds'] for f in cache.get('a','r2',0,5)]==[4]
    assert cache.get('a','r3',0,5)==[]

def test_expired_frames_not_resurrected():
    cache=PreviewCache()
    cache.put('a','r',[frame(1)])
    cache.ttl=-1
    assert cache.get('a','r',0,5)==[]
