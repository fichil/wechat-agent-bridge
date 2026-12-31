"""Build a reproducible Vidu recognition package without user data or local credentials."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from integrations.vidu_manager import FILES, PROTOCOL


def package(version, output):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Expected X.Y.Z")
    output.mkdir(parents=True, exist_ok=True)
    name = "vidu-v" + version
    path = output / (name + ".zip")
    hashes = {}
    with zipfile.ZipFile(path, "x") as archive:
        for filename in FILES:
            data = (ROOT / "plugins/vidu/vidu_adapter" / filename).read_bytes()
            archive.writestr(zipfile.ZipInfo(filename), data, compress_type=zipfile.ZIP_DEFLATED)
            hashes[filename] = hashlib.sha256(data).hexdigest()
    manifest = dict(
        version=version,
        minimum=PROTOCOL,
        maximum=PROTOCOL,
        files=hashes,
        digest=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    (output / (name + ".json")).write_text(json.dumps(manifest, indent=2), encoding="utf8")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("version")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    package(args.version, args.output)
