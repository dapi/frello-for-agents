"""Loopback panel for a single-user Mac."""
import atexit
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess as sp
import sys
import threading
import time
from urllib.parse import urlencode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

base = Path(__file__).resolve().parent
config = json.loads((Path.home()/'.config/frello/t3.json').read_text())
os.environ['PATH'] = str(Path.home()/'.local/bin')+':'+str(Path.home()/'.local/share/mise/installs/direnv/latest') + ':/opt/homebrew/bin:/usr/sbin:/usr/bin:/bin:' + os.environ.get('PATH','')
origin = 'http://127.0.0.1:%s' % config['port']
lock = threading.Lock()
proc = None
tokens = {}
from desktop import Desktop
desktop = Desktop(config)


def stop():
    global proc
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(3)
        except sp.TimeoutExpired:
            proc.kill()
    proc = None


atexit.register(stop)


def forward():
    global proc, port
    if proc is None or proc.poll() is not None:
        proc = sp.Popen(config['forward'], cwd=Path(config['cwd']).expanduser(),
                        stdout=sp.PIPE, text=True)
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            if not sel.select(15):
                stop()
                raise TimeoutError()
            match = re.match(r'Forwarding from 127\.0\.0\.1:(\d+)', proc.stdout.readline())
            if not match:
                stop()
                raise ConnectionError()
            port = int(match[1])
            threading.Thread(target=drain,
                             args=(proc.stdout,),daemon=True).start()
    return port


def drain(stream):
    for _ in stream:
        pass


def rpc(role, msg):
    with lock:
        if role not in tokens:
            tokens[role] = sp.check_output(['pass','show',config['prefix']+'/'+role],
                                           text=True, timeout=20).splitlines()[0]
        conn = http.client.HTTPConnection('127.0.0.1',forward(),timeout=15)
        try:
            conn.request('POST','/mcp',json.dumps(msg),{
                'Authorization':'Bearer '+tokens[role], 'Content-Type':'application/json',
                'Accept':'application/json, text/event-stream','MCP-Protocol-Version':'2025-06-18'})
            res = conn.getresponse()
            if res.status == 202:
                return None
            if res.status != 200:
                tokens.pop(role,None)
                raise ConnectionError()
            return json.load(res)
        except Exception:
            stop()
            raise
        finally:
            conn.close()


def call(name,args):
    result = rpc('owner-write' if name in ('create','decide','reserve_delivery') else 'owner-read',
                 dict(jsonrpc='2.0',id=1,method='tools/call',
                      params=dict(name='cassette_'+name,arguments=args)))
    if 'error' in result or result['result'].get('isError'):
        raise ValueError('conflict')
    return result['result']['structuredContent']


def api(req):
    if req['op']=='list':
        args = {'limit':100}
        items = []
        while True:
            page = call('list',args)
            items.extend(page['items'])
            if not page.get('next'):
                return {'items':items,'project':config['project'],'projects':{k:v['title'] for k,v in desktop.projects.items()}}
            args['after'] = page['next']
    if req['op']=='threads':
        return desktop.threads(req['project'])
    if req['op']=='create':
        if req['project'] not in desktop.projects:
            raise ValueError()
        args = {k:req[k] for k in ('project','title','human','acceptance','agent','kind','phase','before','after','parent','kill_test','operator_checks','checklist') if req.get(k)}
        if req.get('thread'):
            target = next((t for t in desktop.threads(req['project']) if t['id']==req['thread']),None)
            if not target:
                raise ValueError()
            args['threads']=[target['link']]
        return api(dict(op='get',id=call('create',args)['id']))
    if req['op']=='get':
        card = call('get',{'id':req['id']})
        try:
            card['linked']=desktop.linked(card) if card.get('threads') else []
        except Exception:
            card['linked']=[]
        return card
    if req['op']=='decide':
        return desktop.decide(req,call)
    raise ValueError()


def counter():
    while True:
        try:
            desktop.update_count(api({'op':'list'})['items'])
        except Exception:
            print('Sidebar count unavailable',file=sys.stderr)
        threading.Event().wait(45)


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def send(self,status,data,mime='application/json'):
        self.send_response(status)
        self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get('Host')!=origin[7:]:
            return self.send(403,b'{}')
        files={'/':('index.html','text/html'),'/app.js':('app.js','text/javascript')}
        if self.path=='/health':
            return self.send(200,b'{"service":"frello-panel"}')
        if self.path not in files:
            return self.send(404,b'{}')
        name,mime=files[self.path]
        self.send(200,(base/name).read_bytes(),mime)

    def do_POST(self):
        if (self.path!='/api' or self.headers.get('Host')!=origin[7:] or
            self.headers.get('Origin')!=origin or self.headers.get('X-Frello')!='panel' or
            self.headers.get_content_type()!='application/json' or
            self.headers.get('Sec-Fetch-Site')!='same-origin'):
            return self.send(403,b'{}')
        try:
            size=int(self.headers['Content-Length'])
            if not 0<size<=24576:
                return self.send(413,b'{}')
            # Only a client process of the local desktop user may use the owner view.
            peer = '127.0.0.1:%s->%s' % (self.client_address[1],origin[7:])
            sockets=sp.run(['/usr/sbin/lsof','-nP','-a','-u',str(os.getuid()),
                            '-iTCP:'+str(config['port']),'-Fn'],capture_output=True,text=True,timeout=4)
            if 'n'+peer not in sockets.stdout.splitlines():
                return self.send(403,b'{}')
            result = api(json.loads(self.rfile.read(size)))
        except (ValueError,TypeError,KeyError):
            return self.send(409,b'{}')
        except Exception:
            return self.send(503,b'{}')
        self.send(200,json.dumps(result).encode())


def main():
    signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
    if len(sys.argv)==3 and sys.argv[1]=='here':
        key=sys.argv[2]
        if key not in desktop.projects:
            sys.exit('Unknown project')
        query={'project':key}
        tid=os.environ.get('T3CODE_THREAD_ID')
        if tid:
            query['thread']=tid
        # The panel may already be running for a different T3 project.
        for attempt in range(25):
            try:
                conn=http.client.HTTPConnection('127.0.0.1',config['port'],timeout=2)
                conn.request('GET','/health')
                if json.load(conn.getresponse()).get('service')!='frello-panel':
                    sys.exit('Unexpected service')
                break
            except ConnectionRefusedError:
                if not attempt:
                    sp.Popen([sys.executable,'-B',str(base/'bridge.py'),'panel'],
                             start_new_session=True,stdin=sp.DEVNULL,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
                time.sleep(.15)
        else:
            sys.exit('Panel unavailable')
        url=origin+'/#'+urlencode(query)
        print(url,flush=True)
        desktop.cli('browser','open',url)
        return
    if sys.argv[1:]==['panel']:
        try:
            server=ThreadingHTTPServer(('127.0.0.1',config['port']),Handler)
        except OSError:
            conn=http.client.HTTPConnection('127.0.0.1',config['port'],timeout=2)
            conn.request('GET','/health')
            if json.load(conn.getresponse()).get('service')=='frello-panel':
                return
            raise
        threading.Thread(target=counter,daemon=True).start()
        if config.get('reworkEnabled',True):
            from review import Worker
            worker = Worker(desktop,call)
            threading.Thread(target=worker.run,args=(lambda: api({'op':'list'})['items'],),daemon=True).start()
        print(origin,flush=True)
        with server:
            server.serve_forever()
    else:
        sys.exit('Use panel')


if __name__=='__main__':
    main()
