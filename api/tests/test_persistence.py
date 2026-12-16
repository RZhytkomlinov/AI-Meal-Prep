"""Graph persistence is built on the shared Cosmos client."""

from types import SimpleNamespace

from langgraph.store.memory import InMemoryStore

from agent import persistence


class FakeDatabase:
    def __init__(self):
        self.created = {}

    async def create_container_if_not_exists(self, id, partition_key):
        self.created[id] = partition_key["paths"]
        return object()


class FakeCosmosClient:
    def __init__(self):
        self.database = FakeDatabase()

    async def create_database_if_not_exists(self, name):
        return self.database


class FakeStore:
    def __init__(self, conn, *, database_name, container_name):
        self.conn = conn
        self.ready = False

    async def setup(self):
        self.ready = True


class BrokenStore(FakeStore):
    async def setup(self):
        raise PermissionError("cannot create container")


async def test_persistence_uses_the_shared_client(settings, monkeypatch):
    monkeypatch.setattr(persistence, "CosmosDBSaver", lambda container: "saver")
    monkeypatch.setattr(persistence, "AsyncCosmosDBStore", FakeStore)
    client = FakeCosmosClient()

    built = await persistence.create_persistence(settings, SimpleNamespace(cosmos_client=client))

    assert built.durable
    assert isinstance(built.store, FakeStore)
    assert built.store.conn is client
    assert built.store.ready
    assert client.database.created == {"checkpoints": ["/partition_key"]}


async def test_no_cosmos_client_means_in_memory(settings):
    built = await persistence.create_persistence(settings, SimpleNamespace(cosmos_client=None))

    assert not built.durable


async def test_store_falls_back_to_memory_when_setup_fails(settings, monkeypatch):
    monkeypatch.setattr(persistence, "AsyncCosmosDBStore", BrokenStore)

    store = await persistence._create_store(settings, FakeCosmosClient())

    assert isinstance(store, InMemoryStore)
