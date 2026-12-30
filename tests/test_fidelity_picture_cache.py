import pytest

from bridge import render_executor as render


def test_picture_samples_are_keyed_by_content_and_checked_on_hits(monkeypatch):
    calls = []
    checks = []

    def decode(path, at, width, height, check):
        calls.append((path, at, width, height))
        return bytes([at]) * 4, at

    monkeypatch.setattr(render, '_fidelity_picture', decode)
    cache = render.PictureSampleCache(max_bytes=8, max_entries=2)
    check = lambda: checks.append(True)
    assert cache.sample('first', 'sha-a', 1, 2, 2, check) == (b'\x01' * 4, 1)
    assert cache.sample('same-content', 'sha-a', 1, 2, 2, check) == (b'\x01' * 4, 1)
    cache.sample('changed', 'sha-b', 1, 2, 2, check)
    cache.sample('changed', 'sha-b', 2, 2, 2, check)
    assert cache.bytes == 8 and len(cache.entries) == 2
    assert cache.hits == 1 and cache.misses == 3 and len(calls) == 3 and len(checks) == 4
    cache.sample('first', 'sha-a', 1, 2, 2, check)
    assert cache.misses == 4  # least recently used entry was evicted

    def revoked():
        raise PermissionError('revoked')

    with pytest.raises(PermissionError):
        cache.sample('first', 'sha-a', 1, 2, 2, revoked)


def test_missing_or_oversized_samples_are_not_retained(monkeypatch):
    cache = render.PictureSampleCache(max_bytes=2)
    monkeypatch.setattr(render, '_fidelity_picture', lambda *args: None)
    assert cache.sample('source', 'sha', 0, 2, 2, lambda: None) is None
    monkeypatch.setattr(render, '_fidelity_picture', lambda *args: (b'123', 0))
    assert cache.sample('source', 'sha', 0, 2, 2, lambda: None) == (b'123', 0)
    assert not cache.entries and cache.bytes == 0


def test_real_picture_sample_matches_uncached_decode(tmp_path):
    import shutil
    import subprocess

    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg required')
    source = tmp_path / 'source.mp4'
    copy = tmp_path / 'copy.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
        'testsrc2=s=160x90:r=30:d=1', '-c:v', 'libx264', '-threads', '1',
        '-pix_fmt', 'yuv420p', str(source)], check=True)
    shutil.copyfile(source, copy)
    check = lambda: None
    sha = render.file_digest(source, check)
    expected = render._fidelity_picture(source, 250000, 96, 54, check)
    cache = render.PictureSampleCache()
    assert cache.sample(source, sha, 250000, 96, 54, check) == expected
    assert cache.sample(copy, render.file_digest(copy, check), 250000, 96, 54, check) == expected
    assert (cache.hits, cache.misses) == (1, 1)
