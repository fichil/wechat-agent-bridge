"""Bounded local media conversion, never accept URLs or a caller-supplied path."""

import base64
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import wave

import httpx


def binary(name):
    from bridge_paths import ROOT

    shipped = ROOT / "bin" / (name + ".exe")
    return str(shipped) if shipped.is_file() else shutil.which(name) or name


def process(name, path, *args):
    cmd = [
        binary(name),
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        "mov,matroska,mp3,wav,amr,aac,ogg,flac",
        "-i",
        str(path),
        *args,
    ]
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        timeout=25,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def wav(pcm):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(pcm)
    return stream.getvalue()


def segments(data, video):
    if not data or len(data) > 32 * 1024 * 1024:
        raise ValueError("media_size")
    if not video and data.startswith((b"#FO!SILK", b"\x02#!SILK", b"#!SILK")):
        import pysilk

        out = io.BytesIO()
        pysilk.decode(io.BytesIO(data), out, 16000)
        if not 0 < out.tell() <= 32000 * 90:
            raise ValueError("voice_size")
        return [(0, 90, None, wav(out.getvalue()))]
    with tempfile.TemporaryDirectory(prefix="bridge-av-") as tmp:
        source = Path(tmp) / "clip"
        source.write_bytes(data)
        info = json.loads(
            process("ffprobe", source, "-show_entries", "format=duration:stream=codec_type", "-of", "json")
        )
        duration = float(info["format"]["duration"])
        if not 0 < duration <= 180:
            raise ValueError("media_duration")
        sound = any(s["codec_type"] == "audio" for s in info["streams"])
        count = min(6, max(2, round(duration / 4))) if video else 1
        parts = []
        for i in range(count):
            start, end = i * duration / count, (i + 1) * duration / count
            picture = audio = None
            if video:
                try:
                    picture = process(
                        "ffmpeg",
                        source,
                        "-ss",
                        str((start + end) / 2),
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale=640:640:force_original_aspect_ratio=decrease",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "mjpeg",
                        "-",
                    )
                except subprocess.SubprocessError:
                    pass
            if sound:
                try:
                    pcm = process(
                        "ffmpeg",
                        source,
                        "-ss",
                        str(start),
                        "-t",
                        str(end - start),
                        "-vn",
                        "-ac",
                        "1",
                        "-ar",
                        "16000",
                        "-f",
                        "s16le",
                        "-",
                    )
                    audio = wav(pcm) if pcm else b""
                except subprocess.SubprocessError:
                    audio = b""
            parts.append((round(start, 2), round(end, 2), picture, audio))
        return parts


def transcribe(profile, key, data):
    headers = {"Authorization": "Bearer " + key}
    with httpx.Client(timeout=45, trust_env=False) as client:
        if "workspace" in profile:
            workspace = profile["workspace"]
            base = (
                f"https://{workspace}.cn-beijing.maas.aliyuncs.com"
                if workspace
                else "https://dashscope.aliyuncs.com"
            )
            uri = "data:audio/wav;base64," + base64.b64encode(data).decode("ascii")
            message = dict(role="user", content=[dict(type="input_audio", input_audio=dict(data=uri))])
            res = client.post(
                base + "/compatible-mode/v1/chat/completions",
                headers=headers,
                json=dict(model="qwen3-asr-flash", messages=[message]),
            )
            return res.raise_for_status().json()["choices"][0]["message"]["content"]
        res = client.post(
            profile["base_url"].rstrip("/") + "/audio/transcriptions",
            headers=headers,
            data=dict(model=profile["model"]),
            files={"file": ("speech.wav", data, "audio/wav")},
        )
        return res.raise_for_status().json()["text"]
