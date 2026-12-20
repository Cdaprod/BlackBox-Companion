"""Bounded scratch and append-only encoded output for scoped renders.

The encoded streams are resumable output essence. Only one interval's scratch
files and a sub AAC frame of PCM are needed at a time.
"""
import hashlib
import os
import select
import selectors
import subprocess
import threading
import time


def capture_file(command, destination, maximum, check, *, append=False, digest=None):
    """Stream a cancellable decoder into bounded interval scratch."""
    check()
    process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    deadline=time.monotonic()+120;count=0
    try:
        with open(destination,'ab' if append else 'wb') as out, selectors.DefaultSelector() as poll:
            poll.register(process.stdout,selectors.EVENT_READ)
            while poll.get_map() or process.poll() is None:
                check()
                if time.monotonic()>deadline:raise TimeoutError('Interval decode timed out')
                for key,_ in poll.select(.1):
                    block=os.read(key.fd,65536)
                    if not block:poll.unregister(key.fileobj);continue
                    count+=len(block)
                    if count>maximum:raise ValueError('Interval scratch capacity exceeded')
                    out.write(block)
                    if digest is not None:digest.update(block)
                if not poll.get_map() and process.poll() is None:time.sleep(.01)
        if process.returncode:raise ValueError('Interval decode failed')
        return count
    finally:
        if process.poll() is None:
            process.terminate()
            try:process.wait(timeout=3)
            except subprocess.TimeoutExpired:process.kill();process.wait()
        process.stdout.close()


def append_file(source, destination, check, *, start=0, length=None, digest=None):
    with open(source,'rb') as src, open(destination,'ab') as dst:
        src.seek(start)
        while length is None or length:
            check()
            block=src.read(min(1024*1024,length) if length is not None else 1024*1024)
            if not block:
                if length:raise ValueError('Encoded checkpoint truncated')
                break
            dst.write(block)
            if digest is not None:digest.update(block)
            if length is not None:length-=len(block)


def adts_frames(path):
    """Yield complete AAC LC ADTS packets, rejecting malformed output."""
    with open(path,'rb') as stream:
        while True:
            header=stream.read(7)
            if not header:return
            if len(header)!=7 or header[0]!=255 or header[1]&0xf6!=0xf0 or not header[1]&1:
                raise ValueError('Invalid encoded audio packet')
            size=((header[3]&3)<<11)|(header[4]<<3)|(header[5]>>5)
            if size<7:raise ValueError('Invalid encoded audio length')
            body=stream.read(size-7)
            if len(body)!=size-7:raise ValueError('Truncated encoded audio packet')
            yield header+body


def frame_hashes(path, check, timeout=120):
    """Decode in bounded memory; yield hashes of the actual output frames."""
    check()
    p=subprocess.Popen(['ffmpeg','-v','error','-xerror','-nostdin','-i',str(path),
        '-map','0:v:0','-an','-pix_fmt','yuv420p','-threads','1','-fps_mode','passthrough',
        '-f','framehash','-hash','sha256','pipe:1'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    deadline=time.monotonic()+timeout;pending=b''
    try:
        with selectors.DefaultSelector() as poll:
            poll.register(p.stdout,selectors.EVENT_READ)
            while poll.get_map() or p.poll() is None:
                check()
                if time.monotonic()>deadline:raise TimeoutError('Picture verification timed out')
                if not poll.get_map():time.sleep(.01);continue
                for key,_ in poll.select(.1):
                    block=os.read(key.fd,65536)
                    if not block:poll.unregister(key.fileobj);continue
                    pending+=block
                    lines=pending.split(b'\n');pending=lines.pop()
                    if len(pending)>65536:raise ValueError('Invalid frame hash output')
                    for line in lines:
                        if not line or line.startswith(b'#'):continue
                        value=bytes.fromhex(line.rsplit(b',',1)[-1].strip().decode('ascii'))
                        if len(value)!=32:raise ValueError('Invalid decoded frame hash')
                        yield value
        if p.returncode or pending:raise ValueError('Picture verification failed')
    finally:
        if p.poll() is None:
            p.terminate()
            try:p.wait(timeout=3)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        p.stdout.close()


def video_pipe(path, index, order, check):
    """Feed indexed Annex B output in timeline order without copying it."""
    read_fd,write_fd=os.pipe()
    os.set_blocking(write_fd,False)
    stop=threading.Event(); errors=[]
    def run():
        try:
            for i in order:
                offset,length=index[str(i)]
                with open(path[i] if isinstance(path,dict) else path,'rb') as src:
                    src.seek(offset)
                    while length and not stop.is_set():
                        check();block=src.read(min(length,65536))
                        if not block:raise ValueError('Encoded picture checkpoint truncated')
                        view=memoryview(block)
                        while view and not stop.is_set():
                            check()
                            if select.select([],[write_fd],[],.1)[1]:
                                try:view=view[os.write(write_fd,view):]
                                except BlockingIOError:pass
                        length-=len(block)
        except Exception as error:errors.append(error)
        finally:
            os.close(write_fd)
    thread=threading.Thread(target=run,daemon=True);thread.start()
    def close(strict=False):
        stop.set();thread.join(timeout=5)
        os.close(read_fd)
        if thread.is_alive():raise ValueError('Picture feeder did not stop')
        if strict and errors:raise errors[0]
    return read_fd,close
