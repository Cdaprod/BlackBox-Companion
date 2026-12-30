import shutil
import subprocess
import threading

import pytest

from tools.qoe_rd_benchmark import experiment, pareto, quality, run


def test_pareto_excludes_failed_and_dominated_variants():
    def row(name, score, size, ms, status='ok'):
        return dict(variant=name, status=status, quality=dict(vmaf=score),
                    bytes=size, encode_ms_p50=ms)
    rows=[row('base',90,100,100),row('dominated',89,110,120),
          row('quality',95,120,110),row('failed',100,1,1,'failed'),
          row('unmeasured',None,1,1)]
    assert pareto(rows)==['base','quality']


@pytest.mark.skipif(not shutil.which('ffmpeg'),reason='ffmpeg unavailable')
def test_aligned_comparison_uses_source_frames(tmp_path):
    source=tmp_path/'reference.mp4'
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
        'testsrc2=size=320x180:rate=30:duration=1.2','-c:v','libx264',
        '-threads','1','-pix_fmt','yuv420p',str(source)],check=True)
    out=tmp_path/'proxy.mp4'
    experiment(source,'baseline_standard',1.2,out)
    q=quality(source,out,1.2,tmp_path,(320,180),'24/1')
    assert q['alignment']=='nearest_luma_monotonic'
    assert q['matched_frames']==q['encoded_frames']>0
    assert q['ssim'] is not None and q['ssim']>.90


def test_missing_reference_is_reported_without_path(tmp_path):
    result=run({'missing':{'path':str(tmp_path/'missing.mp4'),'reference':'local_original'}},1,1)
    assert result==[dict(category='missing',status='skipped',reason='source_unavailable_or_invalid')]
    assert str(tmp_path) not in str(result)
