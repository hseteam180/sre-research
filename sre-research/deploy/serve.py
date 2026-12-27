"""Bind private FastAPI sockets with mode 0600 from the first connection."""

import os
import socket
import stat
import sys
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __name__ == "__main__":
    os.umask(0o177)
    path = (
        Path.home()
        / ".local/share/sre-research/data"
        / ("preview.sock" if os.getenv("RESEARCH_PREVIEW") == "1" else "studio.sock")
    )
    if path.exists() or path.is_symlink():
        meta = path.lstat()
        if not stat.S_ISSOCK(meta.st_mode) or meta.st_uid != os.getuid():
            raise SystemExit("Unsafe socket")
        with socket.socket(socket.AF_UNIX) as probe:
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise SystemExit("Another instance owns this socket")
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind(str(path))
        path.chmod(0o600)
        # Keep regular application directories traversable by their owner.
        os.umask(0o077)
        server = uvicorn.Server(
            uvicorn.Config("studio:create_app", factory=True, proxy_headers=False, access_log=False)
        )
        server.run(sockets=[sock])
        if not server.started:
            raise SystemExit(1)
