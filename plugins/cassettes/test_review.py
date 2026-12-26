import tempfile
import unittest
from pathlib import Path
from unittest.mock import ANY, Mock
from review import Worker


class Reviews(unittest.TestCase):
    def setUp(self):
        desk=Mock(config={'agentHost':'laptop'}, projects={'demo':{}})
        self.w=Worker(desk,Mock())
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.w.sent=Path(tmp.name)
        self.c=dict(id='test',project='demo',available=True,retry_requested=True,
                    revision=4,fail_count=1,state='open')
        desk.linked.return_value=[dict(id='thread',ready=True)]
        self.w.call.return_value=self.c

    def test_restart_skips_same_failure_but_sends_next(self):
        desk = self.w.desktop
        self.w.retry(self.c)
        desk.cli.assert_called_once_with('thread','send','thread','-',message=ANY)

        restarted = Worker(desk, Mock(return_value=self.c))
        restarted.sent = self.w.sent
        desk.cli.reset_mock()
        restarted.retry(self.c)
        desk.cli.assert_not_called()

        next_failure = dict(self.c, fail_count=self.c['fail_count'] + 1)
        restarted.call.return_value = next_failure
        restarted.retry(next_failure)
        desk.cli.assert_called_once_with('thread','send','thread','-',message=ANY)

    def test_rechecks_target_after_refresh(self):
        desk = self.w.desktop
        ready = [dict(id='thread', ready=True)]
        other = [dict(id='other', ready=True)]
        fresh = dict(self.c, refreshed=True)
        self.w.call.return_value = fresh
        for changed in ([dict(id='thread', ready=False)], [], ready + other, other):
            with self.subTest(changed=changed):
                desk.linked.side_effect = [ready, changed]
                self.w.retry(self.c)
                self.assertIs(desk.linked.call_args[0][0], fresh)
                desk.cli.assert_not_called()
                self.assertEqual(list(self.w.sent.iterdir()), [])

        desk.linked.side_effect = [ready, ready]
        self.w.retry(self.c)
        desk.cli.assert_called_once_with('thread','send','thread','-',message=ANY)

    def test_only_one_dispatch(self):
        self.w.retry(self.c)
        self.w.retry(self.c)
        self.w.desktop.cli.assert_called_once()

    def test_ambiguous_dispatch_not_repeated(self):
        self.w.desktop.cli.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):
            self.w.retry(self.c)
        self.w.retry(self.c)
        self.w.desktop.cli.assert_called_once()

    def test_foreign_busy_or_stale(self):
        self.w.retry(dict(self.c,project='foreign'))
        self.w.retry(dict(self.c,available=False))
        self.w.retry(dict(self.c,revision=3))
        self.w.desktop.linked.return_value=[dict(ready=False)]
        self.w.retry(self.c)
        self.w.desktop.cli.assert_not_called()
