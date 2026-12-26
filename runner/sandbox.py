"""Linux amd64 launcher. Apply filesystem and syscall policy before exec."""
import ctypes
import errno
import os
import resource
import struct
import sys
import seccomp

def restrict(executable):
    libc=ctypes.CDLL(None,use_errno=True)
    def call(n,*args):
        value=libc.syscall(n,*args)
        if value<0:
            raise OSError(ctypes.get_errno(), 'Landlock unavailable')
        return value
    abi=call(444,0,0,1)
    if abi<3:
        raise RuntimeError('Landlock ABI 3 required')
    # Handle all filesystem rights up through TRUNCATE. No device creation.
    mask=(1<<15)-1
    rules=call(444,struct.pack('Q',mask),8,0)
    def grant(path,rights):
        fd=os.open(path,os.O_PATH|os.O_CLOEXEC)
        try:
            call(445,rules,1,struct.pack('=Qi',rights,fd),0)
        finally:
            os.close(fd)
    read=4|8
    for directory in ['/usr/lib','/usr/share','/etc/ruby']:
        if os.path.isdir(directory):
            grant(directory,read)
    grant('/etc/ld.so.cache',4)
    grant('/etc/ssl/openssl.cnf',4)
    grant('/dev/null',4|2)
    grant('/dev/urandom',4)
    compiling=executable in ('/usr/bin/go','/usr/bin/rustc')
    if compiling:
        for tool in ['/usr/bin/cc','/usr/bin/ld','/usr/bin/as','/usr/lib/gcc','/usr/lib/go/pkg/tool']:
            grant(tool,1|4|(8 if os.path.isdir(tool) else 0))
    grant(executable,1|4)
    grant('/lib64/ld-linux-x86-64.so.2',1|4)
    grant('.',read|2|16|32|128|256|8192|16384)
    if libc.prctl(38,1,0,0,0):
        raise RuntimeError('no_new_privs failed')
    call(446,rules,0)
    os.close(rules)
    # RuntimeDefault remains in force. V8 and minitest need threads, not processes.
    f=seccomp.SyscallFilter(defaction=seccomp.ALLOW)
    for name in """socket connect bind listen accept accept4 sendto sendmsg sendmmsg
        fork vfork unshare setns ptrace process_vm_readv process_vm_writev
        pidfd_getfd pidfd_send_signal kill tkill tgkill rt_sigqueueinfo rt_tgsigqueueinfo
        io_uring_setup io_uring_enter io_uring_register memfd_create mount
        link linkat symlink symlinkat bpf keyctl perf_event_open""".split():
        if compiling and name in ('fork','vfork'):
            continue
        f.add_rule(seccomp.ERRNO(errno.EPERM),name)
    f.add_rule(seccomp.ERRNO(errno.ENOSYS),'clone3')
    if not compiling:
        f.add_rule(seccomp.ERRNO(errno.EPERM),'clone',seccomp.Arg(0,seccomp.MASKED_EQ,0x10000,0))
    f.load()

if __name__=='__main__':
    cmd=sys.argv[1:]
    compiling=cmd[0] in ('/usr/bin/go','/usr/bin/rustc')
    if not compiling and cmd[0] not in ('./.suite','/usr/bin/python3','/usr/bin/ruby','/usr/local/bin/node'):
        sys.exit(125)
    for kind,limit in [(resource.RLIMIT_CPU,30 if compiling else 6),(resource.RLIMIT_FSIZE,33554432 if compiling else 524288),
                       (resource.RLIMIT_NOFILE,64),(resource.RLIMIT_CORE,0),
                       (resource.RLIMIT_NPROC,128)]:
        resource.setrlimit(kind,(limit,limit))
    if not compiling and cmd[0] not in ('/usr/local/bin/node','./.suite'):
        resource.setrlimit(resource.RLIMIT_AS,(256<<20,256<<20))
    restrict(cmd[0])
    os.execv(cmd[0],cmd)
