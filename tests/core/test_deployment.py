"""Deployment defaults must preserve credentials and keep proxy trust narrow."""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from argon2 import PasswordHasher

from tgdrive.core import sizing
from tgdrive.core.config import Settings
from tgdrive.core.deployment import installation_secrets
from tgdrive.server import main, trusted_proxy_ips
from tgdrive.storage.mongo import DatabaseUnavailable


def test_generated_keys_survive_restarts_and_concurrent_startup(tmp_path):
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(
            workers.map(
                lambda _: installation_secrets(tmp_path, {}, existing_drive=False),
                range(4),
            )
        )
    assert all(result == results[0] for result in results)
    saved = tmp_path / "deployment-secrets.json"
    assert saved.stat().st_mode & 0o777 == 0o600
    assert len(results[0]["SESSION_SECRET"]) >= 32
    assert installation_secrets(tmp_path, {}, existing_drive=False) == results[0]


def test_existing_drive_never_gets_replacement_keys(tmp_path):
    with pytest.raises(ValueError, match=r"original.*SESSION_SECRET"):
        installation_secrets(tmp_path, {}, existing_drive=True)
    assert not (tmp_path / "deployment-secrets.json").exists()


@pytest.mark.parametrize("damage", ["invalid-json", "permissions", "symlink"])
def test_saved_keys_are_never_silently_replaced(tmp_path, damage):
    original = installation_secrets(tmp_path, {}, existing_drive=False)
    saved = tmp_path / "deployment-secrets.json"
    if damage == "invalid-json":
        saved.write_text("damaged private file")
    elif damage == "permissions":
        saved.chmod(0o644)
    else:
        saved.rename(tmp_path / "preserved.json")
        saved.symlink_to(tmp_path / "preserved.json")
    before = saved.read_bytes()
    with pytest.raises((OSError, ValueError)):
        installation_secrets(tmp_path, {}, existing_drive=False)
    assert saved.read_bytes() == before
    if damage == "symlink":
        assert json.loads((tmp_path / "preserved.json").read_text()) == original


def test_existing_mongodb_bootstrap_reopens_with_only_database_configuration(
    tmp_path, monkeypatch
):
    """A new server must reuse the owner's hash and both original keys."""
    from tgdrive.storage import mongo

    owner_hash = PasswordHasher().hash("original synthetic owner password")
    bootstrap = {
        "API_ID": 12345,
        "API_HASH": "a" * 32,
        "BOT_TOKENS": "123456:" + "x" * 30,
        "STORAGE_CHANNEL": -1001234567890,
        "ADMIN_PASSWORD_HASH": owner_hash,
        "SESSION_SECRET": "s" * 48,
    }
    fake = SimpleNamespace(
        db=SimpleNamespace(
            settings=SimpleNamespace(find_one=lambda _: {"document": bootstrap})
        )
    )
    monkeypatch.setenv("TGDRIVE_AUTO_SECRETS", "true")
    monkeypatch.setenv("MONGODB_URI", "mongodb://synthetic.invalid")
    monkeypatch.setenv("ENCRYPTION_KEY", "e" * 64)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    for key in ("SESSION_SECRET", "ADMIN_PASSWORD_HASH"):
        monkeypatch.setenv(key, "")
    monkeypatch.setattr(mongo, "configure", lambda *_args: fake)
    monkeypatch.setattr(
        "tgdrive.settings.managed_settings.read_document", lambda _: None
    )
    settings = Settings(_env_file=None)
    assert settings.admin_password_hash is not None
    assert settings.admin_password_hash.get_secret_value() == owner_hash
    assert settings.session_secret.get_secret_value() == bootstrap["SESSION_SECRET"]
    assert not (tmp_path / "deployment-secrets.json").exists()


def test_sizes_saved_on_another_server_do_not_come_back(tmp_path, monkeypatch):
    """The saved copy of the settings may come from a much smaller server."""
    bootstrap = recovery_configuration(tmp_path, monkeypatch) | {
        "CACHE_MEMORY_BYTES": 1,
        "MAX_CONCURRENT_TRANSFERS": 2,
        "PRELOAD_MAX_JOBS": 1,
        "TELEGRAM_MAX_QUEUE": 3,
        "TELEGRAM_REQUEST_LIMIT": 5,
    }
    backend = SimpleNamespace(
        db=SimpleNamespace(
            settings=SimpleNamespace(find_one=lambda _: {"document": bootstrap})
        )
    )
    monkeypatch.setattr("tgdrive.storage.mongo.configure", lambda *_args: backend)
    monkeypatch.setattr(
        "tgdrive.settings.managed_settings.read_document", lambda _: None
    )
    settings = Settings(_env_file=None)
    assert settings.cache_memory_bytes == sizing.current().cache_bytes
    assert settings.max_concurrent_transfers is None
    assert settings.preload_max_jobs == sizing.current().preload_jobs
    assert settings.telegram_max_queue == sizing.current().media_queue
    # Telegram's limits belong to the accounts, not to the server.
    assert settings.telegram_request_limit == 5
    # A value set on this server wins.
    monkeypatch.setenv("CACHE_MEMORY_BYTES", "12345")
    monkeypatch.setenv("MAX_CONCURRENT_TRANSFERS", "7")
    settings = Settings(_env_file=None)
    assert settings.cache_memory_bytes == 12345
    assert settings.max_concurrent_transfers == 7


@pytest.mark.parametrize("auto_secrets", ["true", None])
def test_new_container_can_generate_keys_before_explicit_initialization(
    tmp_path, monkeypatch, auto_secrets
):
    """A lost database also needs this: only the old one knew the secret."""
    from tgdrive.storage import mongo

    monkeypatch.delenv("BOT_TOKENS", raising=False)
    monkeypatch.delenv("TGDRIVE_AUTO_SECRETS", raising=False)
    if auto_secrets:
        monkeypatch.setenv("TGDRIVE_AUTO_SECRETS", auto_secrets)
    for key, value in {
        "MONGODB_URI": "mongodb://synthetic.invalid",
        "ENCRYPTION_KEY": "e" * 64,
        "DATA_DIR": str(tmp_path),
        "API_ID": "12345",
        "API_HASH": "a" * 32,
        "MAIN_BOT_TOKEN": "123456:" + "x" * 30,
        "TELEGRAM_ADMIN_IDS": "12345",
        "STORAGE_CHANNEL": "-1001234567890",
        "ADMIN_PASSWORD": "new synthetic owner password",
        "ADMIN_PASSWORD_HASH": "",
        "SESSION_SECRET": "",
    }.items():
        monkeypatch.setenv(key, value)
    fake = SimpleNamespace(
        db=SimpleNamespace(
            settings=SimpleNamespace(find_one=lambda _: None),
            catalog=SimpleNamespace(find_one=lambda _: None),
        )
    )
    monkeypatch.setattr(mongo, "configure", lambda *_args: fake)
    monkeypatch.setattr(
        "tgdrive.settings.managed_settings.read_document", lambda _: None
    )
    first = Settings(_env_file=None)
    second = Settings(_env_file=None)
    assert first.session_secret == second.session_secret
    assert first.admin_password_hash is None
    assert first.bot_tokens == (first.main_bot_token_value,)
    assert first.telegram_admin_ids == (12345,)


def recovery_configuration(tmp_path, monkeypatch, **overrides):
    values = {
        "API_ID": 12345,
        "API_HASH": "a" * 32,
        "BOT_TOKENS": "123456:" + "x" * 30,
        "STORAGE_CHANNEL": -1001234567890,
        "ADMIN_PASSWORD_HASH": PasswordHasher().hash("original owner password"),
        "SESSION_SECRET": "s" * 48,
    }
    environment = {
        "MONGODB_URI": "mongodb://synthetic.invalid",
        "ENCRYPTION_KEY": "e" * 64,
        "DATA_DIR": str(tmp_path),
        "ADMIN_PASSWORD": "",
        "ADMIN_PASSWORD_HASH": "",
        "SESSION_SECRET": "",
        **overrides,
    }
    for key, value in environment.items():
        monkeypatch.setenv(key, str(value))
    return values


def uri_file_configuration(tmp_path, monkeypatch, path, **overrides):
    """Settings from MONGODB_URI_FILE, with the address each reader received."""
    bootstrap = recovery_configuration(
        tmp_path,
        monkeypatch,
        MONGODB_URI_FILE=str(path),
        **{"MONGODB_URI": "", **overrides},
    )
    addresses = []

    def configure(_directory, uri, _database):
        addresses.append(uri)
        return SimpleNamespace(
            db=SimpleNamespace(
                settings=SimpleNamespace(find_one=lambda _: {"document": bootstrap})
            )
        )

    monkeypatch.setattr("tgdrive.storage.mongo.configure", configure)
    monkeypatch.setattr(
        "tgdrive.settings.managed_settings.read_document", lambda _: None
    )
    return addresses


def test_mongodb_address_can_come_from_a_file(tmp_path, monkeypatch, caplog):
    from tgdrive.storage.mongo import bootstrap_values

    path = tmp_path / "mongodb-uri"
    path.write_text("\n mongodb://owner:file-password@db.invalid/ \n")
    addresses = uri_file_configuration(tmp_path, monkeypatch, path)
    with caplog.at_level("DEBUG"):
        settings = Settings(_env_file=None)
    expected = "mongodb://owner:file-password@db.invalid/"
    assert settings.mongodb_uri.get_secret_value() == expected
    assert addresses == [expected]
    saved = bootstrap_values(settings)
    assert not {"MONGODB_URI", "MONGODB_URI_FILE"} & saved.keys()
    assert "MONGODB_URI_FILE" not in settings.model_dump(by_alias=True)
    for text in (repr(settings), str(saved), caplog.text):
        assert "file-password" not in text and str(path) not in text


def test_a_new_drive_does_not_save_the_sizes_of_its_server(tmp_path, monkeypatch):
    """The drive may move to a smaller server or back to an older version."""
    from tests.support.recovery_fixtures import settings as drive_settings
    from tgdrive.core import sizing
    from tgdrive.storage.mongo import bootstrap_values

    saved = []
    for server in (sizing.Server(1, 512 * 1024**2), sizing.Server(64, 256 * 1024**3)):
        monkeypatch.setattr(sizing, "_sizes", sizing.choose(server))
        values = bootstrap_values(drive_settings(tmp_path))
        values.pop("ADMIN_PASSWORD_HASH")  # Salted again each time.
        saved.append(values)
    assert saved[0] == saved[1]
    assert "PRELOAD_MAX_JOBS" not in saved[0]


def test_mongodb_uri_wins_over_the_file(tmp_path, monkeypatch):
    addresses = uri_file_configuration(
        tmp_path,
        monkeypatch,
        tmp_path / "never-written",
        MONGODB_URI="mongodb://direct.invalid",
    )
    settings = Settings(_env_file=None)
    assert settings.mongodb_uri.get_secret_value() == "mongodb://direct.invalid"
    assert addresses == ["mongodb://direct.invalid"]


def test_startup_waits_for_the_mongodb_address_file(tmp_path, monkeypatch):
    path = tmp_path / "mongodb-uri"
    path.write_text("")
    uri_file_configuration(tmp_path, monkeypatch, path)
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            path.write_text("mongodb://late.invalid\n")

    monkeypatch.setattr("tgdrive.core.config.time.sleep", sleep)
    settings = Settings(_env_file=None)
    assert settings.mongodb_uri.get_secret_value() == "mongodb://late.invalid"
    assert len(waits) == 2


@pytest.mark.parametrize("problem", ["missing", "empty", "directory", "binary", "uri"])
def test_unusable_mongodb_address_file_names_only_the_variable(
    tmp_path, monkeypatch, caplog, problem
):
    path = tmp_path / "private-name"
    if problem == "empty":
        path.write_text("  \n")
    elif problem == "directory":
        path.mkdir()
    elif problem == "binary":
        path.write_bytes(b"\xff\xfeprivate-name")
    addresses = uri_file_configuration(
        tmp_path,
        monkeypatch,
        "mongodb://owner:private-name@db.invalid" if problem == "uri" else path,
    )
    monkeypatch.setattr("tgdrive.core.config.MONGODB_URI_FILE_WAIT_SECONDS", 0)
    with (
        caplog.at_level("DEBUG"),
        pytest.raises(DatabaseUnavailable, match="MONGODB_URI_FILE") as error,
    ):
        Settings(_env_file=None)
    assert "private-name" not in str(error.value) + caplog.text
    assert addresses == []


def test_explicit_rotation_is_not_hidden_by_saved_mongodb_settings(
    tmp_path, monkeypatch
):
    bootstrap = recovery_configuration(
        tmp_path,
        monkeypatch,
        ADMIN_PASSWORD="replacement owner password",
        SESSION_SECRET="replacement-signing-secret-" * 3,
        ENCRYPTION_KEY="e" * 64,
        STORAGE_CHANNEL=-1009876543210,
    )
    backend = SimpleNamespace(
        db=SimpleNamespace(
            settings=SimpleNamespace(find_one=lambda _: {"document": bootstrap})
        )
    )
    monkeypatch.setattr("tgdrive.storage.mongo.configure", lambda *_args: backend)
    monkeypatch.setattr(
        "tgdrive.settings.managed_settings.read_document", lambda _: None
    )
    settings = Settings(_env_file=None)
    assert settings.storage_channel == -1009876543210
    assert (
        settings.session_secret.get_secret_value() == "replacement-signing-secret-" * 3
    )
    assert settings.admin_password.get_secret_value() == "replacement owner password"
    assert settings.admin_password_hash is None


def test_database_outage_rejects_startup_even_with_saved_recovery_keys(
    tmp_path, monkeypatch
):
    bootstrap = recovery_configuration(
        tmp_path, monkeypatch, TGDRIVE_AUTO_SECRETS="true"
    )
    keys = installation_secrets(tmp_path, {}, existing_drive=False)
    bootstrap["SESSION_SECRET"] = keys["SESSION_SECRET"]

    def unavailable(_query):
        raise ConnectionError("synthetic database outage")

    backend = SimpleNamespace(
        db=SimpleNamespace(settings=SimpleNamespace(find_one=unavailable))
    )
    monkeypatch.setattr("tgdrive.storage.mongo.configure", lambda *_args: backend)
    monkeypatch.setattr(
        "tgdrive.settings.managed_settings.read_document",
        lambda _: pytest.fail("Do not query unavailable MongoDB a second time"),
    )
    before = (tmp_path / "deployment-secrets.json").read_bytes()
    with pytest.raises(DatabaseUnavailable, match="MongoDB is unavailable"):
        Settings(_env_file=None)
    assert (tmp_path / "deployment-secrets.json").read_bytes() == before


def test_database_outage_does_not_generate_replacement_recovery_keys(
    tmp_path, monkeypatch
):
    recovery_configuration(tmp_path, monkeypatch, TGDRIVE_AUTO_SECRETS="true")

    def unavailable(_query):
        raise ConnectionError("synthetic database outage")

    monkeypatch.setattr(
        "tgdrive.storage.mongo.configure",
        lambda *_args: SimpleNamespace(
            db=SimpleNamespace(settings=SimpleNamespace(find_one=unavailable))
        ),
    )
    with pytest.raises(DatabaseUnavailable, match="MongoDB is unavailable"):
        Settings(_env_file=None)
    assert not (tmp_path / "deployment-secrets.json").exists()


def test_proxy_discovery_trusts_only_resolved_private_addresses(monkeypatch):
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    monkeypatch.setenv("TGDRIVE_PROXY_HOSTS", "coolify-proxy")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *_args, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))
            for address in ("10.0.2.2", "10.0.2.2", "8.8.8.8", "0.0.0.0")  # noqa: S104
            if host == "coolify-proxy"
        ],
    )
    assert set(trusted_proxy_ips().split(",")) == {"127.0.0.1", "::1", "10.0.2.2"}


def test_proxy_discovery_failure_does_not_trust_the_network(monkeypatch, caplog):
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "auto")
    monkeypatch.setenv("TGDRIVE_PROXY_HOSTS", "coolify-proxy")

    def unavailable(*_args, **_kwargs):
        raise socket.gaierror("synthetic DNS failure")

    monkeypatch.setattr(socket, "getaddrinfo", unavailable)
    assert set(trusted_proxy_ips().split(",")) == {"127.0.0.1", "::1"}
    assert "could not be resolved" in caplog.text


def test_a_proxy_on_the_same_server_is_trusted_through_the_gateway(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    monkeypatch.setenv("TGDRIVE_PROXY_HOSTS", "@gateway")
    routes = tmp_path / "route"
    monkeypatch.setattr("tgdrive.server._ROUTES", str(routes))
    assert set(trusted_proxy_ips().split(",")) == {"127.0.0.1", "::1"}
    gateway = int.from_bytes(bytes([172, 21, 0, 1]), sys.byteorder)
    network = int.from_bytes(bytes([172, 21, 0, 0]), sys.byteorder)
    routes.write_text(
        "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
        f"eth0 00000000 {gateway:08X} 0003 0 0 0 00000000 0 0 0\n"
        f"eth0 {network:08X} 00000000 0001 0 0 0 0000FFFF 0 0 0\n"
    )
    assert set(trusted_proxy_ips().split(",")) == {"127.0.0.1", "::1", "172.21.0.1"}


def test_explicit_proxy_configuration_is_preserved(monkeypatch):
    monkeypatch.setenv("TGDRIVE_PROXY_HOSTS", "@gateway")
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "127.0.0.1,10.0.2.0/24")
    assert trusted_proxy_ips() == "127.0.0.1,10.0.2.0/24"


def test_proxy_address_is_followed_and_kept_through_a_dns_failure(monkeypatch, caplog):
    from tgdrive.server import ProxyAddresses

    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "auto")
    monkeypatch.setenv("TGDRIVE_PROXY_HOSTS", "coolify-proxy")
    answers = iter(["10.0.2.2", None, None, "10.0.2.9"])

    def lookup(*_args, **_kwargs):
        address = next(answers)
        if address is None:
            raise socket.gaierror("synthetic DNS failure")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    addresses = ProxyAddresses()
    assert addresses.can_change
    seen = [set(addresses().split(",")) - {"127.0.0.1", "::1"} for _ in range(4)]
    assert seen == [{"10.0.2.2"}, {"10.0.2.2"}, {"10.0.2.2"}, {"10.0.2.9"}]
    assert caplog.text.count("could not be resolved") == 1

    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "10.1.0.0/24")
    assert not ProxyAddresses().can_change


@pytest.mark.parametrize("auto_secrets", ["false", "true"])
def test_container_launcher_keeps_one_worker_without_waiting_for_manual_init(
    monkeypatch, auto_secrets
):
    from tgdrive import server
    from tgdrive.web.service_gate import ServiceGate

    monkeypatch.setenv("TGDRIVE_AUTO_SECRETS", auto_secrets)
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "127.0.0.1")
    app = SimpleNamespace(state=SimpleNamespace(gate=ServiceGate(), stop_process=None))
    monkeypatch.setattr("tgdrive.web.app.create_app", lambda: app)
    launched = server.create_server()
    config = launched.config
    assert config.host == "0.0.0.0" and config.port == 8000  # noqa: S104
    assert config.workers == 1 and config.access_log is False
    # Proxies reuse idle connections for up to 90 seconds.
    assert config.timeout_keep_alive > 90
    # The rest of a stop has to fit in the 30 s that Docker hosts often allow.
    assert config.timeout_graceful_shutdown is not None
    assert config.timeout_graceful_shutdown <= 10
    # Forwarded headers are handled once, by TGDrive's own middleware.
    assert config.proxy_headers is False
    loaded = cast(Any, config.app)()
    assert loaded._headers.trusted_hosts.trusted_hosts == {
        ipaddress.ip_address("127.0.0.1")
    }
    assert launched.app is app and app.state.stop_process == launched.fail


@pytest.mark.parametrize(
    ("started", "failed", "code"),
    [(True, False, None), (True, True, 1), (False, False, 3)],
)
def test_container_launcher_reports_failures_to_the_restart_policy(
    monkeypatch, started, failed, code
):
    from tgdrive import server

    def run(launched):
        launched.started = started
        if failed:
            launched.fail()
            assert launched.should_exit

    monkeypatch.setattr(server.Server, "run", run)
    if code is None:
        main()
        return
    with pytest.raises(SystemExit) as stopped:
        main()
    assert stopped.value.code == code


def test_hosted_and_local_compose_resolve_without_real_credentials(tmp_path):
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("Docker Compose is needed for deployment configuration validation")
    root = Path(__file__).resolve().parents[2]
    for name in (
        "compose.yaml",
        "compose.coolify.yaml",
        "compose.mongodb.yaml",
        "compose.override.yaml",
        "compose.prebuilt.yaml",
        "compose.server.yaml",
        "compose.source.yaml",
    ):
        shutil.copyfile(root / name, tmp_path / name)
    fixture = {
        "MONGODB_URI": "mongodb://synthetic.invalid",
        "ENCRYPTION_KEY": "e" * 64,
        "API_ID": "12345",
        "API_HASH": "a" * 32,
        "MAIN_BOT_TOKEN": "123456:" + "x" * 30,
        "TELEGRAM_ADMIN_IDS": "12345",
        "STORAGE_CHANNEL": "-1001234567890",
        "ADMIN_PASSWORD": "synthetic owner password",
        "SESSION_SECRET": "s" * 48,
    }
    (tmp_path / ".env").write_text(
        "".join(f"{key}={value}\n" for key, value in fixture.items())
    )
    image = "ghcr.io/example/tgdrive-deployment@sha256:" + "a" * 64
    environment = {**os.environ, **fixture}
    environment.pop("TGDRIVE_IMAGE", None)
    environment.pop("BOT_TOKENS", None)
    environment.pop("COMPOSE_FILE", None)
    environment.pop("BIND_ADDRESS", None)
    environment.pop("PORT", None)
    environment.pop("TGDRIVE_RESTART_POLICY", None)
    environment.pop("COOKIE_SECURE", None)
    environment.pop("TGDRIVE_MEMORY_LIMIT", None)
    environment.pop("MONGODB_MEMORY_LIMIT", None)

    def config(*files, service="app"):
        arguments = [docker, "compose"]
        for name in files:
            arguments.extend(["-f", name])
        result = subprocess.run(  # noqa: S603 - fixed CLI and synthetic config only
            [*arguments, "config", "--format", "json"],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
        )
        if "is not a docker command" in result.stderr:
            pytest.skip("Docker Compose plugin is not installed")
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)["services"][service]

    hosted = config("compose.yaml")
    assert not hosted.get("ports")
    assert hosted["environment"]["TGDRIVE_PROXY_HOSTS"] == "coolify-proxy"
    assert hosted["environment"]["SESSION_SECRET"] == fixture["SESSION_SECRET"]
    assert hosted["environment"]["COOKIE_SECURE"] == "true"
    assert hosted["restart"] == "unless-stopped"
    assert hosted["image"] == "ghcr.io/techshreyash/tgdrive:latest"
    assert hosted["pull_policy"] == "always"
    assert "build" not in hosted
    # No limit by default: TGDrive measures the server and sizes itself.
    assert int(hosted.get("mem_limit", 0)) == 0
    environment["TGDRIVE_MEMORY_LIMIT"] = "2g"
    assert config("compose.yaml")["mem_limit"] == str(2 * 1024**3)
    del environment["TGDRIVE_MEMORY_LIMIT"]
    assert hosted["stop_grace_period"] == "1m30s"
    assert hosted["init"] is True
    environment["TGDRIVE_IMAGE"] = image
    prebuilt = config("compose.prebuilt.yaml")
    assert prebuilt["image"] == image
    assert "build" not in prebuilt
    assert prebuilt == config("compose.yaml")
    environment["TGDRIVE_IMAGE"] = "ghcr.io/example/tgdrive-deployment:dev"
    local = config()
    assert local["image"] == environment["TGDRIVE_IMAGE"]
    assert "build" not in local
    assert local["ports"][0]["host_ip"] == "127.0.0.1"
    assert str(local["ports"][0]["published"]) == "8000"
    assert local["environment"]["SESSION_SECRET"] == fixture["SESSION_SECRET"]
    assert local["environment"]["TGDRIVE_PROXY_HOSTS"] == ""
    assert local["environment"]["COOKIE_SECURE"] == "false"
    assert local["restart"] == "no"
    server = config("compose.yaml", "compose.server.yaml")
    assert server["ports"][0]["host_ip"] == "127.0.0.1"
    assert server["environment"]["COOKIE_SECURE"] == "true"
    assert server["environment"]["TGDRIVE_PROXY_HOSTS"] == "@gateway"
    assert server["environment"]["FORWARDED_ALLOW_IPS"] == ""
    assert server["restart"] == "unless-stopped"
    assert "build" not in server
    source = config("compose.yaml", "compose.override.yaml", "compose.source.yaml")
    assert source["image"] == "tgdrive:local"
    assert source["pull_policy"] == "build"
    assert source["build"]["dockerfile"] == "Dockerfile"
    assert source["volumes"] == local["volumes"]
    for deployment in (hosted, prebuilt, local, server, source):
        assert deployment["environment"]["MAIN_BOT_TOKEN"] == fixture["MAIN_BOT_TOKEN"]
        assert deployment["environment"]["TELEGRAM_ADMIN_IDS"] == "12345"
        assert "BOT_TOKENS" not in deployment["environment"]
        assert "CACHE_MEMORY_BYTES" not in deployment["environment"]
        assert "AUTO_PRELOAD" not in deployment["environment"]
        assert deployment["environment"]["DATA_DIR"] == "/app/data"
        assert deployment["environment"]["CACHE_DIR"] == "/app/cache"

    # The optional database is private to the Compose network, and the app gets
    # its own database account instead of the administrator's.
    environment["MONGODB_PASSWORD"] = "synthetic-app-password"
    environment["MONGODB_ROOT_PASSWORD"] = "synthetic-root-password"
    bundled = ("compose.yaml", "compose.server.yaml", "compose.mongodb.yaml")
    app = config(*bundled)
    assert app["environment"]["MONGODB_URI"] == (
        "mongodb://tgdrive:synthetic-app-password@mongodb:27017/tgdrive"
        "?directConnection=true"
    )
    assert "synthetic-root-password" not in json.dumps(app)
    assert app["depends_on"]["mongodb"]["condition"] == "service_healthy"
    mongodb = config(*bundled, service="mongodb")
    assert not mongodb.get("ports")
    for service in ("app", "mongodb"):
        assert config("compose.coolify.yaml", service=service) == config(
            "compose.yaml", "compose.mongodb.yaml", service=service
        )
    assert mongodb["restart"] == "unless-stopped"
    assert {volume["target"] for volume in mongodb["volumes"]} == {
        "/data/db",
        "/data/configdb",
    }

    # Optional .env values pass through unchanged, including zero and false.
    overrides = {
        "DEMO_MODE": "true",
        "REMOTE_DOWNLOAD_CONCURRENCY": "3",
        "CACHE_MEMORY_BYTES": "536870912",
        "CACHE_DISK_BYTES": "0",
        "AUTO_PRELOAD": "false",
        "UPLOAD_SPLIT_MIB": "0",
        "TIMEZONE": "UTC",
    }
    (tmp_path / ".env").write_text(
        "".join(f"{key}={value}\n" for key, value in (fixture | overrides).items())
    )
    for files in (
        ("compose.yaml",),
        ("compose.prebuilt.yaml",),
        (),
        ("compose.yaml", "compose.server.yaml"),
    ):
        rendered = config(*files)["environment"]
        assert {key: rendered[key] for key in overrides} == overrides

    # Old .env files remain usable without enabling the bot interface.
    legacy = dict(fixture)
    legacy["BOT_TOKENS"] = legacy.pop("MAIN_BOT_TOKEN")
    legacy.pop("TELEGRAM_ADMIN_IDS")
    (tmp_path / ".env").write_text(
        "".join(f"{key}={value}\n" for key, value in legacy.items())
    )
    environment.pop("MAIN_BOT_TOKEN", None)
    environment.pop("TELEGRAM_ADMIN_IDS", None)
    rendered = config("compose.yaml")["environment"]
    assert rendered["BOT_TOKENS"] == legacy["BOT_TOKENS"]
    assert rendered["MAIN_BOT_TOKEN"] == ""
    assert rendered["TELEGRAM_ADMIN_IDS"] == ""


def test_container_health_check_does_not_depend_on_other_services():
    """A proxy hides an unhealthy container, including its repair pages."""
    root = Path(__file__).resolve().parents[2]
    _, check = (root / "Dockerfile").read_text().split("\nHEALTHCHECK ", 1)
    assert "http://127.0.0.1:8000/health/live" in check
    smoke = (root / "scripts/smoke-container.sh").read_text()
    assert "Healthcheck.Test" in smoke and "grep -q /health/live" in smoke


@pytest.mark.parametrize(
    ("server_gib", "limit", "cache"),
    [
        (1, "max", "0.250"),
        (4, "max", "0.250"),
        (16, "max", "1.000"),
        (128, "max", "8.000"),
        (128, str(6 * 1024**3), "1.500"),
        (4, str(1024**3), "0.250"),
        (64, None, "4.000"),
    ],
)
def test_bundled_mongodb_cache_follows_the_server(tmp_path, server_gib, limit, cache):
    compose = (Path(__file__).parents[2] / "compose.mongodb.yaml").read_text()
    script = compose.split("quarter of a container limit, and at least 256.\n")[1]
    script = script.split("exec docker-entrypoint.sh")[0].replace("$$", "$")
    meminfo, maximum = tmp_path / "meminfo", tmp_path / "memory.max"
    meminfo.write_text(f"MemTotal:       {server_gib * 1024**2} kB\nMemFree: 1 kB\n")
    if limit is not None:
        maximum.write_text(limit + "\n")
    script = script.replace("/proc/meminfo", str(meminfo)).replace(
        "/sys/fs/cgroup/memory.max", str(maximum)
    )
    result = subprocess.run(  # noqa: S603 - the repository's own script
        ["/bin/bash", "-c", script + 'echo "$cache"'], capture_output=True, text=True
    )
    assert (result.stdout.strip(), result.stderr) == (cache, "")


def test_older_compose_entry_point_has_the_same_settings():
    root = Path(__file__).resolve().parents[2]
    current, older = (
        [
            line
            for line in (root / name).read_text().splitlines()
            if not line.lstrip().startswith("#")
        ]
        for name in ("compose.yaml", "compose.prebuilt.yaml")
    )
    assert current == older


def test_environment_template_contains_only_required_bootstrap_values():
    root = Path(__file__).resolve().parents[2]
    keys = {
        line.split("=", 1)[0]
        for line in (root / ".env.example").read_text().splitlines()
        if line and not line.startswith("#")
    }
    assert keys == {
        "MONGODB_URI",
        "API_ID",
        "API_HASH",
        "MAIN_BOT_TOKEN",
        "STORAGE_CHANNEL",
        "ADMIN_PASSWORD",
        "ENCRYPTION_KEY",
    }


def test_environment_template_starts_the_same_files_as_the_guides():
    root = Path(__file__).resolve().parents[2]
    template = (root / ".env.example").read_text().splitlines()
    choices = [line[1:] for line in template if line.startswith("#COMPOSE_FILE=")]
    for choice, guide in zip(choices, ("setup.md", "setup-server.md"), strict=True):
        assert choice in (root / "docs" / guide).read_text()
        for name in choice.partition("=")[2].split(","):
            assert (root / name).is_file()


def test_secrets_saved_by_tgdrive_2_2_keep_their_session_secret(tmp_path):
    saved = tmp_path / "deployment-secrets.json"
    secret = "s" * 48
    saved.write_text(
        json.dumps({"SESSION_SECRET": secret, "MONGODB_BACKUP_KEY": "a" * 64})
    )
    saved.chmod(0o600)
    values = installation_secrets(tmp_path, {}, existing_drive=True)
    assert values == {"SESSION_SECRET": secret}
