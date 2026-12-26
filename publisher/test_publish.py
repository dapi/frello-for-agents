import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import base64
import publish as p


class Publication(unittest.TestCase):
    def setUp(self):
        self.repo='example/sample'
        self.base='a'*40
        self.config=dict(repository=self.repo,branch='main',project='one',fleet_repo='sample',
                         base=self.base,id='a'*36,paths=['a.rs'],title='Change a')
        diff=b'--- a/a.rs\n+++ b/a.rs\n@@ -1 +1 @@\n-old\n+new\n'
        self.meta=dict(sha256=p.sha(diff),size=len(diff),profile='rust',base=self.base,
                       tests=['a.rs'],inputs={'a.rs':p.sha(b'old\n')})
        self.card=dict(self.config,state='verified',risk='low',actor='frello-code',verifier='frello-review',
                       source_base=self.base,revision=5,files=['a.rs'],test_profile='rust',
                       evidence=diff.decode(),sha256=p.sha(diff),history=[
            dict(actor='frello-code',action='cassette_submit',revision=4,sha256=p.sha(diff),
                 arguments=dict(tested_patch=self.meta)),
            dict(actor='frello-review',action='cassette_verify',revision=5,arguments=dict({'pass':True}))])
        self.ref=None
        self.pr=None
        self.posts=[]
    def api(self,url,token,body):
        self.assertTrue(url.startswith('/repos/'+self.repo))
        path=url[len('/repos/'+self.repo):]
        if body:
            self.posts.append(path)
        repo=dict(full_name=self.repo,default_branch='main')
        if not path:
            return repo
        if path=='/git/ref/heads/main':
            return dict(object=dict(sha=self.base))
        if path.startswith('/git/ref/heads/frello/'):
            if not self.ref:
                raise HTTPError(url,404,'missing',{},None)
            return dict(object=dict(sha=self.ref))
        if path=='/git/commits/'+self.base:
            return dict(tree=dict(sha='tree'))
        if path=='/git/trees/tree?recursive=1':
            return dict(truncated=False,tree=[dict(path='a.rs',mode='100644',size=4,sha='blob')])
        if path=='/git/blobs/blob':
            return dict(content=base64.b64encode(b'old\n'))
        if path=='/git/trees':
            self.assertEqual(body['tree'][0]['content'],'new\n')
            return dict(sha='updated')
        if path=='/git/commits':
            return dict(sha='commit')
        if path=='/git/refs':
            self.assertTrue(body['ref'].startswith('refs/heads/frello/tested-'))
            self.ref=body['sha']
            return {}
        if path=='/git/commits/commit':
            return dict(tree=dict(sha='updated'),parents=[dict(sha=self.base)])
        if path.startswith('/pulls?'):
            return [self.pr] if self.pr else []
        if path=='/pulls':
            self.pr=dict(state='open',head=dict(sha=self.ref,repo=repo),base=dict(repo=repo),html_url='fixture')
            return self.pr
        self.fail(path)
    def test_retry(self):
        with patch.object(p,'installation',return_value='mock'),patch.object(p,'read_card',return_value=self.card):
            for _ in range(2):
                p.publish(self.config,self.card,True,self.api)
        self.assertEqual(self.posts.count('/pulls'),1)
        self.assertEqual(self.posts.count('/git/refs'),1)
    def test_read_only(self):
        p.publish(self.config,self.card,False,self.api)
        self.assertFalse(self.posts)
    def test_bad_card(self):
        for change in [dict(state='open'),dict(project='two'),dict(files=['b.rs']),dict(revision=6),
                       dict(verifier='other'),dict(evidence='bad'),dict(source_base='b'*40)]:
            with self.assertRaises(ValueError):
                p.publish(self.config,dict(self.card,**change),False,self.api)
        self.meta['inputs']['a.rs']='invalid'
        with self.assertRaises(ValueError):
            p.publish(self.config,self.card,False,self.api)
        self.assertFalse(self.posts)
