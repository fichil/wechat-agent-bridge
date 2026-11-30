"""Run with python -m unittest discover -s scripts/tests after installing requirements-upload.txt."""
import asyncio
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

import asyncssh

from scripts import upload_artifact as uploader


class LoopbackServer(asyncssh.SSHServer):
    def __init__(self, allowed_key):
        self.allowed_key = allowed_key

    def public_key_auth_supported(self):
        return True

    def validate_public_key(self, username, key):
        return username == 'artifact-test' and key == self.allowed_key


class InstrumentedSFTP(asyncssh.SFTPServer):
    def __init__(self, channel, fixture):
        super().__init__(channel, chroot=fixture.destination)
        self.fixture = fixture
        self.blackhole = fixture.stall_first and not fixture.server_sessions
        self.closed = asyncio.Event()
        fixture.server_sessions.append(self.closed)

    def exit(self):
        self.closed.set()
        return super().exit()

    async def write(self, file_obj, offset, data):
        f = self.fixture
        if self.blackhole:
            await f.release_writes.wait()
            raise asyncssh.SFTPConnectionLost('Discard pending write after disconnect')
        if f.stall_writes:
            await f.release_writes.wait()
        if f.duration and f.source.stat().st_size:
            due = f.started + f.duration * (offset + len(data)) / f.source.stat().st_size
            await asyncio.sleep(max(0, due - time.monotonic()))
        if f.corrupt_first_block and offset == 0:
            data = bytes([data[0] ^ 1]) + data[1:]
        count = super().write(file_obj, offset, data)
        f.written.append((offset, count))
        if f.drop_at is not None and offset + count >= f.drop_at:
            f.drop_at = None
            self.connection.abort()  # Simulate losing the ACK after the data was accepted.
        return count


class ArtifactUploadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Asyncio's per-callback debug tracing dominates loopback file reads on Windows.
        asyncio.get_running_loop().set_debug(False)
        self.space = tempfile.TemporaryDirectory()
        self.addCleanup(self.space.cleanup)
        root = Path(self.space.name)
        self.destination = root / 'sftp'
        self.destination.mkdir()
        self.source = root / 'sample'
        self.source.write_bytes(bytes(range(251)) * 1400)
        self.host_key = asyncssh.generate_private_key('ssh-ed25519')
        client_key = asyncssh.generate_private_key('ssh-ed25519')
        self.client_key = client_key
        listener = await asyncssh.create_server(
            lambda: LoopbackServer(client_key.convert_to_public()), '127.0.0.1', 0,
            server_host_keys=[self.host_key],
            sftp_factory=lambda channel: InstrumentedSFTP(channel, self))
        self.addAsyncCleanup(listener.wait_closed)
        self.addCleanup(listener.close)
        self.port = listener.get_port()
        self.connections = 0
        self.duration = 0
        self.drop_at = None
        self.corrupt_first_block = False
        self.stall_writes = False
        self.stall_first = False
        self.release_writes = asyncio.Event()
        self.server_sessions = []
        self.written = []
        self.started = time.monotonic()

        async def connect():
            self.connections += 1
            if self.stall_first and self.connections > 1:
                self.release_writes.set()
                await self.server_sessions[0].wait()
            return await asyncssh.connect(
                '127.0.0.1', port=listener.get_port(), username='artifact-test',
                client_keys=[client_key], config=None, agent_path=None,
                known_hosts=([self.host_key.convert_to_public()], [], []))
        self.connect = connect

    async def asyncTearDown(self):
        self.release_writes.set()
        async with asyncio.timeout(10):
            for closed in self.server_sessions:
                await closed.wait()

    async def send(self, **options):
        return await uploader.upload(self.source, '/result.bin', self.connect, **options)

    def partial_path(self):
        key = hashlib.sha256(b'result.bin').hexdigest()[:32]
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        return self.destination / f'.upload-{key}-{digest}.part'

    def check_destination(self, receipt):
        final = self.destination / 'result.bin'
        with final.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        self.assertEqual((final.stat().st_size, digest), (receipt.bytes, receipt.sha256))
        self.assertEqual(list(self.destination.iterdir()), [final])

    def make_large_sample(self):
        size = 51_000_000
        with self.source.open('wb') as stream:
            block = bytes(range(256)) * 4096
            for i in range(0, size, len(block)):
                stream.write(block[:min(size - i, len(block))])
        return size

    async def test_large_slow_upload(self):
        size = self.make_large_sample()
        self.duration = float(os.environ.get('ARTIFACT_SLOW_SECONDS', 0))
        self.started = time.monotonic()
        receipt = await self.send()
        elapsed = time.monotonic() - self.started
        self.check_destination(receipt)
        self.assertEqual((receipt.bytes, receipt.attempts), (size, 1))
        self.assertGreaterEqual(elapsed, self.duration)
        print(json.dumps(dict(case='large_transfer', elapsed_seconds=round(elapsed, 2),
                              **asdict(receipt))), flush=True)

    async def test_disconnect_after_write_resumes_verified_prefix(self):
        self.make_large_sample()
        cutoff = 16 * 1024 * 1024
        self.drop_at = cutoff
        receipt = await self.send()
        self.assertEqual(receipt.attempts, 2)
        self.assertEqual(receipt.resumed_at, cutoff)
        self.assertEqual(sum(n for _, n in self.written), receipt.bytes)
        self.check_destination(receipt)
        print(json.dumps(dict(case='dropped_ack', **asdict(receipt))), flush=True)

    async def test_existing_verified_partial_in_new_run(self):
        data = self.source.read_bytes()
        prefix = 47_923
        self.partial_path().write_bytes(data[:prefix])
        receipt = await self.send()
        self.assertEqual(receipt.resumed_at, prefix)
        self.assertEqual(min(off for off, _ in self.written), prefix)
        self.check_destination(receipt)

    async def test_corrupt_partial_is_never_published(self):
        self.make_large_sample()
        partial = self.partial_path()
        with self.source.open('rb') as stream:
            prefix = stream.read(11 * 1024 * 1024 - 1) + b'?'
        partial.write_bytes(prefix)
        with self.assertRaises(uploader.IntegrityError):
            await self.send()
        self.assertFalse((self.destination / 'result.bin').exists())
        self.assertEqual(partial.read_bytes(), prefix)
        self.assertEqual((self.connections, self.written), (1, []))

    async def test_repeat_and_conflicting_destination(self):
        first = await self.send()
        self.written.clear()
        self.assertEqual((await self.send()).resumed_at, first.bytes)
        self.source.write_bytes(b'B' * first.bytes)
        with self.assertRaises(uploader.IntegrityError):
            await self.send()
        self.check_destination(first)
        self.assertEqual(self.written, [])

    async def test_empty_file(self):
        self.source.write_bytes(b'')
        self.check_destination(await self.send())

    async def test_two_publishers_of_same_artifact(self):
        receipts = await asyncio.gather(self.send(), self.send())
        for receipt in receipts:
            self.check_destination(receipt)

    async def test_command_line_and_host_key_check(self):
        identity = self.source.with_name('client')
        known_hosts = self.source.with_name('hosts')
        self.client_key.write_private_key(identity)
        identity.chmod(0o600)
        async def cli(key):
            known_hosts.write_bytes(f'[127.0.0.1]:{self.port} '.encode() + key.export_public_key())
            child = await asyncio.create_subprocess_exec(
                sys.executable, '-B', uploader.__file__, str(self.source), '127.0.0.1', '/result.bin',
                '--port', str(self.port), '--user', 'artifact-test',
                '--identity-file', str(identity), '--known-hosts', str(known_hosts),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            output, errors = await child.communicate()
            return child.returncode, output, errors

        rc, _, _ = await cli(asyncssh.generate_private_key('ssh-ed25519'))
        self.assertNotEqual(rc, 0)
        self.assertEqual(list(self.destination.iterdir()), [])
        rc, output, errors = await cli(self.host_key)
        self.assertEqual(rc, 0, errors.decode(errors='replace'))
        self.check_destination(uploader.Receipt(**json.loads(output)))

    async def test_full_hash_mismatch_blocks_publication(self):
        self.corrupt_first_block = True
        with self.assertRaisesRegex(uploader.IntegrityError, 'SHA-256'):
            await self.send()
        self.assertFalse((self.destination / 'result.bin').exists())
        self.assertEqual(self.connections, 1)

    async def test_valid_full_partial_only_needs_verification(self):
        self.partial_path().write_bytes(self.source.read_bytes())
        receipt = await self.send()
        self.assertEqual(receipt.resumed_at, receipt.bytes)
        self.assertEqual(self.written, [])
        self.check_destination(receipt)

    async def test_no_progress_exhausts_reconnect_budget(self):
        self.stall_writes = True
        with self.assertRaises(TimeoutError):
            await self.send(idle_seconds=0.5, reconnects=1)
        self.assertEqual(self.connections, 2)
        self.assertFalse((self.destination / 'result.bin').exists())

    async def test_stalled_connection_recovers(self):
        self.make_large_sample()
        self.stall_first = True
        idle = float(os.environ.get('ARTIFACT_STALL_SECONDS', '0.5'))
        started = time.monotonic()
        receipt = await self.send(idle_seconds=idle)
        elapsed = time.monotonic() - started
        self.check_destination(receipt)
        self.assertEqual((receipt.attempts, receipt.resumed_at), (2, 0))
        self.assertGreaterEqual(elapsed, idle)
        print(json.dumps(dict(case='stall_recovery', idle_seconds=idle,
                              elapsed_seconds=round(elapsed, 2), **asdict(receipt))), flush=True)

    async def test_total_budget_caps_retries(self):
        self.stall_writes = True
        with self.assertRaises(TimeoutError):
            await self.send(idle_seconds=0.5, total_seconds=0.8)
        self.assertEqual(self.connections, 1)
        self.assertFalse((self.destination / 'result.bin').exists())
