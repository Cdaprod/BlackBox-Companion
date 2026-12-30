import threading
import pytest

from bridge.media_representations import ProxyEncoder, ProxyFailure
from tools.qoe_workload_benchmark import distribution


def test_inflight_cancel_reaps_encoder_and_releases_slot(tmp_path, monkeypatch):
    entered=threading.Event()
    done=threading.Event()
    cancel=threading.Event()
    class Process:
        returncode=None
        def wait(self):
            entered.set()
            assert done.wait(3)
            return self.returncode
        def poll(self):
            return self.returncode
        def kill(self):
            self.returncode=-9
            done.set()
    process=Process()
    monkeypatch.setattr('bridge.media_representations.subprocess.Popen',lambda *a,**kw:process)
    def stop():
        assert entered.wait(3)
        cancel.set()
    worker=threading.Thread(target=stop)
    worker.start()
    encoder=ProxyEncoder()
    try:
        with pytest.raises(ProxyFailure,match='cancelled'):
            encoder.encode(tmp_path/'source.mp4','standard',0,1,cancel)
    finally:
        done.set()
        worker.join(timeout=3)
    assert process.returncode==-9
    assert encoder.slot.acquire(blocking=False)
    encoder.slot.release()


def test_distribution_reports_sample_count_and_empty():
    assert distribution([])==dict(n=0,p50=None,p95=None)
    assert distribution([1,2,3,4,5])==dict(n=5,p50=3,p95=5)


def test_fitness_task_keeps_scope_and_release_boundary():
    from tools.qoe_workload_benchmark import fitness_task
    metrics={k:dict(n=15,p95=v) for k,v in
             [('encoder_queue_ms',400),('proxy_encoding_ms',120),('proxy_validation_ms',50)]}
    results={side:{'concurrent_proxy':{'metrics':metrics}} for side in ('baseline','candidate')}
    task=fitness_task(results,'ecaa0ed')
    assert task['deficiency']=='encoder_queue_ms'
    assert task['sample_count']==15
    assert task['automatic_activation'] is False
    assert 'Exploratory' in task['qualification']
    assert '--baseline-ref ecaa0ed' in task['reproduction']


def test_quality_worklist_separates_missing_evidence_from_misses():
    from bridge.qoe import quality_worklist
    objectives=[dict(name='search_p95_ms',status='insufficient',n=1,value=None,target=500),
                dict(name='replay_p95_ms',status='missed',n=25,value=180,target=100),
                dict(name='seek_p95_ms',status='met',n=25,value=10,target=250)]
    tasks=quality_worklist(objectives,[dict(build='abc')])
    assert [t['task']['kind'] for t in tasks]==['investigate','collect_evidence']
    assert tasks[0]['task']['baseline_builds']==['abc']
    assert all(not t['task']['automatic_activation'] for t in tasks)
