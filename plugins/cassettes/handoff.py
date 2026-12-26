"""Local receipts for a verified patch. A receipt never authorizes publication."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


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


def deliver(worker,card):
    if card.get('state')!='verified' or not worker.local(card['project']):
        return
    path=receipt(card)
    if not path.exists():
        return
    row=json.loads(path.read_text())
    if not matches(row,card):
        return
    worker.bind(row['project'])
    def ready(item):
        targets=worker.desktop.linked(item)
        return len(targets)==1 and targets[0]['ready'] and targets[0]['id']==row['thread']
    if not ready(card):
        return
    fresh=worker.call('get',{'id':card['id']})
    if not matches(row,fresh) or fresh['revision']!=card['revision'] or not ready(fresh):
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
    path.rename(path.with_suffix('.sent'))
    worker.desktop.cli('thread','send',row['thread'],'-',message=msg)
