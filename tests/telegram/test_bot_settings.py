import asyncio
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tests.support.app_fixtures import FakeRuntime, login, make_settings
from tests.support.mongo_fixtures import new_store, register_test_backend
from tests.telegram.test_bot_mode import (
    FakeBotClient,
    FakeMessage,
    run_bot_import,
    settings,
)
from tgdrive.settings.bot_settings import (
    DEFAULT_FOLDER_NAME,
    SETTINGS_LOCATION,
    AllowedUser,
    BotSettings,
    BotUploadChange,
    BotUploadPreferences,
    get_bot_settings,
)
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.telegram.bot_mode import BotMode
from tgdrive.telegram.clients import Client
from tgdrive.web.app import create_app


@pytest.fixture
def bot_setup(tmp_path, monkeypatch):
    configured = settings(tmp_path)
    store = new_store(tmp_path / "drive")
    backend = register_test_backend(monkeypatch, configured)
    runtime = SimpleNamespace(store=store, mongo=backend)
    service = get_bot_settings(configured, runtime)
    # These tests exercise Telegram-side copy/folder behavior explicitly.
    service.value = BotUploadPreferences(encrypt=False)
    service._loaded = True
    mode = BotMode(
        client=cast(Client, FakeBotClient()),
        settings=configured,
        store=store,
        folder_settings=service,
    )
    try:
        yield service, mode, store
    finally:
        mode.close()
        store.close()


def file_message(user_id=1, identity=100):
    return FakeMessage(
        user_id,
        copied=SimpleNamespace(
            id=identity,
            document=SimpleNamespace(file_name="forwarded.txt", file_size=3),
        ),
    )


async def test_forwarding_creates_dedicated_default_once_for_all_admins(bot_setup):
    service, bot, store = bot_setup
    snapshot = await service.snapshot()
    assert snapshot["folder_path"] is None and snapshot["available"]
    assert snapshot["folder_label"] == "My Files / TGDriveBotModeFiles"
    assert store.list_directory("/") == {}  # Viewing settings is read-only.
    await asyncio.gather(
        *(
            run_bot_import(bot, file_message(user_id, identity=100 + user_id))
            for user_id in (1, 2)
        )
    )
    folders = list(store.list_directory("/").values())
    assert len(folders) == 1 and folders[0]["name"] == DEFAULT_FOLDER_NAME
    path = f"/{folders[0]['id']}"
    assert len(store.list_directory(path)) == 2
    assert (await service.snapshot())["folder_path"] == path
    restarted = BotSettings(service.settings, service.runtime)
    assert (await restarted.snapshot())["folder_path"] == path


async def test_folder_names_are_found_without_reading_folder_contents(
    bot_setup, monkeypatch
):
    service, _, store = bot_setup
    outer = store.create_folder("/", "Inbox")
    inner = store.create_folder("/" + outer["id"], "Phone")
    default = store.create_folder("/", DEFAULT_FOLDER_NAME.upper())

    def refuse(*_args, **_kwargs):
        raise AssertionError("A folder label must not load whole folders")

    monkeypatch.setattr(store, "get_directory", refuse)
    monkeypatch.setattr(store, "list_directory", refuse)
    # Without a chosen folder, the default is found whatever its letter case is.
    snapshot = await service.snapshot()
    assert snapshot["resolved_path"] == "/" + default["id"]
    path = f"/{outer['id']}/{inner['id']}"
    saved = await service.save(BotUploadPreferences(folder_path=path))
    assert saved["available"] and saved["folder_label"] == "My Files / Inbox / Phone"
    assert await service.destination() == (path, "My Files / Inbox / Phone")

    store.set_trashed(path, True)
    assert (await service.snapshot())["available"] is False
    with pytest.raises(SettingsProblem, match="moved or deleted"):
        await service.destination()
    stored = store.add_file("/" + outer["id"], "note.txt", 123, 4)
    with pytest.raises(SettingsProblem, match="Choose an existing folder"):
        await service.save(BotUploadPreferences(folder_path="/" + stored["id"]))


async def test_website_change_applies_to_next_import_without_restart(bot_setup):
    service, bot, store = bot_setup
    folder = store.create_folder("/", "Incoming")
    path = f"/{folder['id']}"
    await service.save(
        BotUploadPreferences(folder_path=path, site_url="https://drive.example")
    )
    message = file_message()
    record = await run_bot_import(bot, message)
    assert len(store.list_directory(path)) == 1
    assert record.context["bot_folder_label"] == "My Files / Incoming"
    link_message = FakeMessage(2, text="/set_folder")
    await bot._set_folder(bot.client, link_message)
    text, buttons = link_message.replies[-1]
    assert "Upload folder" in text
    assert buttons is not None
    assert buttons[0][0].type.url == "https://drive.example" + SETTINGS_LOCATION
    await service.save(BotUploadPreferences(folder_path="/"))
    message = file_message(2, identity=102)
    assert (await service.snapshot())[
        "settings_url"
    ] == "https://drive.example" + SETTINGS_LOCATION
    await run_bot_import(bot, message)
    assert any(item["type"] == "file" for item in store.list_directory("/").values())


async def test_missing_destination_blocks_import_and_save_rejects_files_and_trash(
    bot_setup,
):
    service, bot, store = bot_setup
    folder = store.create_folder("/", "Inbox")
    path = f"/{folder['id']}"
    await service.save(BotUploadPreferences(folder_path=path))
    store.set_trashed(path, True)
    message = file_message()
    await run_bot_import(bot, message)
    assert "/set_folder" in message.replies[-1][0]
    assert store.list_directory("/") == {}
    assert not bot.client.deleted
    assert not (await service.snapshot())["available"]
    file = store.add_file("/", "not-a-folder", 888, 1)
    for invalid in (path, f"/{file['id']}", "/missing"):
        with pytest.raises(SettingsProblem):
            await service.save(BotUploadPreferences(folder_path=invalid))
    assert service.value.folder_path == path


async def test_default_reuses_existing_folder_and_reset_restores_default(bot_setup):
    service, _, store = bot_setup
    folder = store.create_folder("/", DEFAULT_FOLDER_NAME)
    custom = store.create_folder("/", "Custom")
    await service.save(BotUploadPreferences(folder_path=f"/{custom['id']}"))
    await service.save(BotUploadPreferences(folder_path=None))
    assert (await service.destination())[0] == f"/{folder['id']}"
    store.rename(f"/{folder['id']}", "Renamed inbox")
    assert (await service.destination())[1] == "My Files / Renamed inbox"
    assert len(store.list_directory("/")) == 2


async def test_folder_change_during_copy_keeps_inflight_file_in_its_original_folder(
    bot_setup,
):
    service, bot, store = bot_setup
    first = store.create_folder("/", "First")
    second = store.create_folder("/", "Second")
    first_path, second_path = f"/{first['id']}", f"/{second['id']}"
    await service.save(BotUploadPreferences(folder_path=first_path))
    message = file_message()
    entered, resume = asyncio.Event(), asyncio.Event()

    async def copy(*args, **kwargs):
        entered.set()
        await resume.wait()
        return message.copied

    message.copy = copy
    task = asyncio.create_task(run_bot_import(bot, message))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await service.save(BotUploadPreferences(folder_path=second_path))
        resume.set()
        await task
        assert len(store.list_directory(first_path)) == 1
        assert store.list_directory(second_path) == {}
        await run_bot_import(bot, file_message(2, identity=120))
        assert len(store.list_directory(second_path)) == 1
    finally:
        resume.set()
        await task


async def test_blocked_upload_does_not_create_default_folder(bot_setup):
    _, bot, store = bot_setup

    def block():
        raise SettingsProblem("Drive protection needs attention")

    bot.before_write = block
    await run_bot_import(bot, file_message())
    assert not store.list_directory("/")


async def test_failed_write_does_not_apply_new_folder(bot_setup, monkeypatch):
    service, _, _ = bot_setup
    await service.save(BotUploadPreferences(folder_path="/"))

    def fail(value):
        raise OSError("synthetic write failure")

    monkeypatch.setattr(service, "_write", fail)
    with pytest.raises(SettingsProblem):
        await service.save(BotUploadPreferences(folder_path=None))
    assert service.value.folder_path == "/"
    assert (await BotSettings(service.settings, service.runtime).snapshot())[
        "folder_path"
    ] == "/"


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "https://user:secret@example.com",
        "https://example.com/?auth=secret",
        "https://example.com/#share",
        "not a url",
    ],
)
def test_settings_links_reject_credentials_tokens_and_non_web_urls(url):
    with pytest.raises(ValidationError):
        BotUploadPreferences(site_url=url)


async def test_configured_public_url_takes_precedence_over_a_local_browser_address(
    bot_setup,
):
    service, _, _ = bot_setup
    service.settings.public_url = "https://public.example"
    await service.save(
        BotUploadPreferences(folder_path="/", site_url="http://localhost:8000")
    )
    assert (await service.snapshot())[
        "settings_url"
    ] == "https://public.example" + SETTINGS_LOCATION


async def test_mongodb_preferences_survive_service_restart(bot_setup):
    service, _, store = bot_setup

    class Collection:
        document = None

        def find_one(self, query):
            assert query == {"_id": "bot-preferences"}
            return self.document

        def replace_one(self, query, document, **kwargs):
            self.document = document

    collection = Collection()
    backend = SimpleNamespace(db=SimpleNamespace(settings=collection))
    backend.write = lambda target, method, *args, **kwargs: getattr(target, method)(
        *args, **kwargs
    )
    runtime = SimpleNamespace(store=store, mongo=backend)
    service = BotSettings(service.settings, runtime)
    await service.save(
        BotUploadPreferences(folder_path="/", site_url="https://drive.example")
    )
    assert (await BotSettings(service.settings, runtime).snapshot())[
        "settings_url"
    ] == "https://drive.example" + SETTINGS_LOCATION


def test_bot_settings_owner_api_validates_and_persists(tmp_path, monkeypatch):
    configured = make_settings(tmp_path)
    store = new_store(tmp_path / "drive")
    runtime = FakeRuntime(store)
    register_test_backend(monkeypatch, configured, runtime.mongo)
    app = create_app(configured, runtime=runtime)
    try:
        with TestClient(app, base_url="https://testserver") as client:
            url = "/api/v1/settings/bot-mode"
            assert client.get(url).status_code == 401
            assert client.patch(url, json={"folder_path": "/"}).status_code == 401
            login(client)
            response = client.get(url)
            assert response.headers["Cache-Control"] == "no-store"
            assert response.json()["folder_label"].endswith(DEFAULT_FOLDER_NAME)
            assert store.list_directory("/") == {}
            for value in (True, 123, "/../escape"):
                assert client.patch(url, json={"folder_path": value}).status_code == 422
            assert (
                client.patch(url, json={"folder_path": "/missing"}).status_code == 409
            )
            response = client.patch(
                url, json={"folder_path": "/", "site_url": "https://testserver"}
            )
            assert response.status_code == 200
            assert response.json()["folder_label"] == "My Files"
            assert (
                client.get(url).json()["settings_url"]
                == "https://testserver" + SETTINGS_LOCATION
            )
    finally:
        runtime.transfers.registry.close()
        store.close()


@pytest.mark.parametrize("operation", ["save", "destination", "create_folder"])
async def test_cancelled_bot_mutation_keeps_lock_until_following_save_is_safe(
    bot_setup, monkeypatch, operation
):
    import threading

    service, _bot, store = bot_setup
    first_folder = store.create_folder("/", "First")
    last_folder = store.create_folder("/", "Last")
    first_path, last_path = "/" + first_folder["id"], "/" + last_folder["id"]
    await service.snapshot()
    entered, release, finished = (threading.Event() for _ in range(3))
    original_write, original_create = service._write, store.create_folder

    def held(*args):
        entered.set()
        assert release.wait(5), "Bot settings worker was not released"
        try:
            return (
                original_create if operation == "create_folder" else original_write
            )(*args)
        finally:
            finished.set()

    if operation == "create_folder":
        monkeypatch.setattr(store, "create_folder", held)
    else:

        def write(value):
            if value.folder_path != last_path:
                return held(value)
            return original_write(value)

        monkeypatch.setattr(service, "_write", write)
    first = asyncio.create_task(
        service.save(BotUploadPreferences(folder_path=first_path))
        if operation == "save"
        else service.destination()
    )
    following = None
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        first.cancel()
        await asyncio.sleep(0)
        first.cancel()
        await asyncio.sleep(0)
        following = asyncio.create_task(
            service.save(BotUploadPreferences(folder_path=last_path))
        )
        await asyncio.sleep(0)
        assert not first.done() and not following.done()
        assert service._lock.locked()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        await following
        saved = service.runtime.mongo.db.settings.find_one({"_id": "bot-preferences"})
        assert saved is not None
        assert (
            saved["document"]["folder_path"] == service.value.folder_path == last_path
        )
    finally:
        release.set()
        await asyncio.gather(
            first, *([following] if following else []), return_exceptions=True
        )
        assert await asyncio.to_thread(finished.wait, 2)


async def test_bot_destination_validation_stays_cancellable_before_commit(
    bot_setup, monkeypatch
):
    import threading

    service, _bot, store = bot_setup
    folder = store.create_folder("/", "Selected")
    await service.snapshot()
    entered, release, finished = (threading.Event() for _ in range(3))
    original = store.upload_destination

    def read(path):
        entered.set()
        assert release.wait(5)
        try:
            return original(path)
        finally:
            finished.set()

    monkeypatch.setattr(store, "upload_destination", read)
    task = asyncio.create_task(
        service.save(BotUploadPreferences(folder_path="/" + folder["id"]))
    )
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        assert task.done()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not service._lock.locked()
        assert (
            service.runtime.mongo.db.settings.find_one({"_id": "bot-preferences"})
            is None
        )
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        assert await asyncio.to_thread(finished.wait, 2)


def saved_document(service):
    row = service.runtime.mongo.db.settings.find_one({"_id": "bot-preferences"})
    # An earlier version refuses fields it does not know inside "document".
    assert set(row["document"]) == {"folder_path", "site_url", "encrypt"}
    return row


async def test_environment_users_apply_until_the_list_is_first_saved(bot_setup):
    service, bot, _ = bot_setup
    assert bot.allows(1) and bot.allows(2) and not bot.allows(3)
    # Saving something else, or pinning the default folder, is not saving the list.
    await service.save(BotUploadChange(encrypt=True))
    await service.destination()
    assert "allowed_users" not in saved_document(service)
    service.settings.telegram_admin_ids_csv = "3"
    assert bot.allows(3) and not bot.allows(1)
    assert (await service.snapshot())["allowed_users_saved"] is False

    service.settings.telegram_admin_ids_csv = "1,2"
    value = await service.set_allowed_user(AllowedUser(id=3, name="  Mira "))
    assert value["allowed_users"] == [
        {"name": None, "id": 1},
        {"name": None, "id": 2},
        {"name": "Mira", "id": 3},
    ]
    assert value["allowed_users_saved"] is True

    # A later environment edit is neither used nor merged, even after a restart.
    service.settings.telegram_admin_ids_csv = "1,2,9"
    restarted = BotSettings(service.settings, service.runtime)
    await restarted.load()
    assert [row.id for row in restarted.allowed_users] == [1, 2, 3]
    for identity in (1, 2, 3):
        await restarted.remove_allowed_user(identity)
    restarted = BotSettings(service.settings, service.runtime)
    await restarted.load()
    assert restarted.allowed_users == [] and not restarted.allows(1)


async def test_user_changes_apply_to_the_next_message(bot_setup):
    service, bot, _ = bot_setup
    stranger = FakeMessage(77)
    await bot._unauthorized(bot.client, stranger)
    reply = stranger.replies[-1][0]
    assert "77" in reply and "Settings → Bot imports" in reply
    await service.set_allowed_user(AllowedUser(id=77))
    assert bot.allows(77)
    await service.set_allowed_user(AllowedUser(id=77, name="Second phone"))
    assert [row.name for row in service.allowed_users if row.id == 77] == [
        "Second phone"
    ]
    await service.remove_allowed_user(77)
    assert not bot.allows(77)
    removed = FakeMessage(77)
    await bot._unauthorized(bot.client, removed)
    assert "77" in removed.replies[-1][0]


async def test_user_list_stays_unchanged_when_it_cannot_be_saved(
    bot_setup, monkeypatch
):
    service, bot, _ = bot_setup

    def fail(_value):
        raise OSError("synthetic write failure")

    monkeypatch.setattr(service, "_write", fail)
    with pytest.raises(SettingsProblem):
        await service.remove_allowed_user(1)
    with pytest.raises(SettingsProblem):
        await service.set_allowed_user(AllowedUser(id=3))
    assert bot.allows(1) and not bot.allows(3)


async def test_long_environment_list_stays_readable_after_a_removal(bot_setup):
    service, _, _ = bot_setup
    service.settings.telegram_admin_ids_csv = ",".join(map(str, range(1, 503)))
    await service.remove_allowed_user(1)
    restarted = BotSettings(service.settings, service.runtime)
    await restarted.load()
    assert len(restarted.allowed_users) == 501 and not restarted.allows(1)
    with pytest.raises(SettingsProblem, match="up to 500"):
        await restarted.set_allowed_user(AllowedUser(id=1))


async def test_changing_one_setting_keeps_the_others(bot_setup):
    service, _, store = bot_setup
    folder = store.create_folder("/", "Inbox")
    path = f"/{folder['id']}"
    await service.save(BotUploadChange(folder_path=path, encrypt=True))
    await service.set_allowed_user(AllowedUser(id=5))
    await service.save(BotUploadChange(avoid_temporary_copies=True))
    value = await service.snapshot()
    assert value["folder_path"] == path and value["encrypt"] is True
    assert value["avoid_temporary_copies"] is True
    assert [row["id"] for row in value["allowed_users"]] == [1, 2, 5]


async def test_settings_saved_by_earlier_versions_still_load(bot_setup):
    service, _, _ = bot_setup
    service.runtime.mongo.db.settings.insert_one(
        {
            "_id": "bot-preferences",
            "document": {
                "folder_path": "/",
                "site_url": "https://drive.example",
                "encrypt": False,
            },
        }
    )
    loaded = BotSettings(service.settings, service.runtime)
    value = await loaded.snapshot()
    assert value["encrypt"] is False and value["avoid_temporary_copies"] is False
    assert value["allowed_users_saved"] is False
    assert [row["id"] for row in value["allowed_users"]] == [1, 2]


def test_allowed_user_api_validates_and_applies_each_change(tmp_path, monkeypatch):
    configured = make_settings(tmp_path)
    store = new_store(tmp_path / "drive")
    runtime = FakeRuntime(store)
    register_test_backend(monkeypatch, configured, runtime.mongo)
    app = create_app(configured, runtime=runtime)
    root = "/api/v1/settings/bot-mode"
    try:
        with TestClient(app, base_url="https://testserver") as client:
            assert client.put(f"{root}/allowed-users/7", json={}).status_code == 401
            assert client.delete(f"{root}/allowed-users/7").status_code == 401
            login(client)
            value = client.get(root).json()
            assert value["allowed_users"] == []
            assert value["allowed_users_saved"] is False
            for identity in ("0", "-100123", "@name", "1.5", str(2**52)):
                response = client.put(f"{root}/allowed-users/{identity}", json={})
                assert response.status_code == 422, identity
            for body in ({"name": "x" * 65}, {"name": "a\nb"}, {"id": 8}):
                response = client.put(f"{root}/allowed-users/7", json=body)
                assert response.status_code == 422, body
            # The list changes only through its own route.
            response = client.patch(root, json={"allowed_users": [{"id": 7}]})
            assert response.status_code == 422
            assert client.get(root).json()["allowed_users_saved"] is False

            response = client.put(f"{root}/allowed-users/7", json={"name": "Asha"})
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert response.json()["allowed_users"] == [{"name": "Asha", "id": 7}]
            assert client.put(f"{root}/allowed-users/8", json={}).status_code == 200
            for _repeat in range(2):
                response = client.delete(f"{root}/allowed-users/7")
                assert response.status_code == 200
                assert [row["id"] for row in response.json()["allowed_users"]] == [8]
            # Renaming from an outdated tab must not restore someone removed.
            response = client.patch(f"{root}/allowed-users/7", json={"name": "Asha"})
            assert response.status_code == 404
            assert [row["id"] for row in client.get(root).json()["allowed_users"]] == [
                8
            ]
            response = client.patch(f"{root}/allowed-users/8", json={"name": "Mira"})
            assert response.json()["allowed_users"] == [{"name": "Mira", "id": 8}]
    finally:
        runtime.transfers.registry.close()
        store.close()
