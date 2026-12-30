from tools.qoe_stress_profile import StageTimings, command_kind


def test_classification_does_not_depend_on_source_names():
    assert command_kind(['/usr/bin/ffprobe', '-i', '/private/source']) == 'probe'
    assert command_kind(['ffmpeg', '-filter_complex', 'graph']) == 'picture_encode'
    assert command_kind(['ffmpeg', '-frames:v', '1', '-f', 'rawvideo']) == 'picture_fidelity_sample'
    assert command_kind(['ffmpeg', '-c', 'copy']) == 'stream_copy'
    assert command_kind(['ffmpeg', '-c:a', 'aac']) == 'audio_encode'
    assert command_kind(['ffmpeg', '-f', 'f32le']) == 'audio_decode'
    assert command_kind(None) == 'other'


def test_timing_counts_failures_and_bounds_retained_samples():
    timing = StageTimings(sample_limit=1)
    for failed in (False, True, False):
        started = timing.begin('probe')
        timing.end('probe', started, failed)
    result = timing.snapshot()
    assert result['commands'] == {'probe_started': 3, 'probe_completed': 2, 'probe_failed': 1}
    assert result['stages']['probe']['samples'] == 1
    assert result['stages']['probe']['p95_ms'] >= 0
