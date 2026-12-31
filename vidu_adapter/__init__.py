"""Legacy Windows task and Python import compatibility."""
from pathlib import Path
__path__.insert(0,str(Path(__file__).resolve().parents[1]/'plugins/vidu/vidu_adapter'))
