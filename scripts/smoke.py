"""Isolated HTTP smoke test; use an OS-assigned port, never production port."""
import json
import socket
import subprocess
import sys
import time
from urllib.request import urlopen
from urllib.error import URLError


def main():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.listen(16)
        # Pass the already-bound socket to avoid a port selection race.
        with subprocess.Popen([sys.executable, '-m', 'uvicorn', 'executor.app:app',
                               '--fd', str(sock.fileno()), '--log-level', 'warning'],
                              pass_fds=(sock.fileno(),)) as proc:
            try:
                for _ in range(60):
                    if proc.poll() is not None:
                        raise RuntimeError('Service exited early')
                    try:
                        with urlopen(f'http://127.0.0.1:{port}/healthz', timeout=.5) as r:
                            assert json.load(r)['status'] == 'ok'
                            assert r.status == 200
                            print('HTTP smoke test: PASS')
                            return
                    except (URLError, TimeoutError, OSError):
                        time.sleep(.1)
                raise RuntimeError('Service did not become ready')
            finally:
                proc.terminate()
                proc.wait(timeout=10)

if __name__ == '__main__':
    main()
