"""Upload one immutable file over SFTP. Requires Python 3.11+ and AsyncSSH."""
import argparse
import asyncio
from dataclasses import asdict, dataclass
import hashlib
import json
import logging
from pathlib import Path, PurePosixPath

import asyncssh


BLOCK = 64 * 1024
TRANSIENT = (TimeoutError, ConnectionError, asyncssh.ConnectionLost,
             asyncssh.SFTPConnectionLost, asyncssh.SFTPNoConnection)
logger = logging.getLogger(__name__)


class IntegrityError(ValueError):
    """A file at the destination does not match the expected artifact."""


@dataclass(frozen=True)
class Receipt:
    bytes: int
    sha256: str
    attempts: int
    resumed_at: int


async def remote_size(sftp, path):
    try:
        attrs = await sftp.lstat(path)
    except (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
        return None
    if attrs.type != asyncssh.FILEXFER_TYPE_REGULAR or attrs.size is None:
        raise IntegrityError(f"Expected a regular file at {path}")
    return attrs.size


async def verify_file(sftp, path, size, digest, progress):
    if await remote_size(sftp, path) != size:
        raise IntegrityError(f"Size mismatch at {path}")
    handle = await sftp.open(path, 'rb')
    checksum = hashlib.sha256()
    count = 0
    while count < size:
        data = await handle.read(min(BLOCK, size - count))
        if not data:
            raise IntegrityError(f"Unexpected end of file at {path}")
        count += len(data)
        checksum.update(data)
        progress()
    if await handle.read(1) or checksum.hexdigest() != digest:
        raise IntegrityError(f"SHA-256 or length mismatch at {path}")
    await handle.close()


async def stage_file(sftp, source, target, size, digest, progress):
    # Both the destination and content identify a partial across invocations.
    name_key = hashlib.sha256(target.name.encode()).hexdigest()[:32]
    partial = target.with_name(f".upload-{name_key}-{digest}.part")
    offset = await remote_size(sftp, partial)
    source.seek(0)
    if offset is None:
        # Another invocation may create the same partial between lstat and open.
        try:
            handle = await sftp.open(partial, 'xb')
        except asyncssh.SFTPError:
            offset = await remote_size(sftp, partial)
            if offset is None:
                raise
    if offset is not None:
        if offset > size:
            raise IntegrityError("Partial is larger than the artifact")
        handle = await sftp.open(partial, 'r+b')
        checked = 0
        while checked < offset:
            block = await handle.read(min(BLOCK, offset - checked), offset=checked)
            if not block or source.read(len(block)) != block:
                raise IntegrityError("Partial prefix does not match the artifact")
            checked += len(block)
            progress()
    else:
        offset = 0

    logger.info("Verified offset %d of %d bytes", offset, size)
    written = offset
    while written < size:
        block = source.read(min(BLOCK, size - written))
        if not block:
            raise IntegrityError("Local artifact shortened during transfer")
        if await handle.write(block, offset=written) != len(block):
            raise IntegrityError("Incomplete SFTP write")
        written += len(block)
        progress()
    if source.read(1):
        raise IntegrityError("Local artifact grew during transfer")
    await handle.close()
    await verify_file(sftp, partial, size, digest, progress)
    # Standard SFTP rename does not replace a different published file.
    for delay in (0.2, 0.5, 1.0):
        try:
            await sftp.rename(partial, target)
            return offset
        except asyncssh.SFTPPermissionDenied:
            # On Windows another verifier may still hold a read handle.
            await asyncio.sleep(delay)
    await sftp.rename(partial, target)
    return offset


async def transfer(sftp, source, target, size, digest, progress):
    if await remote_size(sftp, target) is None:
        try:
            return await stage_file(sftp, source, target, size, digest, progress)
        except (IntegrityError, asyncssh.SFTPError):
            # A concurrent writer may have published the same immutable artifact.
            if await remote_size(sftp, target) is None:
                raise
    await verify_file(sftp, target, size, digest, progress)
    return size


async def upload(source_path, target_path, connect, *, idle_seconds=300,
                 total_seconds=5400, reconnects=3):
    """Connect is an async factory returning an authenticated SSH connection."""
    target = PurePosixPath(target_path)
    if not target.name or target.name == '..':
        raise ValueError("Destination must name a file")
    if idle_seconds <= 0 or total_seconds <= 0 or reconnects < 0:
        raise ValueError("Invalid upload budgets")

    loop = asyncio.get_running_loop()
    async with asyncio.timeout(total_seconds):
        with Path(source_path).open('rb') as source:
            size = source.seek(0, 2)
            source.seek(0)
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
            for attempt in range(1, reconnects + 2):
                try:
                    async with asyncio.timeout(idle_seconds) as idle:
                        def progress():
                            idle.reschedule(loop.time() + idle_seconds)

                        conn = await connect()
                        try:
                            sftp = await conn.start_sftp_client()
                            offset = await transfer(sftp, source, target, size, digest, progress)
                        finally:
                            # A stalled peer must not block recovery on channel close.
                            conn.abort()
                    return Receipt(size, digest, attempt, offset)
                except TRANSIENT as exc:
                    if attempt > reconnects:
                        raise
                    logger.warning("Transfer interrupted (%s), reconnect %d/%d",
                                   type(exc).__name__, attempt, reconnects)
                    await asyncio.sleep(min(2 ** (attempt - 1), 8))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('host', help='SSH hostname or configured alias')
    parser.add_argument('destination', help='File path in the SFTP namespace')
    parser.add_argument('--port', type=int)
    parser.add_argument('--user')
    parser.add_argument('--known-hosts', type=Path)
    parser.add_argument('--identity-file', type=Path)
    args = parser.parse_args()
    options = {}
    if args.port is not None:
        options['port'] = args.port
    if args.user:
        options['username'] = args.user
    if args.known_hosts:
        options['known_hosts'] = str(args.known_hosts)
    if args.identity_file:
        options['client_keys'] = [str(args.identity_file)]
    logging.basicConfig(level=logging.WARNING)
    logger.setLevel(logging.INFO)
    receipt = asyncio.run(upload(args.source, args.destination,
                                 lambda: asyncssh.connect(args.host, **options)))
    print(json.dumps(asdict(receipt)))


if __name__ == '__main__':
    main()
