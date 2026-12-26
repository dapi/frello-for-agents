import unittest
from unittest.mock import Mock
from desktop import Desktop


class Decisions(unittest.TestCase):
    def setUp(self):
        self.d = Desktop({})
        self.d.cli = Mock()
        self.req = dict(id='test',revision=2,choice='go',resume='thread')
        self.ready = [dict(id='thread',ready=True)]
        self.d.linked = Mock(return_value=self.ready)
        self.store = Mock(side_effect=[dict(revision=2,pending=True),dict(id='test',revision=3)])

    def test_sent_once(self):
        self.assertEqual(self.d.decide(self.req,self.store)['dispatch'],'sent')
        self.d.cli.assert_called_once()
        self.assertEqual(self.d.cli.call_args.args,('thread','send','thread','-'))
        self.store.side_effect = [dict(revision=3,pending=False)]
        with self.assertRaises(ValueError):
            self.d.decide(self.req,self.store)
        self.d.cli.assert_called_once()

    def test_planning_does_not_dispatch(self):
        for fields in [dict(phase='icebox'),dict(blocked_by=['prerequisite'])]:
            self.store.side_effect = [dict(revision=2,pending=True,**fields)]
            with self.assertRaises(ValueError):
                self.d.decide(self.req,self.store)
            self.d.cli.assert_not_called()

    def test_wrong_thread(self):
        with self.assertRaises(ValueError):
            self.d.decide(dict(self.req,resume='other'),self.store)
        self.d.cli.assert_not_called()
        self.assertEqual(self.store.call_count,1)

    def test_busy(self):
        self.d.linked.side_effect = [self.ready,[]]
        self.assertEqual(self.d.decide(self.req,self.store)['dispatch'],'busy')
        self.d.cli.assert_not_called()

    def test_timeout(self):
        self.d.cli.side_effect = TimeoutError()
        self.assertEqual(self.d.decide(self.req,self.store)['dispatch'],'unknown')
        self.d.cli.assert_called_once()

    def test_conflict(self):
        self.store.side_effect = [dict(revision=2,pending=True),ValueError()]
        with self.assertRaises(ValueError):
            self.d.decide(self.req,self.store)
        self.d.cli.assert_not_called()


class Threads(unittest.TestCase):
    def test_idle_readiness(self):
        import json
        desktop = Desktop({'projects': {'demo': {'id': 'p'}}})
        thread = dict(threadId='one', title='Test', projectId='p', status='idle',
                      link='https://app.t3.codes/threads/env/one')
        for fields, expected in [({}, True),
                                 (dict(activeRunId='', pendingRequestCount=0, archived=False), True),
                                 (dict(pendingRequestCount=None), True),
                                 (dict(activeRunId='run'), False),
                                 (dict(pendingRequestCount=1), False),
                                 (dict(archived=True), False)]:
            with self.subTest(fields=fields):
                desktop.cli = Mock(return_value=json.dumps([dict(thread, **fields)]))
                row, = desktop.threads('demo')
                self.assertIs(row['ready'], expected)
                desktop.cli.assert_called_once_with('thread','list','--project','p','--json')


class CompletedChild(unittest.TestCase):
    def setUp(self):
        self.d = Desktop({'projects':{'demo':{'id':'p'}}})
        tid = 'thread:delegated-task:command%3Atest'
        self.card = dict(project='demo',threads=[tid])
        self.child = dict(threadId=tid,parentThreadId='parent',projectId='p',title='test',
                          link='https://app.t3.codes/threads/env/thread%3Adelegated-task%3Acommand%253Atest',
                          settled=True,status='completed',pendingRequestCount=0)
        self.d.threads = Mock(return_value=[])

    def linked(self):
        import json
        self.d.cli = Mock(return_value=json.dumps({'thread':self.child}))
        rows = self.d.linked(self.card)
        self.d.cli.assert_called_once_with('thread','show','--messages','0','--json',self.child['threadId'])
        return rows

    def test_completed_child_not_listed(self):
        row, = self.linked()
        self.assertTrue(row['ready'] and row['settled'])

    def test_wait_flags_block_completed_child(self):
        for flag in ('waitingForInput', 'blockedOnThreadWait'):
            with self.subTest(flag=flag):
                self.child.update(waitingForInput=False, blockedOnThreadWait=False)
                self.child[flag] = True
                row, = self.linked()
                self.assertIs(row['ready'], False)
                self.assertIs(row['settled'], True)

    def test_other_project(self):
        self.child['projectId']='other'
        self.assertEqual(self.linked(),[])

    def test_waiting_or_archived(self):
        self.child['pendingRequestCount']=1
        self.assertFalse(self.linked()[0]['ready'])
        self.child['archived']=True
        self.assertEqual(self.linked(),[])
