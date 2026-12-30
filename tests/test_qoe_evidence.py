from pathlib import Path
import json
from bridge.qoe import Event, QoEStore
from bridge.inventory import Inventory

ROOT=Path(__file__).resolve().parents[1]

def test_embedded_adapters_and_schema_match():
    adapter=(ROOT/'bridge/qoe_browser.js').read_text().strip()
    for name in ('blackbox-portable-dashboard.html','bridge/footage_browser.html'):
        text=(ROOT/name).read_text()
        embedded=text.split('/* QOE_ADAPTER_BEGIN */',1)[1].split('/* QOE_ADAPTER_END */',1)[0].strip()
        assert embedded==adapter
    assert json.loads((ROOT/'bridge/contracts/qoe-v1.json').read_text())==Event.model_json_schema()

def test_measurements_and_objectives_are_bounded(tmp_path):
    store=QoEStore(Inventory(tmp_path/'db'))
    assert store.measurement('search',25,'proxy')
    assert not store.measurement('private query',1,'proxy')
    store.queue.join()
    report=store.summary()
    assert report['search_ms']['n']==1
    assert report['search_ms']['p95']==25
    assert all(x['status']=='insufficient' for x in report['objectives'])

def test_visual_and_resource_evidence_is_independent(tmp_path):
    store=QoEStore(Inventory(tmp_path/'db'))
    common=dict(session_id='a'*32,trace_id='a'*32,span_id='b'*16,asset_id='c'*64,
                platform='web',monotonic_ms=1)
    events=[Event(**common,sequence=0,kind='visual',quality_model='vmaf_v0_6_1',quality_score=82),
            Event(**common,sequence=1,kind='resources',cpu_ms=123,peak_rss_bytes=1000)]
    store.persist(events)
    report=store.summary()
    assert report['scores']['visual']==82
    assert report['summary']['cpu_ms']['p50']==123
    assert report['summary']['ttff_ms']['n']==0



def test_benchmark_comparison_rejects_missing_and_incomparable_evidence():
    from tools.qoe_benchmark import compare_reports
    case={'case':'one','profile':'standard','bytes':100,'encode_ms':20,'metrics':{'vmaf':90,'ssim':.95}}
    baseline={'machine':'arm','ffmpeg':'a','normalization':{},'cases':[case]}
    candidate={**baseline,'cases':[{**case,'metrics':{'vmaf':85,'ssim':.95}}]}
    assert compare_reports(baseline,candidate)[0]['review']
    assert not compare_reports(baseline,baseline)[0]['review']
    assert any(x['review'] for x in compare_reports(baseline,{**baseline,'cases':[]}))
    assert any(x.get('reason')=='incomparable machine' for x in compare_reports(baseline,{**baseline,'machine':'x86'}))

def test_objectives_do_not_mix_cloud_and_local():
    from bridge.qoe import aggregate, quality_objectives
    rows=[dict(source='local',cache='miss',ttff_ms=3000),
          dict(source='cloud',cache='miss',ttff_ms=60000),
          dict(source='local',cache='server',ttff_ms=100)]
    objectives={r['name']:r for r in quality_objectives(aggregate(rows),[],rows)}
    assert objectives['local_cold_ttff_p95_ms']['value']==3000
    assert objectives['local_cold_ttff_p95_ms']['n']==1
    assert objectives['local_cold_ttff_p95_ms']['status']=='insufficient'
