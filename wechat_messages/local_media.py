"""Read already available files for an authenticated, revalidated message."""

import base64
from datetime import datetime
import hashlib
import re
from .content import message_text, xml_root


def read_local(directory, source, row):
    voice = row["local_type"] & 0xFFFFFFFF == 34
    root = xml_root(message_text(row, row.get("sender_username")))
    tag = "voicemsg" if voice else "videomsg"
    node = root if root is None or root.tag == tag else root.find(".//" + tag)
    names = (
        {str(row["server_id"])} if str(row["server_id"]).isdigit() and int(row["server_id"]) > 0 else set()
    )
    if node is not None:
        names.update(
            v.lower()
            for k, v in node.attrib.items()
            if k in ("md5", "newmd5", "rawmd5") and re.fullmatch("[a-fA-F0-9]{32}", v)
        )
    month = datetime.fromtimestamp(row["create_time"]).strftime("%Y-%m")
    kind = "voice" if voice else "video"
    base = directory.resolve() / "msg"
    chat = hashlib.md5(source.encode()).hexdigest()
    dirs = [base / kind / month, base / "attach" / chat / month / kind, base / kind]
    for folder in dirs:
        for name in sorted(names):
            for suffix in (".silk", ".amr", ".wav", ".mp3") if voice else (".mp4", ".mov"):
                path = folder / (name + suffix)
                if (
                    not path.is_file()
                    or path.resolve() != path
                    or not 0 < path.stat().st_size <= 32 * 1024 * 1024
                ):
                    continue
                with path.open("rb") as stream:
                    data = stream.read(32 * 1024 * 1024 + 1)
                if len(data) <= 32 * 1024 * 1024:
                    return dict(data_base64=base64.b64encode(data).decode("ascii"))
    raise FileNotFoundError("message_media_unavailable")
