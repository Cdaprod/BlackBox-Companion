"""Authenticated local encoder. Serial bounded requests; never persists media."""
import argparse,base64,hmac,io,json
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler,HTTPServer
from pathlib import Path
from embedding_provider import GemmaProvider

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True)
    parser.add_argument('--port',type=int,default=11436)
    parser.add_argument('--device',choices=['cpu','mps'],default='mps')
    args=parser.parse_args();token=json.loads(Path(args.config).read_text())['token']
    if len(token)<32:raise ValueError('Service credential too short')
    provider=GemmaProvider(device=args.device)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def send(self,status,value):
            data=json.dumps(value,allow_nan=False).encode();self.send_response(status)
            self.send_header('Content-Type','application/json');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        def authorized(self):
            return hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+token)
        def do_GET(self):
            if not self.authorized():return self.send(401,{'error':'Authentication required'})
            if self.path!='/space':return self.send(404,{'error':'Not found'})
            self.send(200,asdict(provider.space))
        def do_POST(self):
            if not self.authorized():return self.send(401,{'error':'Authentication required'})
            try:
                self.connection.settimeout(15)
                length=int(self.headers.get('Content-Length','0'))
                if self.headers.get('Transfer-Encoding') or not 0<length<=4_100_000:return self.send(413,{'error':'Bounded content length required'})
                body=json.loads(self.rfile.read(length))
                if self.path=='/query':vectors=[provider.query(body['query'])]
                elif self.path=='/images':
                    from PIL import Image
                    frames=body['frames']
                    if not isinstance(frames,list) or not 1<=len(frames)<=3:raise ValueError('Invalid batch')
                    vectors=[]
                    for frame in frames:
                        raw=base64.b64decode(frame,validate=True)
                        if len(raw)>1_000_000:raise ValueError('Oversized frame')
                        with Image.open(io.BytesIO(raw)) as image:
                            if image.format!='JPEG' or max(image.size)>768:raise ValueError('Invalid frame')
                            image.load();vectors.append(provider.image(image))
                else:return self.send(404,{'error':'Not found'})
                self.send(200,{'space':asdict(provider.space),'vectors':vectors})
            except (ValueError,KeyError,TypeError):self.send(422,{'error':'Invalid encoding request'})
            except Exception:self.send(503,{'error':'Local encoder unavailable'})
    HTTPServer(('127.0.0.1',args.port),Handler).serve_forever()

if __name__=='__main__':main()
