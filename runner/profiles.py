"""Fixed offline test commands for explicitly attached repository files."""
from pathlib import Path
import os
import signal
import shlex
import re
import subprocess
import sys
import tempfile

PYTHON = """import os,sys,unittest
sys.path.insert(0,os.getcwd())
suite=unittest.TestSuite()
for file in sys.argv[1:]:
    root=os.path.dirname(os.path.abspath(file))
    sys.path.insert(0,root)
    suite.addTests(unittest.TestLoader().discover(root,pattern=os.path.basename(file)))
result=unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(0 if result.wasSuccessful() and result.testsRun>len(result.skipped) else 1)
"""
RUBY = """require 'minitest/autorun'; ARGV.shift(ARGV.length).each { |p| require File.expand_path(p) }"""
def command(profile,files):
    if profile=='python':
        selected=[p for p in files if re.search(r'(^|/)test[^/]*\.py$',p)]
        cmd=['/usr/bin/python3','-IB','-c',PYTHON]
    elif profile=='node':
        selected=[p for p in files if re.search(r'\.(test|spec)\.(js|cjs|mjs|ts|cts|mts)$',p)]
        cmd=['/usr/local/bin/node','--v8-pool-size=2','--max-old-space-size=80','--test','--test-isolation=none','--test-reporter=tap']
    elif profile=='rust':
        sources=[p for p in files if p.endswith('.rs')]
        roots=[p for p in sources if Path(p).name in ('lib.rs','main.rs')]
        selected=sources if len(sources)==1 else roots
        if len(selected)!=1:
            raise ValueError('attach one Rust crate root')
        cmd=['/usr/bin/rustc','--edition=2021','--test','-C','debuginfo=0','-o','.suite']
    elif profile=='go':
        sources=sorted(p for p in files if p.endswith('.go'))
        selected=[p for p in sources if p.endswith('_test.go')]
        if not selected or len({Path(p).parent for p in sources})!=1:
            raise ValueError('attach one Go package with tests')
        return ['/usr/bin/go','test','-vet=off','-c','-o','.suite']+['./'+p for p in sources],selected
    elif profile in ('ruby','rails'):
        selected=[p for p in files if re.search(r'(^|/)test_[^/]*\.rb$|_test\.rb$',p)]
        cmd=['/usr/bin/ruby','-I.','-Ilib','-Itest','-e',("require 'logger'; require 'rails'; require 'active_support/test_case'; " if profile=='rails' else '')+RUBY,'--']
    else:
        raise ValueError('unknown test profile')
    if not selected:
        raise ValueError('no tests selected')
    return cmd+['./'+p for p in sorted(selected)],selected

def trial(profile,files):
    cmd,_=command(profile,files)
    with tempfile.TemporaryDirectory() as work,tempfile.TemporaryFile() as logs:
        for name,source in files.items():
            dest=Path(work)/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_text(source)
        commands=[]
        def execute(args,timeout):
            env=dict(HOME=work,TMPDIR=work,LC_ALL='C.UTF-8',MT_CPU='1',RAILS_ENV='test',
                     PATH='/usr/bin',CGO_ENABLED='0',GOMAXPROCS='2',GO111MODULE='off',
                     GOPROXY='off',GOCACHE=work+'/.cache',GOROOT='/usr/lib/go')
            with subprocess.Popen([sys.executable,'-IB','/opt/sandbox.py',*args],
                    cwd=work,env=env,stdin=subprocess.DEVNULL,stdout=logs,stderr=logs,
                    start_new_session=True) as proc:
                try:
                    result=proc.wait(timeout)
                    commands.append(shlex.join(args)+" (exit "+str(result)+")")
                    return result
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid,signal.SIGKILL)
                    raise
        try:
            if profile in ('rust','go'):
                status=execute(cmd,35)
                if status==0:
                    logs.seek(0)
                    logs.truncate()
                    status=execute(['./.suite','-test.v'] if profile=='go' else ['./.suite','--test-threads=1'],9)
            else:
                status=execute(cmd,9)
        except subprocess.TimeoutExpired:
            return False, 'test timeout'
        logs.seek(0)
        log=logs.read(524288).decode(errors='replace')[-4700:].replace(work,'<work>').replace('\0','')
        pattern={'go':r'(?m)^--- PASS: ', 'rust':r'test result: ok\. [1-9]\d* passed;', 'python':r'Ran [1-9]\d* tests? in','node':r'# pass [1-9]\d*','ruby':r'[1-9]\d* runs?, [1-9]\d* assertions?'}['ruby' if profile=='rails' else profile]
        return status==0 and bool(re.search(pattern,log)),('\n'.join(commands)+'\n' if profile in ('rust','go') else '')+log

def verify(profile,source,files):
    _,tests=command(profile,source)
    original=dict(files)
    for name in tests:
        original[name]=source[name]
    ok,first=trial(profile,original)
    passed,last=trial(profile,files) if original!=files else (ok,first)
    return dict(ok=ok and passed,output=last,original=first,profile=profile,tests=tests)

def smoke():
    fixtures={'python':('tests/test_math.py',"""import unittest,os,socket
class Checks(unittest.TestCase):
 def test_policy(self):
  with self.assertRaises(PermissionError): socket.socket()
  with self.assertRaises(PermissionError): os.fork()
  with self.assertRaises(PermissionError): open('/etc/passwd')
  with self.assertRaises(PermissionError): open('/tmp/unscoped','w')
  self.assertEqual(4,2+2)
"""),'node':('sum.test.ts',"""import {test} from 'node:test';
import assert from 'node:assert/strict';
test('sum',()=>{const a: number = 2;assert.equal(a+a,4)});
"""),'ruby':('test/sum_test.rb',"""class SumTest < Minitest::Test
 def test_sum
  assert_equal 4, 2+2
 end
end
""")}
    fixtures.update(rust=('lib.rs','#[test] fn sum() { assert_eq!(2+2,4); }\n'),
        go=('sum_test.go','package sum\nimport "testing"\nfunc TestSum(t *testing.T){if 2+2!=4 {t.Error("sum")}}\n'),
        rails=('sum_test.rb','class SumTest < ActiveSupport::TestCase\n test("sum") { assert_equal 4, 2+2 }\nend\n'))
    for profile,(name,code) in fixtures.items():
        ok,log=trial(profile,{name:code})
        if not ok:
            raise RuntimeError(profile+': '+log)
        if profile in ('rust','go'):
            assert ' (exit 0)' in log and './.suite ' in log and ('--test' if profile=='rust' else 'test -vet=off -c') in log
        failed,_=trial(profile,{name:code.replace('4','5')})
        if failed:
            raise RuntimeError(profile+' accepted failing test')
        print(profile,'positive and negative tests passed')
