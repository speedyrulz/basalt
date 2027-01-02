"""Run a program together with every process it starts, and end them all when this process's input closes.

  python tree.py PROGRAM ARG...      (serve/engine/lifeline.py popen_tree)

The death signal that ties an engine to the server reaches the server's own child only. A program that starts an engine itself,
such as basalt-bench, would leave that engine behind when it is killed. So this process stands between: its input is a pipe whose
other end only the server has. The server closes it to end the program, and the server's own death closes it too. Then the
program's process group is killed (Windows: its process tree), and this process ends only once all of it is gone, so that what
waits for it knows that the cards are free.
"""
import os
import signal
import subprocess
import sys
import threading

WINDOWS = os.name == "nt"
PR_SET_CHILD_SUBREAPER = 36
POLL_S = 0.05


def until_closed(end: threading.Event) -> None:
    try:
        while os.read(0, 1):
            pass
    except OSError:
        pass
    end.set()


def kill_all(child: subprocess.Popen) -> None:
    """End what still runs of `child`'s processes and wait for it."""
    if WINDOWS:
        if child.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(child.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        child.wait()
        return
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.wait()
    try:
        while True:                                     # Linux: the orphans of the group are this process's to wait for
            os.wait()
    except ChildProcessError:
        pass


def main(args: list[str]) -> int:
    end = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: end.set())
    if sys.platform.startswith("linux"):
        import ctypes
        ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    threading.Thread(target=until_closed, args=(end,), daemon=True).start()
    child = subprocess.Popen(args, stdin=subprocess.DEVNULL, **({} if WINDOWS else {"process_group": 0}))
    while not end.is_set() and child.poll() is None:
        end.wait(POLL_S)
    kill_all(child)
    return child.returncode if child.returncode >= 0 else 1


if __name__ == "__main__":
    os._exit(main(sys.argv[1:]))                        # a thread is still reading the input
