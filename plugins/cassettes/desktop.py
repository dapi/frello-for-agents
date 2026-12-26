"""Desktop integration. Only local project threads can receive a continuation."""
import json
from pathlib import Path
import subprocess as sp
from urllib.parse import unquote
import re


class Desktop:
    def __init__(self, config):
        self.config = config
        self.projects = config.get('projects', {})
        self.count = None

    def cli(self, group, cmd, *args, message=None, started=None):
        argv = [str(Path(self.config['cli']).expanduser()), group, cmd,
                '--base-dir', str(Path(self.config['baseDir']).expanduser()), *args]
        if started is None:
            return sp.run(argv, text=True, input=message, capture_output=True,
                          timeout=12, check=True).stdout
        with sp.Popen(argv, text=True, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE) as proc:
            try:
                started(proc.pid)
                out, _ = proc.communicate(message, timeout=12)
            except BaseException:
                proc.kill()
                proc.communicate()
                raise
            if proc.returncode:
                raise sp.CalledProcessError(proc.returncode, argv)
            return out

    def threads(self, project):
        if project not in self.projects:
            return []
        pid = self.projects[project]['id']
        rows = json.loads(self.cli('thread','list','--project',pid,'--json'))
        return [dict(id=t['threadId'], title=t['title'], link=t['link'],
                     ready=not (t.get('waitingForInput') or t.get('settled') or t.get('blockedOnThreadWait')
                                or t.get('activeRunId') or (t.get('pendingRequestCount') or 0) > 0 or t.get('archived'))
                     and t['status'] in ('completed','idle','failed','interrupted','cancelled'))
                for t in rows if t['projectId']==pid and
                re.fullmatch(r'https://app\.t3\.codes/threads/[\w-]+/[\w%:.-]+',t.get('link',''))]

    def linked(self, card):
        refs = set(card.get('threads') or [])
        matched = [t for t in self.threads(card['project']) if t['id'] in refs or
                t['link'] in refs or unquote(t['link']).replace('https://app.t3.codes/threads/',
                't3-thread://v2/') in refs]

        # T3 omits completed delegated tasks from thread list. Only resolve
        # explicitly linked children, without reading any messages.
        project = self.projects.get(card['project'])
        if not project:
            return matched
        for ref in sorted(refs):
            tid = ref
            if ref.startswith('https://app.t3.codes/threads/'):
                tid = unquote(ref.rsplit('/',1)[-1])
            elif ref.startswith('t3-thread://v2/'):
                tid = ref.rsplit('/',1)[-1]
            if not re.fullmatch(r'thread:delegated-task:[a-zA-Z0-9%:._-]{1,400}',tid):
                continue
            if any(row['id']==tid for row in matched):
                continue
            try:
                t = json.loads(self.cli('thread','show','--messages','0','--json',tid))['thread']
                if (not t or t['threadId']!=tid or t['projectId']!=project['id']
                        or t.get('archived') or not t.get('parentThreadId')
                        or not re.fullmatch(r'https://app[.]t3[.]codes/threads/[\w-]+/[\w%:.-]+',t['link'])):
                    continue
                canonical = unquote(t['link']).replace('https://app.t3.codes/threads/','t3-thread://v2/')
                if ref not in (tid,t['link'],canonical):
                    continue
                ready = t['status']=='completed' and not t.get('activeRunId') and t.get('pendingRequestCount')==0
                matched.append(dict(id=tid,link=t['link'],title=t['title'],ready=ready,
                                    settled=bool(t.get('settled'))))
            except (sp.SubprocessError,KeyError,ValueError):
                continue
        return matched

    def decide(self, req, call):
        prior = call('get', {'id':req['id']})
        if not prior.get('pending') or prior['revision']!=req['revision']:
            raise ValueError()
        target = req.get('resume')
        if target and (prior.get('phase','ready')!='ready' or prior.get('blocked_by') or req.get('reply')):
            raise ValueError()
        if target and not any(t['id']==target and t['ready'] for t in self.linked(prior)):
            raise ValueError()
        card = call('decide',{k:req[k] for k in ('id','revision','choice','reply') if k in req})
        if target:
            # One send per committed revision. Never retry an ambiguous CLI timeout.
            message = (f"Решение владельца по кассете {card['id']} записано в Frello "
                       f"(revision {card['revision']}). Прочитай cassette_get. Проверь проект, "
                       "версию и решение. Если кассета свободна, продолжи согласованную работу "
                       "в рамках исходного поручения. Сохрани ограничения на внешние действия.")
            try:
                if not card.get('available',True) or not any(t['id']==target and t['ready'] for t in self.linked(card)):
                    card['dispatch']='busy'
                else:
                    self.cli('thread','send',target,'-',message=message)
                    card['dispatch']='sent'
            except Exception:
                card['dispatch']='unknown'
        return card

    def update_count(self, items):
        count = sum(bool(c.get('pending')) for c in items)
        if self.config.get('hub') and count != self.count:
            self.cli('project','rename',self.config['hub'],f'Кассеты · {count}')
            self.count = count
