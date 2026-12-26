"""One deployment-authorized card, immutable repository and base. Never run project code."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request


def require(ok):
    if not ok:
        raise ValueError('publication refused')


def sha(data):
    return hashlib.sha256(data).hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def request(url, token, body=None):
    headers={'Accept':'application/json','Content-Type':'application/json'}
    if token:
        headers['Authorization']='Bearer '+token
    req=Request(url,headers=headers,data=None if body is None else json.dumps(body).encode())
    with build_opener(ProxyHandler({}),NoRedirect()).open(req,timeout=25) as resp:
        return json.loads(resp.read(12000000))


def github(path, token='', body=None):
    return request('https://api.github.com'+path,token,body)


def installation(repo):
    from cryptography.hazmat.primitives import hashes,serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    app=json.loads(Path('/auth/app').read_text())
    key=serialization.load_pem_private_key(app['pem'].encode(),password=None)
    def enc(data):
        return base64.urlsafe_b64encode(data).rstrip(b'=')
    now=int(time.time())
    unsigned=enc(b'{"alg":"RS256","typ":"JWT"}')+b'.'+enc(json.dumps(
        dict(iat=now-60,exp=now+480,iss=str(app['id']))).encode())
    jwt=(unsigned+b'.'+enc(key.sign(unsigned,padding.PKCS1v15(),hashes.SHA256()))).decode()
    inst=github('/repos/'+repo+'/installation',jwt)
    require(inst['repository_selection']=='selected' and inst['account']['login']==repo.split('/')[0])
    rights={'contents':'write','pull_requests':'write'}
    require({k:v for k,v in inst['permissions'].items() if k!='metadata'}==rights)
    result=github('/app/installations/'+str(inst['id'])+'/access_tokens',jwt,
                  dict(repositories=[repo.split('/')[1]],permissions=rights))
    require([r['full_name'] for r in result['repositories']]==[repo])
    return result['token']


def read_card(config):
    result=request('http://frello:8080/mcp',Path('/auth/reader').read_text().strip(),
        dict(jsonrpc='2.0',id=1,method='tools/call',
             params=dict(name='cassette_get',arguments=dict(id=config['id']))))
    return result['result']['structuredContent']


def verify(config,card):
    require(card['id']==config['id'] and card['project']==config['project']
            and card['fleet_repo']==config['fleet_repo'] and card['source_base']==config['base']
            and card['risk']=='low' and card['state']=='verified' and not card.get('pending')
            and card['actor']=='frello-code' and card['verifier']=='frello-review')
    submit,review=card['history'][-2:]
    require(submit['actor']=='frello-code' and submit['action']=='cassette_submit'
            and review['actor']=='frello-review' and review['action']=='cassette_verify'
            and review['arguments']['pass'] is True and review['revision']==card['revision']
            and submit['revision']+1==review['revision'])
    meta=submit['arguments']['tested_patch']
    require(meta['base']==config['base'] and meta['profile']==card['test_profile']
            and meta['profile'] in ('python','ruby','node','go','rust','rails') and meta['tests']
            and 0<meta['size']<=16000 and set(card['files'])==set(config['paths'])
            and set(card['files'])<=set(meta['inputs']) and len(meta['inputs'])<=38)
    for name in meta['inputs']:
        require(re.fullmatch(r'[\w@+./-]{1,300}',name)
                and all(part and not part.startswith('.') for part in name.split('/')))
    evidence=card['evidence'].encode()
    patch=evidence[-meta['size']:]
    require(sha(evidence)==card['sha256']==submit['sha256'] and patch.startswith(b'--- a/')
            and sha(patch)==meta['sha256'] and config.get('digest',meta['sha256'])==meta['sha256'])
    return meta,patch


def apply(inputs,paths,patch):
    with tempfile.TemporaryDirectory() as work:
        for name,value in inputs.items():
            dest=Path(work)/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(value)
        subprocess.run(['git','apply','--whitespace=error','-'],cwd=work,input=patch,
                       check=True,capture_output=True,timeout=10,env={'PATH':'/usr/bin','GIT_CONFIG_NOSYSTEM':'1'})
        files={str(p.relative_to(work)):p.read_bytes() for p in Path(work).rglob('*') if p.is_file()}
        require(files.keys()==inputs.keys())
        changes={k:v.decode() for k,v in files.items() if v!=inputs[k]}
        require(changes and changes.keys()<=set(paths))
        return changes


def publish(config,card,write,api=github):
    repo=config['repository']
    require(re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_-]+',repo)
            and re.fullmatch('[a-f0-9]{40}',config['base'])
            and re.fullmatch('[a-f0-9-]{36}',config['id']))
    meta,patch=verify(config,card)
    token=installation(repo) if write else ''
    def call(path,body=None):
        require(write or body is None)
        return api('/repos/'+repo+path,token,body)
    info=call('')
    require(info['full_name']==repo and info['default_branch']==config['branch'])
    branch=info['default_branch']
    require(re.fullmatch('[a-zA-Z0-9_-]+',branch))
    base=config['base']
    def current():
        require(call('/git/ref/heads/'+branch)['object']['sha']==base)
    current()
    tree=call('/git/commits/'+base)['tree']['sha']
    original=call('/git/trees/'+tree+'?recursive=1')
    require(not original['truncated'])
    index={x['path']:x for x in original['tree']}
    inputs={}
    for path,digest in meta['inputs'].items():
        item=index[path]
        require(item['mode'] in ('100644','100755') and item['size']<=54000)
        data=base64.b64decode(call('/git/blobs/'+item['sha'])['content'])
        require(sha(data)==digest)
        inputs[path]=data
    changes=apply(inputs,config['paths'],patch)
    head='frello/tested-'+meta['sha256'][:20]
    title=config['title']
    require(0<len(title)<=120 and '\n' not in title)
    print('validated',repo,base,meta['profile'],len(changes),meta['sha256'],flush=True)
    if not write:
        return
    require(verify(config,read_card(config))==(meta,patch))
    entries=[dict(path=k,mode=index[k]['mode'],type='blob',content=v) for k,v in changes.items()]
    updated=call('/git/trees',dict(base_tree=tree,tree=entries))['sha']
    try:
        commit=call('/git/ref/heads/'+head)['object']['sha']
        existing=call('/git/commits/'+commit)
        require(existing['tree']['sha']==updated and [p['sha'] for p in existing['parents']]==[base])
    except HTTPError as exc:
        exc.close()
        if exc.code!=404:
            raise
        commit=call('/git/commits',dict(message=title,tree=updated,parents=[base]))['sha']
        current()
        call('/git/refs',dict(ref='refs/heads/'+head,sha=commit))
    current()
    require(call('/git/ref/heads/'+head)['object']['sha']==commit)
    found=call('/pulls?state=all&head='+repo.split('/')[0]+':'+head+'&base='+branch)
    require(len(found)<=1)
    pr=found[0] if found else call('/pulls',dict(head=head,base=branch,title=title,
        body='Offline tests passed for the '+meta['profile']+' profile. Base commit: '+base+'.'))
    require(pr['head']['sha']==commit and pr['base']['repo']['full_name']==repo
            and pr['head']['repo']['full_name']==repo and pr['state']=='open')
    print('published',pr['html_url'],commit,flush=True)


if __name__=='__main__':
    try:
        config=json.loads(os.environ['APPROVAL'])
        for _ in range(120):
            card=read_card(config)
            if card['state']=='verified':
                break
            time.sleep(10)
        publish(config,card,os.environ['MODE']=='publish')
    except Exception as exc:
        sys.exit('Publisher stopped: '+type(exc).__name__+' '+str(getattr(exc,'code','')))
