"""Run the container smoke check over loopback without MongoDB or Telegram."""

import importlib
import json
import os
import re
import ssl
import subprocess
import sys
from importlib.util import cache_from_source
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


class OfflineRuntime:
    pool = None
    ready = False

    async def start(self) -> None:
        self.ready = True

    async def stop(self) -> None:
        self.ready = False


def install_offline_runtime() -> None:
    from functools import partial
    from unittest.mock import patch

    from tgdrive.core.config import Settings
    from tgdrive.web.app import create_app

    settings = Settings(
        _env_file=None,
        API_ID=12345,
        API_HASH="a" * 32,
        MONGODB_URI="mongodb://synthetic.invalid/tgdrive",
        MAIN_BOT_TOKEN="123456:" + "x" * 30,
        TELEGRAM_ADMIN_IDS="12345",
        STORAGE_CHANNEL=-1001234567890,
        ADMIN_PASSWORD="synthetic-container-password",  # noqa: S106
        ENCRYPTION_KEY="e" * 64,
        SESSION_SECRET="s" * 48,
    )
    patch(
        "tgdrive.web.app.create_app",
        partial(create_app, settings, runtime=OfflineRuntime()),
    ).start()


def verify() -> None:
    assert (os.getuid(), os.getgid()) == (10001, 10001), "Wrong runtime user"
    for name in ("/app/data", "/app/cache"):
        assert os.access(name, os.W_OK), f"{name} is not writable"
    for name in ("/app/.env", "/app/.git"):
        assert not Path(name).exists(), f"{name} must not be bundled"

    assert not os.access("/app/tgdrive", os.W_OK), "The app can change its own code"

    import aiohttp

    for module in ("telethon", "cryptg", "argon2", "libarchive"):
        importlib.import_module(module)
    for source in (json.__file__, aiohttp.__file__, "/app/tgdrive/server.py"):
        assert Path(cache_from_source(source)).is_file(), f"{source} is not compiled"
    roots = ssl.create_default_context().get_ca_certs()
    assert "emSign ECC Root CA - G3" not in str(roots), "Unexpected trusted CA"

    for command in (
        ("ffmpeg", "-version"),
        ("ffprobe", "-version"),
        ("pdftoppm", "-v"),
        ("qpdf", "--version"),
        ("prlimit", "--version"),
        ("aria2c", "--version"),
    ):
        subprocess.run(command, check=True, capture_output=True, timeout=15)  # noqa: S603

    opener = build_opener(ProxyHandler({}))

    def fetch(path: str) -> bytes:
        with opener.open("http://127.0.0.1:8000" + path, timeout=10) as response:
            assert response.status == 200, f"{path} returned {response.status}"
            body = response.read()
        assert body, f"{path} returned an empty response"
        return body

    for endpoint in ("/health/live", "/health/ready", "/healthz"):
        assert json.loads(fetch(endpoint)) == {"status": "ok"}, endpoint

    # Built Vite asset names vary by revision. Use the URLs actually served by /.
    html = fetch("/").decode()
    assets = re.findall(r"""(?:href|src)=["'](/assets/[^"']+)["']""", html)
    assert any(asset.endswith(".js") for asset in assets), "Missing built JavaScript"
    for asset in assets:
        fetch(asset)

    player = fetch("/stream?path=/synthetic")
    assert b'id="video-player"' in player, "Missing video player"
    fetch("/static/js/video-player.js")
    fetch("/static/player.css")
    print("Offline container smoke check passed")


# The mounted sitecustomize hook only supplies the launcher with offline dependencies.
if __name__ == "sitecustomize" and sys.orig_argv[1:3] == ["-m", "tgdrive.server"]:
    install_offline_runtime()
elif __name__ == "__main__":
    verify()
