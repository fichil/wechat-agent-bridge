"""Single-owner headless Edge. DevTools uses inherited Windows pipes, never a port."""
from contextlib import contextmanager, ExitStack, suppress
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time

from .wire import check, ProbeError, remaining

EDGE = Path(r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe')


def _spawn(profile):
    import msvcrt
    with ExitStack() as stack:
        incoming, writer = os.pipe()
        stack.callback(os.close, incoming)
        stack.callback(os.close, writer)
        reader, outgoing = os.pipe()
        stack.callback(os.close, reader)
        stack.callback(os.close, outgoing)
        handles = [msvcrt.get_osfhandle(fd) for fd in (incoming, outgoing)]
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        startup = subprocess.STARTUPINFO()
        startup.lpAttributeList = {'handle_list': handles}
        args = [str(EDGE), '--headless=new', '--no-first-run', '--disable-background-networking',
                '--disable-extensions', '--use-fake-device-for-media-stream', '--disable-sync',
                '--autoplay-policy=no-user-gesture-required', '--mute-audio', '--remote-debugging-pipe',
                '--remote-debugging-io-pipes=' + ','.join(map(str, handles)),
                '--user-data-dir=' + str(profile.resolve()), 'about:blank']
        proc = subprocess.Popen(args, startupinfo=startup, close_fds=True,
                                creationflags=subprocess.CREATE_NO_WINDOW,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stack.pop_all()
        os.close(incoming)
        os.close(outgoing)
        return proc, writer, reader


def _read(reader, replies):
    buffer = bytearray()
    try:
        with os.fdopen(reader, 'rb', buffering=0) as pipe:
            while chunk := pipe.read(65536):
                buffer.extend(chunk)
                if len(buffer) > 1024 * 1024:
                    break
                while 0 in buffer:
                    end = buffer.index(0)
                    reply = json.loads(buffer[:end])
                    del buffer[:end + 1]
                    if 'id' in reply:
                        replies.put(reply)
    except (OSError, ValueError):
        pass
    finally:
        replies.put(None)


class Edge:
    def __init__(self, profile):
        self.proc, self.writer, reader = _spawn(profile)
        self.replies = queue.SimpleQueue()
        self.seq = 0
        threading.Thread(target=_read, args=(reader, self.replies), daemon=True).start()

    def call(self, method, deadline, **params):
        remaining(deadline)
        self.seq += 1
        packet = json.dumps(dict(id=self.seq, method=method, params=params)).encode() + b'\0'
        check(os.write(self.writer, packet) == len(packet), 'edge_write')
        try:
            reply = self.replies.get(timeout=min(5, remaining(deadline)))
        except queue.Empty:
            raise ProbeError('edge_timeout') from None
        check(reply and reply.get('id') == self.seq and 'result' in reply, 'edge_command')
        return reply['result']

    @contextmanager
    def page(self, url, deadline):
        # Destroy the entire storage partition, including cookies and service workers.
        context = self.call('Target.createBrowserContext', deadline, disposeOnDetach=True)['browserContextId']
        try:
            self.call('Target.createTarget', deadline, url=url, browserContextId=context)
            yield context
        finally:
            self.call('Target.disposeBrowserContext', time.monotonic() + 1.5, browserContextId=context)

    def close(self):
        if self.writer is not None:
            with suppress(Exception):
                self.call('Browser.close', time.monotonic() + 0.5)
            os.close(self.writer)
            self.writer = None
        with suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=0.8)
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=2)
