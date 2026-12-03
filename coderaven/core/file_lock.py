"""Advisory local filesystem leases for cooperating processes."""
from contextlib import contextmanager
import os


@contextmanager
def file_lease(path, *, blocking=True):
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK

            def acquire():
                msvcrt.locking(stream.fileno(), mode, 1)
        else:
            import fcntl

            def acquire():
                mode = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
                fcntl.flock(stream.fileno(), mode)
        try:
            acquire()
        except OSError as exc:
            if blocking or exc.errno not in (11, 13):
                raise
            yield False
        else:
            # Closing the descriptor releases ownership even on an exception.
            yield True
