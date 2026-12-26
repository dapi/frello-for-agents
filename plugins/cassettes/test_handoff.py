import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import handoff


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        queue=patch.object(handoff,'QUEUE',Path(tmp.name))
        queue.start()
        self.addCleanup(queue.stop)
        self.w=Mock()
        self.w.local.return_value=True
        self.w.host='laptop'
        self.w.reserve.return_value=dict(granted=True,review=4,reservation='permit',winner='laptop')
        def send(*args,**kw):
            kw['started'](123)
            return json.dumps(dict(threadId='one',delivery='started',messageId='m',runId='r',
                                   text='sensitive payload'))
        self.w.desktop.cli.side_effect=send
        self.row=dict(id='a'*36,project='project',fleet_repo='repo',source_base='a'*40,
                      files=['a.py'],revision=3,test_profile='python')
        handoff.enqueue(self.row,'one')
        meta=dict(base='a'*40,tests=['test.py'],profile='python',size=3,
                  sha256=hashlib.sha256(b'abc').hexdigest())
        event=dict(action='cassette_submit',actor='frello-code',arguments=dict(tested_patch=meta))
        self.card=dict(self.row,revision=5,state='verified',actor='frello-code',risk='low',
                       verifier='frello-review',history=[event],evidence='abc')
        self.ready=[dict(id='one',ready=True)]
        self.w.desktop.linked.return_value=self.ready
        self.w.call.return_value=self.card

    def test_wait_and_send_once(self):
        self.w.desktop.linked.side_effect=[self.ready,[],self.ready,self.ready]
        handoff.deliver(self.w,self.card)
        self.w.desktop.cli.assert_not_called()
        handoff.deliver(self.w,self.card)
        handoff.deliver(self.w,self.card)
        self.w.desktop.cli.assert_called_once()
        self.assertEqual(self.w.desktop.cli.call_args.args,('thread','send','one','-','--json'))
        path=handoff.receipt(self.card).with_suffix('.jsonl')
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        raw=path.read_text()
        self.assertNotIn('sensitive payload',raw)
        self.assertNotIn('Frello проверил',raw)
        rows=[json.loads(line) for line in raw.splitlines()]
        self.assertEqual([x['event'] for x in rows],['reserved','thread.send','accepted','skip.sent'])
        self.assertEqual(len({x['attempt'] for x in rows[:3]}),1)
        self.assertEqual((rows[2]['cliPid'],rows[2]['messageId'],rows[2]['runId']),(123,'m','r'))

    def test_competing_desktop(self):
        self.w.reserve.return_value=dict(granted=False,review=4,reservation='permit',winner='imac')
        handoff.deliver(self.w,self.card)
        handoff.deliver(self.w,self.card)
        self.w.reserve.assert_called_once_with(self.card,self.ready[0],'patch')
        self.w.desktop.cli.assert_not_called()
        path=handoff.receipt(self.card)
        self.assertTrue(path.with_suffix('.duplicate').exists())
        self.assertEqual(json.loads(path.with_suffix('.jsonl').read_text())['event'],'skip.reserved')

    def test_server_unavailable_does_not_send(self):
        self.w.reserve.side_effect=ConnectionError()
        with self.assertRaises(ConnectionError):
            handoff.deliver(self.w,self.card)
        self.w.desktop.cli.assert_not_called()
        self.assertTrue(handoff.receipt(self.card).exists())

    def test_timeout_keeps_reservation(self):
        self.w.desktop.cli.side_effect=TimeoutError('sensitive error')
        with self.assertRaises(TimeoutError):
            handoff.deliver(self.w,self.card)
        handoff.deliver(self.w,self.card)
        self.w.desktop.cli.assert_called_once()
        raw=handoff.receipt(self.card).with_suffix('.jsonl').read_text()
        self.assertNotIn('sensitive error',raw)
        self.assertEqual([json.loads(x)['event'] for x in raw.splitlines()],
                         ['reserved','unknown','skip.sent'])

    def test_unrelated_response_is_not_success(self):
        self.w.desktop.cli.side_effect=None
        self.w.desktop.cli.return_value=json.dumps(dict(threadId='other',delivery='started',messageId='m'))
        with self.assertRaises(ValueError):
            handoff.deliver(self.w,self.card)
        raw=handoff.receipt(self.card).with_suffix('.jsonl').read_text()
        self.assertEqual(json.loads(raw.splitlines()[-1])['event'],'unknown')

    def test_fail_closed(self):
        for delta in [dict(state='open'),dict(project='other'),dict(actor='other'),
                      dict(source_base='b'*40),dict(revision=3),dict(pending=True)]:
            handoff.deliver(self.w,dict(self.card,**delta))
        for targets in [[],self.ready*2,[dict(id='other',ready=True)],[dict(id='one',ready=False)]]:
            self.w.desktop.linked.return_value=targets
            handoff.deliver(self.w,self.card)
        self.w.desktop.linked.return_value=self.ready
        self.w.call.return_value=dict(self.card,evidence='bad')
        handoff.deliver(self.w,self.card)
        self.w.desktop.cli.assert_not_called()

    def test_active_agent_consumes(self):
        handoff.consume(self.card)
        handoff.deliver(self.w,self.card)
        self.w.desktop.cli.assert_not_called()
