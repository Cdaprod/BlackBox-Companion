"""Exercise streaming disconnects through ASGI and a real loopback HTTP socket."""
import asyncio
import json
import socket
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI
from bridge.production import install
from bridge.render_executor import RenderCancelled
from test_render_executor import studio


@pytest.fixture
def review():
    class Service:
        def __init__(self):
            self.entered=threading.Event()
            self.retired=threading.Event()
            self.lock=threading.Lock()
            self.state=None
            self.phase='delivery'
            self.transport=None
        def record_stream_transport(self,job_id,state):
            assert job_id=='b'*32
            self.transport=state
        def stream_saved(self, revision, plan_id, confirmed, sink, *, maximum_bytes, cancel_event, alignment_review):
            assert alignment_review is False
            with self.lock:
                self.entered.set()
                try:
                    if self.phase=='acquisition':
                        while not cancel_event.wait(.01):pass
                        raise RenderCancelled()
                    if self.phase=='encoded':
                        sink(b'x'*65536)
                        self.state='completed'
                        return {'job_id':'b'*32}
                    while not cancel_event.is_set():sink(b'x'*65536)
                    raise RenderCancelled()
                except RenderCancelled:
                    self.state='cancelled'
                    raise
                finally:
                    # Cleanup must finish even within Starlette's cancelled
                    # response scope, rather than racing worker finalization.
                    time.sleep(.05)
                    self.retired.set()
    service=Service()
    class Production:
        rendering=service
        def render_plan(self, revision):return {'plan_id':'a'*64}
    app=FastAPI()
    install(app,Production(),lambda req:None)
    return app,service


@pytest.mark.parametrize('spec,phase', [('2.3','delivery'),('2.4','delivery'),('2.3','acquisition'),('2.4','encoded')])
def test_asgi_disconnect_retires_worker_before_request_returns(review,spec,phase):
    app,service=review
    service.phase=phase
    async def run():
        body=json.dumps({'plan_id':'a'*64,'confirmed':True}).encode()
        sent=False
        disconnected=asyncio.Event()
        async def receive():
            nonlocal sent
            if not sent:
                sent=True
                return {'type':'http.request','body':body,'more_body':False}
            if phase=='acquisition':
                while not service.entered.is_set():await asyncio.sleep(.001)
                return {'type':'http.disconnect'}
            await disconnected.wait()
            return {'type':'http.disconnect'}
        async def send(event):
            if event['type']=='http.response.body' and event.get('body'):
                disconnected.set()
                if spec=='2.4':raise OSError('Connection reset by peer')
                await asyncio.sleep(1)
        scope={'type':'http','asgi':{'version':'3.0','spec_version':spec},
               'http_version':'1.1','method':'POST','scheme':'http',
               'path':'/api/media/compositions/revision/stream-review','raw_path':b'/',
               'query_string':b'','headers':[(b'content-type',b'application/json')],
               'server':('127.0.0.1',80),'client':('127.0.0.1',1000)}
        try:await asyncio.wait_for(app(scope,receive,send),5)
        except Exception as error:
            # ASGI 2.4 reports ClientDisconnect; pre-header cancellation reports
            # RenderCancelled. Neither may leave acquisition/producer running.
            assert type(error).__name__ in ('ClientDisconnect','RenderCancelled')
        assert service.retired.is_set()
        assert service.state==('completed' if phase=='encoded' else 'cancelled')
        if phase=='encoded':assert service.transport=='interrupted'
        assert not service.lock.locked()
    asyncio.run(run())


def test_real_http_abort_retires_backpressured_producer(review):
    app,service=review
    listener=socket.socket()
    listener.bind(('127.0.0.1',0))
    server=uvicorn.Server(uvicorn.Config(app,log_level='critical',lifespan='off'))
    worker=threading.Thread(target=server.run,kwargs={'sockets':[listener]},daemon=True)
    worker.start()
    deadline=time.monotonic()+5
    while not server.started and time.monotonic()<deadline:time.sleep(.01)
    assert server.started
    try:
        with socket.create_connection(listener.getsockname(),timeout=3) as client:
            body=json.dumps({'plan_id':'a'*64,'confirmed':True}).encode()
            client.sendall(b'POST /api/media/compositions/revision/stream-review HTTP/1.1\r\n'
                           b'Host: localhost\r\nContent-Type: application/json\r\nContent-Length: '+str(len(body)).encode()+b'\r\n\r\n'+body)
            assert b'200 OK' in client.recv(4096)
            # Close without draining the unbounded producer's response.
        assert service.retired.wait(3)
        assert service.state=='cancelled'
        assert not service.lock.locked()
    finally:
        server.should_exit=True
        worker.join(5)
        listener.close()
        assert not worker.is_alive()


def test_encoding_abort_reaps_ffmpeg_and_closes_pipe(tmp_path,monkeypatch):
    """A failed consumer cannot leave a live FFmpeg process or open pipe."""
    import subprocess
    from bridge.render_executor import RenderExecutor
    processes=[]
    original=subprocess.Popen
    def capture(*args,**kwargs):
        process=original(*args,**kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(subprocess,'Popen',capture)
    command=['ffmpeg','-v','error','-f','lavfi','-i',
             'testsrc2=size=320x180:rate=30','-t','60',
             '-c:v','libx264','-preset','ultrafast','-threads','1']
    def abort(chunk):raise RenderCancelled()
    executor=object.__new__(RenderExecutor)
    with pytest.raises(RenderCancelled):
        executor._render_fragmented(command,abort,lambda:None,
            maximum_bytes=1024*1024,deadline=time.monotonic()+10)
    assert len(processes)==1
    assert processes[0].poll() is not None
    assert processes[0].stdout.closed
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('streaming',[False,True])
def test_shutdown_cancels_scoped_wait_and_releases_mutex(studio,streaming):
    from contextlib import contextmanager
    native,composition,service,app,allowed,paths=studio
    entered=threading.Event();retired=threading.Event()
    @contextmanager
    def lease(scope,check):
        try:
            entered.set()
            while True:
                check()
                time.sleep(.01)
            yield
        finally:retired.set()
    service.resolve_scoped=lease
    revision=composition['revision_id'];plan=native.production.render_plan(revision)
    errors=[]
    if streaming:
        def execute():
            try:service.stream_saved(revision,plan['plan_id'],True,lambda chunk:None)
            except RenderCancelled:errors.append('cancelled')
        worker=threading.Thread(target=execute)
        worker.start()
    else:
        job=service.submit(revision,plan['plan_id'],True)
    assert entered.wait(3)
    assert service.shutdown(timeout=3)=={'clean':True}
    assert retired.is_set()
    assert not service.lock.locked()
    assert not service._workers
    assert not service.cancellations
    assert not list(service.root.iterdir())
    if streaming:
        worker.join(1)
        assert not worker.is_alive()
        assert errors==['cancelled']
    else:assert service.status(job['job_id'])['state']=='cancelled'
    with pytest.raises(ValueError,match='shutting down'):
        service.submit(revision,plan['plan_id'],True)


def test_shutdown_reports_unclean_worker_without_claiming_success(studio):
    native,composition,service,app,allowed,paths=studio
    release=threading.Event()
    worker=threading.Thread(target=release.wait)
    worker.start()
    service._workers['fixture']=worker
    try:
        with pytest.raises(RuntimeError,match='shutdown incomplete'):
            service.shutdown(timeout=.01)
    finally:
        release.set();worker.join(1)


@pytest.mark.parametrize('phase',['probe','decode'])
def test_inspection_cancel_reaps_subprocess(monkeypatch,phase):
    import subprocess
    import sys
    from bridge.render_executor import probe,validate_decode
    original=subprocess.Popen;processes=[];stop=threading.Event()
    def launch(command,**kwargs):
        assert command[0]==('ffprobe' if phase=='probe' else 'ffmpeg')
        process=original([sys.executable,'-c','import time;time.sleep(30)'],**kwargs)
        processes.append(process)
        stop.set()
        return process
    monkeypatch.setattr(subprocess,'Popen',launch)
    def check():
        if stop.is_set():raise RenderCancelled()
    began=time.monotonic()
    with pytest.raises(RenderCancelled):
        (probe if phase=='probe' else validate_decode)('fixture.mp4',check)
    assert time.monotonic()-began<4
    assert len(processes)==1 and processes[0].poll() is not None
    if phase=='probe':assert processes[0].stdout.closed


def test_hash_checks_cancellation_between_blocks(tmp_path):
    from bridge.render_executor import file_digest
    path=tmp_path/'fixture.bin';path.write_bytes(b'x'*(3*1024*1024))
    checks=[]
    def check():
        checks.append(1)
        if len(checks)==3:raise RenderCancelled()
    with pytest.raises(RenderCancelled):file_digest(path,check)
    assert len(checks)==3
    assert path.stat().st_size==3*1024*1024


@pytest.mark.parametrize('mode',['capacity','deadline'])
def test_inspection_output_and_runtime_are_bounded(mode):
    import sys
    from bridge.render_executor import checked_process
    code='import os;os.write(1,b"x"*65536)' if mode=='capacity' else 'import time;time.sleep(30)'
    with pytest.raises(ValueError if mode=='capacity' else TimeoutError):
        checked_process([sys.executable,'-c',code],timeout=.2,
                        maximum_output=128 if mode=='capacity' else 0)


@pytest.mark.parametrize('phase',['probe','decode'])
@pytest.mark.parametrize('operation',['shutdown','revoke'])
def test_render_inspection_interruption_retires_actual_job(studio,monkeypatch,phase,operation):
    import subprocess
    import sys
    native,composition,service,app,allowed,paths=studio
    original=subprocess.Popen;entered=threading.Event();processes=[]
    def launch(command,**kwargs):
        target=(command[0]=='ffprobe') if phase=='probe' else ('-xerror' in command)
        if target:
            process=original([sys.executable,'-c','import time;time.sleep(30)'],**kwargs)
            processes.append(process);entered.set()
            return process
        return original(command,**kwargs)
    monkeypatch.setattr(subprocess,'Popen',launch)
    revision=composition['revision_id'];plan=native.production.render_plan(revision)
    job=service.submit(revision,plan['plan_id'],True)
    assert entered.wait(10)
    if operation=='shutdown':service.shutdown(timeout=3)
    else:
        allowed['value']=False
        for task in list(service.tasks.values()):task.join(3)
    result=service.status(job['job_id'])
    assert result['state']==('cancelled' if operation=='shutdown' else 'failed')
    assert not service.lock.locked()
    assert not service._workers
    assert not service.cancellations
    assert not list(service.root.iterdir())
    assert len(processes)==1 and processes[0].poll() is not None


def test_receipt_contention_is_bounded_on_owning_worker(studio,monkeypatch):
    import sqlite3
    native,composition,service,app,allowed,paths=studio
    job={'job_id':'c'*32,'revision':composition['revision_id'],'state':'queued'}
    service._save(job)
    statements=[];connect=native.r.inventory.connect
    def traced():
        connection=connect();connection.set_trace_callback(statements.append)
        return connection
    monkeypatch.setattr(native.r.inventory,'connect',traced)
    with native.r.db() as blocked:
        blocked.execute('BEGIN IMMEDIATE')
        began=time.monotonic()
        with pytest.raises(sqlite3.OperationalError,match='locked'):
            service._save(job,progress=.5)
        # Assert the SQLite bound directly; allow scheduling jitter on the
        # shared host while still rejecting the default thirty-second wait.
        assert 'PRAGMA busy_timeout=1000' in statements
        assert time.monotonic()-began<5
        blocked.rollback()
    assert service.status(job['job_id'])['state']=='queued'
