"""Local HTTP application; importing this package never scans WeChat."""

from pathlib import Path

_source = Path(__file__).resolve().parents[1]/'apps/backend'
if _source.is_dir():
    __path__.insert(0,str(_source))
