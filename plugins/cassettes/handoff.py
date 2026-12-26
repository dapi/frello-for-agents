"""Local receipts for a verified patch. A receipt never authorizes publication."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
import uuid


QUEUE = Path.home()/'.local/state/frello/handoffs'


def receipt(card):
    key=card['id']
    if not re.fullmatch('[a-f0-9-]{36}',key):
        raise ValueError('invalid card id')
    return QUEUE/key


def enqueue(card, thread):
    if not thread or not card.get('source_base') or not card.get('test_profile'):
        return
    path=receipt(card)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    row={k:card[k] for k in ('id','project','revision','source_base','fleet_repo','test_profile','files')}
    row['thread']=thread
    with tempfile.NamedTemporaryFile('w',dir=path.parent,delete=False) as f:
        json.dump(row,f)
    os.replace(f.name,path)


def matches(row,card):
    return (card.get('state')=='verified' and card.get('actor')=='frello-code'
            and card.get('verifier')=='frello-review' and card.get('risk')=='low'
            and not card.get('pending') and not card.get('blocked_by')
            and card['revision']>row['revision']
            and all(card.get(k)==row[k] for k in ('id','project','source_base','fleet_repo','test_profile','files')))


def consume(card):
    path=receipt(card)
    if path.exists() and matches(json.loads(path.read_text()),card):
        path.unlink(missing_ok=True)


def audit(path, event, **fields):
    # One private journal per receipt. No argv, prompt, evidence or raw CLI output.
    record=dict(at=datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
                event=event, panelPid=os.getpid(), cassette=path.name, **fields)
    data=(json.dumps(record,separators=(',',':'))+'\n').encode()
    fd=os.open(path.with_suffix('.jsonl'),os.O_APPEND|os.O_CREAT|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    try:
        if os.write(fd,data)!=len(data):
            raise OSError('incomplete delivery record')
        os.fsync(fd)
    finally:
        os.close(fd)


def dispatch(worker,path,row,card,digest,msg,permit):
    fields=dict(reservation=permit["reservation"],review=permit["review"],host=worker.host,
                attempt=uuid.uuid4().hex,threadId=row['thread'],revision=card['revision'],
                patchSha256=digest,messageSha256=hashlib.sha256(msg.encode()).hexdigest())
    def started(pid):
        fields['cliPid']=pid
        audit(path,'thread.send',**fields)
    audit(path,'reserved',**fields)
    try:
        data=json.loads(worker.desktop.cli('thread','send',row['thread'],'-','--json',
                                           message=msg,started=started))
        if (not isinstance(data,dict) or data.get('threadId')!=row['thread']
                or data.get('delivery') not in ('started','queued','steered','restarted')):
            raise ValueError('unexpected delivery result')
        ids={k:data[k] for k in ('messageId','runId','taskId')
             if isinstance(data.get(k),str) and data[k]}
        if 'messageId' not in ids or 'runId' not in ids:
            raise ValueError('missing delivery identifiers')
    except Exception as exc:
        audit(path,'unknown',error=type(exc).__name__,**fields)
        raise
    audit(path,'accepted',delivery=data['delivery'],**fields,**ids)


def deliver(worker,card):
    if card.get('state')!='verified' or not worker.local(card['project']):
        return
    path=receipt(card)
    if not path.exists():
        sent=path.with_suffix('.sent')
        if sent.exists() and time.time()-sent.stat().st_ctime < 180:
            audit(path,'skip.sent',revision=card['revision'])
        return
    row=json.loads(path.read_text())
    if not matches(row,card):
        return
    worker.bind(row['project'])
    def target(item):
        targets=worker.desktop.linked(item)
        if len(targets)==1 and targets[0]['ready'] and targets[0]['id']==row['thread']:
            return targets[0]
    if not target(card):
        return
    fresh=worker.call('get',{'id':card['id']})
    if not matches(row,fresh) or fresh['revision']!=card['revision']:
        return
    current=target(fresh)
    if not current:
        return
    events=[e for e in fresh['history'] if e['action']=='cassette_submit']
    if not events or events[-1]['actor']!='frello-code':
        return
    meta=events[-1]['arguments'].get('tested_patch') or {}
    size=meta.get('size',0)
    if not (0<size<=16000 and meta.get('tests') and meta.get('base')==row['source_base']
            and meta.get('profile')==row['test_profile']):
        return
    digest=hashlib.sha256(fresh['evidence'].encode()[-size:]).hexdigest()
    if meta['sha256']!=digest:
        return
    msg=(f"Frello проверил патч кассеты {card['id']} (revision {card['revision']}, SHA256 {digest}). "
         "Прочитай cassette_get и исходное поручение пользователя. Проверь проект, патч и результаты. "
         "Если пользователь поручил создать PR, вызови cassette_prepare_pr, проверь diff и тесты локально, "
         "сверь целевой репозиторий и открой PR через pull_request_create. Не сливай. "
         "Без поручения только сообщи о готовом результате. Кассета сама по себе не даёт разрешения.")
    # Reserve once, including across restart or ambiguous thread-send timeouts.
    if not path.exists() or json.loads(path.read_text())!=row:
        return
    permit=worker.reserve(fresh,current,'patch')
    if permit['granted'] is not True:
        audit(path,'skip.reserved',host=worker.host,winner=permit['winner'],
              reservation=permit['reservation'],review=permit['review'],revision=card['revision'])
        if path.exists() and json.loads(path.read_text())==row:
            path.rename(path.with_suffix('.duplicate'))
        return
    if not path.exists() or json.loads(path.read_text())!=row:
        return
    path.rename(path.with_suffix('.sent'))
    dispatch(worker,path,row,card,digest,msg,permit)
