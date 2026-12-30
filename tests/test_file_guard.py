import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import file_guard


class FileGuardTests(unittest.TestCase):
    def test_isolation(self):
        mode = file_guard.protection()
        self.assertIn(mode, ("full", "network"))
        with tempfile.TemporaryDirectory() as parent:
            outside = Path(parent) / "private.txt"
            outside.write_text("test")
            tmp = Path(parent) / "work"
            tmp.mkdir()
            cmd = file_guard.command(tmp, thumbnail=True)
            self.assertEqual(cmd[-1], str(file_guard.THUMB))
            probe = """
from pathlib import Path
import socket, sys
Path('own').write_text('ok')
assert Path('own').read_text() == 'ok'
try:
    socket.socket()
except PermissionError:
    pass
else:
    raise RuntimeError('socket allowed')
if sys.argv[2] == 'full':
    try:
        Path(sys.argv[1]).read_text()
    except PermissionError:
        pass
    else:
        raise RuntimeError('outside file allowed')
"""
            subprocess.run([*cmd[:-1], "-c", probe, str(outside), mode], cwd=tmp,
                           env={"PATH": "/usr/bin:/bin"}, check=True, timeout=10)

    @patch.object(file_guard, "protection", return_value="blocked")
    def test_no_unprotected_fallback(self, _):
        with self.assertRaises(OSError):
            file_guard.command("/tmp", "pdfinfo")
        with self.assertRaises(OSError):
            file_guard.command("/tmp", thumbnail=True)

    def test_unknown_tool(self):
        with self.assertRaises(ValueError):
            file_guard.command("/tmp", "unknown")
