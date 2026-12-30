"""Start a document tool with a clean environment and kernel-enforced limits.

The launcher is executed as a separate interpreter. No preexec_fn in the
threaded web worker, no extra privileges and no user-controlled program names.
"""
import ctypes
import errno
from functools import lru_cache
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SETPRIV = "/usr/bin/setpriv"
GUARD = Path(__file__).resolve()
THUMB = GUARD.with_name("thumbnail.py")


def _block_network():
    """Install a filter inherited across exec. Never continue on filter errors."""
    lib = ctypes.CDLL("libseccomp.so.2")
    pointer, uint = ctypes.c_void_p, ctypes.c_uint
    lib.seccomp_init.argtypes = [uint]
    lib.seccomp_init.restype = pointer
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [pointer, uint, ctypes.c_int, uint]
    lib.seccomp_load.argtypes = [pointer]
    lib.seccomp_release.argtypes = [pointer]
    lib.seccomp_release.restype = None
    allow = 0x7fff0000  # SCMP_ACT_ALLOW
    deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO
    ctx = lib.seccomp_init(allow)
    if not ctx:
        raise RuntimeError()
    try:
        for name in (b"socket", b"socketpair", b"connect", b"bind", b"listen",
                     b"accept", b"accept4", b"sendto", b"sendmsg", b"sendmmsg",
                     b"io_uring_setup", b"ptrace", b"process_vm_readv", b"process_vm_writev",
                     b"pidfd_getfd", b"mount", b"unshare", b"setns"):
            nr = lib.seccomp_syscall_resolve_name(name)
            if nr == -1 or lib.seccomp_rule_add(ctx, deny, nr, 0):
                raise RuntimeError()
        if lib.seccomp_load(ctx):
            raise RuntimeError()
    finally:
        lib.seccomp_release(ctx)


def _rules(tmp, thumbnail):
    args = [SETPRIV, "--nnp", "--landlock-access", "fs"]

    def grant(path, access):
        args.extend(["--landlock-rule", f"path-beneath:{access}:{path}"])

    grant("/usr", "read-file,read-dir,execute")
    for path in ("/etc/fonts", "/var/cache/fontconfig"):
        if os.path.isdir(path):
            grant(path, "read-file,read-dir")
    for path in ("/etc/ld.so.cache", "/dev/null", "/dev/urandom"):
        if os.path.exists(path):
            grant(path, "read-file")
    if thumbnail:
        grant(THUMB, "read-file")
        for root in sorted({Path(x).resolve() for x in (sys.prefix, sys.base_prefix, sys.base_exec_prefix)}):
            if root != Path("/") and not root.is_relative_to("/usr"):
                grant(root, "read-file,read-dir,execute")
    grant(tmp, "read-file,read-dir,write-file,make-reg,remove-file,make-dir,remove-dir,truncate")
    return [*args, "--"]


def _launcher():
    return [sys.executable, "-I", "-B", str(GUARD)]


@lru_cache(maxsize=1)
def protection():
    """Probe once. Older kernels may support seccomp but lack Landlock."""
    with tempfile.TemporaryDirectory() as tmp:
        for level, args in (("full", _rules(tmp, False)), ("network", [SETPRIV, "--nnp", "--"])):
            try:
                with subprocess.Popen([*_launcher(), *args, "/usr/bin/true"], cwd=tmp,
                                      env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
                    try:
                        if child.wait(timeout=4) == 0:
                            return level
                    except subprocess.TimeoutExpired:
                        child.kill()
            except OSError:
                return "blocked"
    return "blocked"


def command(tmp, *cmd, thumbnail=False):
    mode = protection()
    if mode == "blocked":
        raise OSError("Filskyddet kunde inte starta.")
    if thumbnail:
        cmd = (sys.executable, "-I", "-B", str(THUMB))
    elif not cmd or cmd[0] not in ("pdftotext", "pdftoppm", "pdfinfo", "tesseract"):
        raise ValueError("Okänt dokumentverktyg.")
    rules = _rules(tmp, thumbnail) if mode == "full" else [SETPRIV, "--nnp", "--"]
    return ["prlimit", "--as=805306368", "--core=0",
            "--cpu=8" if thumbnail else "--cpu=18",
            "--fsize=1048576" if thumbnail else "--fsize=25165824",
            "--", *_launcher(), *rules, *cmd]


if __name__ == "__main__":
    _block_network()
    os.execv(SETPRIV, sys.argv[1:])
