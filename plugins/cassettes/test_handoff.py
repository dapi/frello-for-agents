import hashlib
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
        self.assertEqual(self.w.desktop.cli.call_args.args,('thread','send','one','-'))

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
