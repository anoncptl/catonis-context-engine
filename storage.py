"""Replace one file at a time without ever leaving a half-written version behind."""
import os, tempfile
from pathlib import Path


def atomic_write(path, payload):
    path = Path(path)
    temporary = None
    options = {"mode": "wb"} if isinstance(payload, bytes) else {"mode": "w", "encoding": "utf-8"}
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".%s." % path.name,
                                         suffix=".tmp", delete=False, **options) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        # temporary files are created private (0600); keep the mode the file had
        os.chmod(temporary, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
