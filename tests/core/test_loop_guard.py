"""The guard that keeps database calls off the event loop."""

import asyncio

from tests.support import loop_guard
from tests.support.mongo_fixtures import FakeMongoBackend


def product_coroutine(collection):
    """Compile a coroutine that looks like a file of the product."""
    namespace: dict = {}
    source = """
import asyncio
async def on_the_loop(collection):
    collection.find_one({})
async def in_a_thread(collection):
    await asyncio.to_thread(collection.find_one, {})
"""
    exec(compile(source, loop_guard._PRODUCT + "example.py", "exec"), namespace)  # noqa: S102
    return namespace["on_the_loop"](collection), namespace["in_a_thread"](collection)


async def test_only_a_database_call_on_the_event_loop_is_reported():
    on_the_loop, in_a_thread = product_coroutine(FakeMongoBackend().db.nodes)
    await in_a_thread
    assert loop_guard.take() == []
    await on_the_loop
    assert loop_guard.take() == ["example.py:4 on_the_loop"]
    # A test itself may read the database directly.
    FakeMongoBackend().db.nodes.find_one({})
    await asyncio.sleep(0)
    assert loop_guard.take() == []
