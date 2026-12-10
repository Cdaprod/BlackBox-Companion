"""Exercise encoder control-plane responsiveness without loading model weights."""
import json
import sys
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from pathlib import Path
from dataclasses import dataclass

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agents/perception"))
from service import make_server,EncoderState

@dataclass(frozen=True)
class Space:
    dimensions: int = 256

class FakeProvider:
    space = Space()
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
    def images(self, images):
        self.image_batch_sizes=getattr(self,'image_batch_sizes',[])+[len(images)]
        return [[1.0]+[0.0]*255 for _ in images]
    video_space=Space()
    def video(self,images,timestamps):
        if len(images)!=3 or len(timestamps)!=3 or not timestamps[0]<timestamps[1]<timestamps[2]:raise ValueError('Invalid sequence')
        return [1.0]+[0.0]*255
    def synthetic_probe(self,modality):
        return {'state':'verified','modality':modality,'dimensions':256,'norm':1.0,'synthetic_only':True}
    def query(self, value):
        if value == "hold":
            self.entered.set()
            if not self.release.wait(8):
                raise RuntimeError("test deadline")
        return [1.0] + [0.0] * 255

class EncoderHTTPTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakeProvider()
        self.credential = "fixture-" + "x" * 32
        self.server = make_server(self.provider, self.credential, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:" + str(self.server.server_port)
    def tearDown(self):
        self.provider.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)
    def call(self, path, body=None, authenticated=True):
        headers = {"Content-Type": "application/json"}
        if authenticated:
            headers["Authorization"] = "Bearer " + self.credential
        request = urllib.request.Request(self.url + path, headers=headers,
            data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=2) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as err:
            return err.code, json.load(err)
    def test_space_responds_while_inference_is_active(self):
        results = []
        errors = []
        def run():
            try:
                results.append(self.call("/query", {"query": "hold"}))
            except Exception as err:
                errors.append(err)
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        try:
            self.assertTrue(self.provider.entered.wait(2))
            self.assertEqual(self.call("/space"), (200, {"dimensions": 256}))
            self.assertEqual(self.call("/query", {"query": "second"})[0], 503)
            self.assertEqual(self.call("/space", authenticated=False)[0], 401)
        finally:
            self.provider.release.set()
            worker.join(3)
        self.assertFalse(errors)
        self.assertEqual(results[0][0], 200)
        self.assertEqual(self.call("/query", {"query": "next"})[0], 200)
    def test_six_images_use_single_batch_provider_call(self):
        import base64,io
        from PIL import Image
        im=io.BytesIO();Image.new('RGB',(64,32),'blue').save(im,'JPEG')
        frame=base64.b64encode(im.getvalue()).decode()
        self.assertEqual(self.call('/capabilities')[1]['image_batch_max'],6)
        with patch('service.memory_pressure',return_value='normal'):
            status,result=self.call('/images',{'frames':[frame]*6})
        self.assertEqual(status,200)
        self.assertEqual(len(result['vectors']),6)
        self.assertEqual(self.provider.image_batch_sizes,[6])
        self.assertEqual(result['batch']['forward_passes'],1)
        with patch('service.memory_pressure',return_value='warning'):
            status,result=self.call('/images',{'frames':[frame]*6})
        self.assertEqual(status,200)
        self.assertEqual(result['batch']['forward_passes'],2)
        self.assertEqual(self.provider.image_batch_sizes,[6,3,3])
        self.assertEqual(self.call('/images',{'frames':[frame]*7})[0],422)
    def test_qualified_provider_exposes_extended_batch_and_execution(self):
        import base64,io
        from PIL import Image
        im=io.BytesIO();Image.new('RGB',(64,32),'blue').save(im,'JPEG')
        frame=base64.b64encode(im.getvalue()).decode()
        self.provider.max_batch=12
        self.provider.execution={'engine':'mlx','precision':'bfloat16'}
        caps=self.call('/capabilities')[1]
        self.assertEqual(caps['image_batch_max'],12)
        self.assertEqual(caps['execution'],self.provider.execution)
        with patch('service.memory_pressure',return_value='normal'):
            status,result=self.call('/images',{'frames':[frame]*12})
        self.assertEqual(status,200)
        self.assertEqual(len(result['vectors']),12)
        self.assertEqual(result['execution'],self.provider.execution)
        self.assertEqual(self.provider.image_batch_sizes,[12])
        self.assertEqual(self.call('/images',{'frames':[frame]*13})[0],422)
        self.assertEqual(self.call('/query',{'query':'test'})[1]['execution'],self.provider.execution)

    def test_startup_and_failure_are_visible_before_model_exists(self):
        state=EncoderState()
        server=make_server(None,self.credential,0,state=state)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        old=self.url;self.url='http://127.0.0.1:'+str(server.server_port)
        try:
            self.assertEqual(self.call('/health')[1]['state'],'initializing')
            self.assertEqual(self.call('/space')[0],503)
            self.assertEqual(self.call('/query',{'query':'test'})[0],503)
            self.assertEqual(self.call('/health',authenticated=False)[0],401)
            state.failed(RuntimeError('private details'))
            self.assertEqual(self.call('/health')[1]['error_type'],'RuntimeError')
            state.ready(self.provider)
            self.assertEqual(self.call('/space')[0],200)
            self.assertEqual(self.call('/health')[1]['state'],'ready')
        finally:
            self.url=old;server.shutdown();server.server_close();thread.join(3)

    def test_multimodal_probe_is_opt_in_and_synthetic_only(self):
        self.assertFalse(self.call('/capabilities')[1]['synthetic_multimodal_probe'])
        self.assertEqual(self.call('/probe-modality',{'modality':'audio'})[0],404)
        with patch('service.ENABLE_SYNTHETIC_MULTIMODAL',True),patch('service.memory_pressure',return_value='normal'):
            self.assertTrue(self.call('/capabilities')[1]['synthetic_multimodal_probe'])
            self.assertFalse(self.call('/capabilities')[1]['audio'])
            self.assertFalse(self.call('/capabilities')[1]['video'])
            self.assertEqual(self.call('/probe-modality',{'modality':'audio'},authenticated=False)[0],401)
            self.assertEqual(self.call('/probe-modality',{'modality':'audio','data':'arbitrary bytes'})[0],422)
            for modality in ('audio','video'):
                status,report=self.call('/probe-modality',{'modality':modality})
                self.assertEqual(status,200)
                self.assertEqual(report['modality'],modality)
                self.assertTrue(report['synthetic_only'])
        with patch('service.ENABLE_SYNTHETIC_MULTIMODAL',True),patch('service.memory_pressure',return_value='warning'):
            self.assertEqual(self.call('/probe-modality',{'modality':'video'})[0],503)

    def test_video_sequence_route_requires_opt_in_and_rejects_bad_times(self):
        import base64,io
        from PIL import Image
        im=io.BytesIO();Image.new('RGB',(64,32),'blue').save(im,'JPEG')
        frame=base64.b64encode(im.getvalue()).decode()
        body={'frames':[frame]*3,'timestamps':[0.,.5,1.]}
        self.assertEqual(self.call('/video-sequence',body)[0],404)
        with patch('service.ENABLE_SAMPLED_VIDEO',True),patch('service.memory_pressure',return_value='normal'):
            caps=self.call('/capabilities')[1]
            self.assertTrue(caps['video']);self.assertFalse(caps['audio'])
            self.assertEqual(self.call('/video-sequence',body,authenticated=False)[0],401)
            status,result=self.call('/video-sequence',body)
            self.assertEqual(status,200)
            self.assertEqual(result['coverage'],'ordered_sampled_frames')
            self.assertEqual(result['timestamps'],body['timestamps'])
            self.assertEqual(len(result['vectors']),1)
            self.assertEqual(self.call('/video-sequence',{**body,'timestamps':[0.,1.,.5]})[0],422)
            self.assertEqual(self.call('/video-sequence',{**body,'frames':[frame]*4})[0],422)
        with patch('service.ENABLE_SAMPLED_VIDEO',True),patch('service.memory_pressure',return_value='warning'):
            self.assertEqual(self.call('/video-sequence',body)[0],503)

    def test_prepared_caption_route_is_bounded_and_opt_in(self):
        import base64,io,hashlib
        from PIL import Image
        im=io.BytesIO();Image.new('RGB',(384,216),'blue').save(im,'JPEG')
        raw=im.getvalue();frame=base64.b64encode(raw).decode()
        self.assertEqual(self.call('/captions',{'frames':[frame]})[0],404)
        class FakeCaptioner:
            max_frames=24
            def capabilities(self):return {'contract':'independent-frame-caption-v1','max_frames':24}
            def generate(self,images):return {'captions':['A blue rectangle fills the image']*len(images),**self.capabilities()}
        server=make_server(self.provider,self.credential,0,captioner=FakeCaptioner())
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        old=self.url;self.url='http://127.0.0.1:'+str(server.server_port)
        try:
            self.assertEqual(self.call('/capabilities')[1]['captioning']['max_frames'],24)
            self.assertEqual(self.call('/captions',{'frames':[frame]},authenticated=False)[0],401)
            with patch('service.memory_pressure',return_value='normal'):
                status,result=self.call('/captions',{'frames':[frame]*24})
                self.assertEqual(status,200)
                self.assertEqual(result['frame_sha256'],[hashlib.sha256(raw).hexdigest()]*24)
                self.assertEqual(len(result['captions']),24)
                self.assertEqual(self.call('/captions',{'frames':[frame]*25})[0],422)
                self.assertEqual(self.call('/captions',{'frames':[frame],'prompt':'other'})[0],422)
            with patch('service.memory_pressure',return_value='warning'):
                self.assertEqual(self.call('/captions',{'frames':[frame]})[0],503)
        finally:
            self.url=old;server.shutdown();server.server_close();thread.join(3)

    def test_caption_releases_visual_residency_before_inference(self):
        import base64,io
        from PIL import Image
        events=[]
        self.provider.suspend_for_caption=lambda:events.append('suspend')
        class Captioner:
            max_frames=24
            def generate(self,images):
                events.append('caption')
                return {'captions':['A blue rectangle fills the image']*len(images)}
        server=make_server(self.provider,self.credential,0,captioner=Captioner())
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        old=self.url;self.url='http://127.0.0.1:'+str(server.server_port)
        im=io.BytesIO();Image.new('RGB',(64,32),'blue').save(im,'JPEG')
        frame=base64.b64encode(im.getvalue()).decode()
        try:
            with patch('service.memory_pressure',return_value='normal'):
                self.assertEqual(self.call('/captions',{'frames':[frame]})[0],200)
                self.assertEqual(events,['suspend','caption'])
                self.assertEqual(self.call('/query',{'query':'next'})[0],200)
            events.clear()
            with patch('service.memory_pressure',side_effect=['normal','warning']):
                self.assertEqual(self.call('/captions',{'frames':[frame]})[0],503)
                self.assertEqual(events,['suspend'])
        finally:
            self.url=old;server.shutdown();server.server_close();thread.join(3)

    def test_invalid_input_releases_admission_slot(self):
        self.assertEqual(self.call("/query", {})[0], 422)
        self.assertEqual(self.call("/query", {"query": "next"})[0], 200)

class IsolatedRuntimeTests(unittest.TestCase):
    def test_mlx_runtime_reexec_uses_qualified_venv(self):
        import tempfile
        from service import isolate_runtime
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);service=root/'service.py';service.touch()
            venv=root/'venv';site=venv/'lib/python3.13/site-packages';site.mkdir(parents=True)
            (venv/'pyvenv.cfg').touch();(venv/'bin').mkdir();python=venv/'bin/python';python.touch()
            marker=root/'mlx-runtime.json';marker.write_text(json.dumps({'site_packages':str(site)}))
            with patch('service.__file__',str(service)),patch('service.sys.prefix',str(root/'legacy')),patch('service.sys.argv',[str(service),'--device','mps']),patch('os.execv') as execv:
                isolate_runtime()
                execv.assert_called_once_with(str(python),[str(python),str(service.resolve()),'--device','mps'])
            with patch('service.__file__',str(service)),patch('service.sys.prefix',str(venv)),patch('os.execv') as execv,patch.dict('os.environ',{},clear=True):
                isolate_runtime()
                execv.assert_not_called()
                import os
                self.assertEqual(os.environ['HF_HUB_OFFLINE'],'1')
                self.assertEqual(os.environ['TRANSFORMERS_OFFLINE'],'1')
            marker.unlink()
            with patch('service.__file__',str(service)),patch('os.execv') as execv:
                isolate_runtime();execv.assert_not_called()

class CommissionRollbackTests(unittest.TestCase):
    def test_multimodal_probe_restores_working_source_on_success_and_failure(self):
        import commission_batched_encoder as helper
        import tempfile,plistlib,uuid
        from contextlib import ExitStack
        for fail_video in (False,True):
            with tempfile.TemporaryDirectory() as directory:
                root=Path(directory).resolve()
                release=root/'.runtime/releases/current';release.mkdir(parents=True)
                candidate=root/'agents/perception';candidate.mkdir(parents=True)
                originals={'service.py':b'prior service','embedding_provider.py':b'prior provider'}
                for name,content in originals.items():(release/name).write_bytes(content)
                (candidate/'service.py').write_text('ENABLE_SYNTHETIC_MULTIMODAL = False\n')
                (candidate/'embedding_provider.py').write_text('candidate provider')
                python=release/'python';python.touch()
                cfg=release/'config.json';cfg.write_text(json.dumps(dict(token=uuid.uuid4().hex)))
                plist=root/'agent.plist'
                plist.write_bytes(plistlib.dumps({'Label':helper.LABEL,'ProgramArguments':[str(python),str(release/'service.py'),'--config',str(cfg)]}))
                space={'dimensions':2};launches=[];gates=[]
                def gate(enabled):
                    gates.append(enabled)
                    return {'active_batches':0,'keyword_busy':False,'sampling_jobs':0}
                def launch(*args):launches.append((release/'service.py').read_bytes())
                def request(path,credential,body=None,timeout=90):
                    if path=='/images':
                        n=len(body['frames'])
                        return {'space':space,'vectors':[[1.,0.] for _ in range(n)],'batch':{'images':n,'forward_passes':1,'pressure':'normal'}}
                    if path=='/query':return {'space':space,'vectors':[[1.,0.]]}
                    if path=='/capabilities':return {'image_batch_max':6,'image_batch_forward':True,'synthetic_multimodal_probe':True,'audio':False,'video':False}
                    if path=='/probe-modality':
                        if fail_video and body['modality']=='video':raise RuntimeError('synthetic fixture failure')
                        return {'state':'verified','modality':body['modality'],'dimensions':2,'norm':1.,'synthetic_only':True}
                    raise AssertionError(path)
                with ExitStack() as stack:
                    for name,value in [('ROOT',root),('PLIST',plist),('gate',gate),('launch',launch),('request',request),('await_space',lambda token,expected=None:space)]:
                        stack.enter_context(patch.object(helper,name,value))
                    stack.enter_context(patch.object(helper.subprocess,'run'))
                    stack.enter_context(patch.object(helper.subprocess,'check_output',return_value=json.dumps(['a','b','c'])))
                    if fail_video:
                        with self.assertRaisesRegex(RuntimeError,'synthetic fixture failure'):helper.commission(True)
                    else:helper.commission(True)
                self.assertEqual(gates,[True,False])
                self.assertEqual(launches,[b'ENABLE_SYNTHETIC_MULTIMODAL = True\n',originals['service.py']])
                for name,content in originals.items():self.assertEqual((release/name).read_bytes(),content)

class CaptionProcessIsolationTests(unittest.TestCase):
    def test_worker_diagnostics_are_allowlisted(self):
        from caption_provider import last_worker_phase
        self.assertEqual(last_worker_phase(b'private text\nCAPTION_PHASE:load\nCAPTION_PHASE:batch\nprivate error'),'batch')
        self.assertEqual(last_worker_phase(b'CAPTION_PHASE:private media\nsecret'),'unknown')
        self.assertEqual(last_worker_phase(None),'unknown')

    def test_exclusive_caption_contract_preserves_input_and_identity(self):
        import tempfile
        from PIL import Image
        from caption_provider import CaptionProvider,REVISION
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);checkpoint=root/REVISION;checkpoint.mkdir()
            receipt=root/'qualification.json';receipt.write_text(json.dumps({'report':{
                'checkpoint':REVISION,'state':'review_required','sample_count':24,'valid':24,
                'matched_top1':22,'mean_paired_cosine':.65,'mean_shuffled_cosine':.20}}))
            provider=CaptionProvider(checkpoint,receipt,lambda:'normal')
            image=Image.new('RGB',(32,16),(17,29,41))
            expected={**provider.capabilities(),'captions':['A colored rectangle fills the image'],'inference_seconds':1.,'elapsed_seconds':2.}
            with patch.object(provider,'_generate_local',return_value=expected) as run:
                result=provider.generate([image])
                self.assertEqual(result['captions'],expected['captions'])
                self.assertIs(run.call_args.args[0][0],image)
            with patch.object(provider,'_generate_local',side_effect=RuntimeError('pressure')):
                with self.assertRaisesRegex(RuntimeError,'pressure'):provider.generate([image])
            with patch.object(provider,'_generate_local',return_value={**expected,'producer':'wrong'}):
                with self.assertRaisesRegex(ValueError,'identity'):provider.generate([image])

    def test_caption_deadline_terminates_only_active_work_and_cancels(self):
        from caption_provider import caption_deadline
        timers=[]
        class FakeTimer:
            def __init__(self,seconds,callback):
                self.seconds=seconds;self.callback=callback;self.cancelled=False;timers.append(self)
            def start(self):pass
            def cancel(self):self.cancelled=True
        with patch('caption_provider.Timer',FakeTimer),patch('caption_provider.os._exit') as terminate:
            with caption_deadline():
                self.assertEqual(timers[-1].seconds,75)
                timers[-1].callback()
                timers[-1].callback()
            terminate.assert_called_once_with(75)
            self.assertTrue(timers[-1].cancelled)
            terminate.reset_mock()
            with caption_deadline():pass
            timers[-1].callback()
            terminate.assert_not_called()

    def test_caption_deadline_recovers_a_real_stuck_process(self):
        import subprocess
        code="import sys,time;sys.path.insert(0,sys.argv[1]);from caption_provider import caption_deadline\nwith caption_deadline(.05):time.sleep(5)"
        result=subprocess.run([sys.executable,'-c',code,str(Path(__file__).resolve().parents[1]/'agents/perception')],capture_output=True,timeout=3)
        self.assertEqual(result.returncode,75)


    def test_worker_causal_failure_survives_cleanup(self):
        from caption_provider import last_worker_failure
        self.assertEqual(last_worker_failure(b'CAPTION_PHASE:batch\nCAPTION_FAILURE:batch:IndexError\nCAPTION_PHASE:cleanup\nCAPTION_FAILURE:cleanup:RuntimeError'),('batch','IndexError'))
        self.assertEqual(last_worker_failure(b'CAPTION_FAILURE:batch:private secret'),('unknown','unknown'))

    def test_batch_isolation_preserves_order_and_bounds_attempts(self):
        from caption_provider import bounded_caption_batch
        calls=[]
        def generate(items):
            calls.append(list(items))
            if len(items)>3:raise IndexError('mixed batch fixture')
            return ['caption '+str(x) for x in items]
        values,stats=bounded_caption_batch(list(range(12)),generate,lambda:'normal')
        self.assertEqual(values,['caption '+str(x) for x in range(12)])
        self.assertEqual(stats,{'attempts':7,'splits':3})
        self.assertEqual(len(calls),7)
        calls.clear()
        with self.assertRaises(IndexError):
            bounded_caption_batch(list(range(12)),generate,lambda:'normal',max_attempts=1)
        self.assertEqual(len(calls),1)

    def test_missing_captions_recover_individually_without_overwriting(self):
        from caption_provider import recover_missing_captions
        calls=[]
        def single(image):
            calls.append(image)
            return 'A blue rectangle on white background' if image==1 else 'invalid'
        valid='A red square on white background'
        values,count=recover_missing_captions([0,1,2,3],[valid,None,'bad',None],single,lambda:'normal',lambda:True,limit=2)
        self.assertEqual(values,[valid,'A blue rectangle on white background',None,None])
        self.assertEqual(calls,[1,2])
        self.assertEqual(count,2)
        values,count=recover_missing_captions([0],[None],single,lambda:'normal',lambda:False)
        self.assertEqual((values,count),([None],0))
        with self.assertRaisesRegex(RuntimeError,'pressure'):
            recover_missing_captions([0],[None],single,lambda:'warning',lambda:True)

    def test_pressure_recovery_waits_only_for_warning(self):
        from caption_provider import recover_load_pressure
        states=iter(['warning','warning','normal'])
        released=[]
        self.assertTrue(recover_load_pressure(lambda:next(states),lambda:released.append(1),sleep=lambda _:None))
        self.assertEqual(len(released),2)
        with self.assertRaises(RuntimeError):
            recover_load_pressure(lambda:'critical',lambda:self.fail('critical pressure must not retry'))
        with self.assertRaises(RuntimeError):
            recover_load_pressure(lambda:'warning',lambda:None,seconds=0)

    def test_partial_batch_retains_independent_successes(self):
        from caption_provider import bounded_caption_batch
        calls=[]
        def generate(items):
            calls.append(list(items))
            if 0 in items:raise ValueError('bad frame')
            return [str(x) for x in items]
        values,stats=bounded_caption_batch(list(range(4)),generate,lambda:'normal',partial=True)
        self.assertEqual(values,[None,'1','2','3'])
        self.assertLessEqual(stats['attempts'],7)
        with self.assertRaises(RuntimeError):
            bounded_caption_batch([0],generate,lambda:'normal',partial=True)

    def test_batch_isolation_never_retries_under_pressure(self):
        from caption_provider import bounded_caption_batch
        calls=[]
        def generate(items):
            calls.append(list(items))
            raise RuntimeError('fixture')
        def pressure():return 'normal' if not calls else 'critical'
        with self.assertRaises(RuntimeError):
            bounded_caption_batch([1,2,3],generate,pressure)
        self.assertEqual(calls,[[1,2,3]])

if __name__ == "__main__":
    unittest.main()
