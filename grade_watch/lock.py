"""OS-owned installation lock: automatically released after crashes."""
import os
from pathlib import Path


class InstallationLock:
    def __init__(self, root):
        path = Path(root) / 'data' / 'run.lock'
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = path.open('a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                self.handle.seek(0, 2)
                if self.handle.tell() == 0:
                    self.handle.write(b'0')
                    self.handle.flush()
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            raise RuntimeError('同一安装已有进程运行，请关闭原进程后再启动') from None

    def close(self):
        if not self.handle.closed:
            if os.name == 'nt':
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            self.handle.close()
