import csv
import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gen2_postgres import TempPostgres, available
from gen2_registry import SIGNING_PEM, FakeRegistry
from sqlalchemy import create_engine, text

HERE = Path(__file__).parent
API_KEY, ADMIN_KEY = "test-key", "admin-key"
GEO_ROW = ("70203888013,Menena,ET080219,Mirab Abaya,ET0802,Gamo,ET08,South"
           " Ethiopian,ET08021918,ET080219,ET0802,ET08,ET080219\n")


@pytest.fixture(scope="session")
def database(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    if not available():
        pytest.skip("PostgreSQL binaries are not installed")
    server = TempPostgres()
    server.start()
    registry_url = server.url.rsplit("/", 1)[0] + "/registry"
    os.environ.update({
        "MAVUNO_GEN2_DATABASE_URL": server.url, "MAVUNO_GEN2_REGISTRY_DATABASE_URL": registry_url,
        "MAVUNO_GEN2_API_KEY": API_KEY, "MAVUNO_GEN2_ADMIN_API_KEY": ADMIN_KEY,
        "MAVUNO_GEN2_STAFF_API_URL": "http://staff", "MAVUNO_GEN2_TOKEN_URL": "http://staff/token",
        "MAVUNO_GEN2_SIGNING_KID": "k1",
        # on one line, as .env holds it
        "MAVUNO_GEN2_SIGNING_PRIVATE_KEY_PEM": SIGNING_PEM.replace("\n", "\\n"),
        "MAVUNO_GEN2_CLIENT_SECRET": "s", "MAVUNO_GEN2_MAX_ATTEMPTS": "3"})
    from mavuno_import_api.gen2 import db
    from mavuno_import_api.gen2.config import get_settings
    for cached in (get_settings, db.get_engine, db._session_maker):
        cached.cache_clear()
    try:
        with create_engine(server.url, isolation_level="AUTOCOMMIT").connect() as connection:
            connection.execute(text("CREATE DATABASE registry"))
        with create_engine(registry_url).begin() as connection:
            connection.exec_driver_sql((HERE / "fixtures/registry_schema.sql").read_text())
        from mavuno_import_api.gen2.crosswalk.loader import DATA, import_codes, import_geo
        db.ensure_schema()
        db.ensure_schema()  # every start runs it
        geo = tmp_path_factory.mktemp("geo") / "geo.csv"
        with (DATA / "crosswalk_geo.csv").open(encoding="utf-8", newline="") as handle:
            header = ",".join(next(csv.reader(handle)))
        geo.write_text(f"{header}\n{GEO_ROW}", encoding="utf-8")
        with db.session_scope() as session:
            import_codes(session, DATA / "crosswalk_codes.csv")
            import_geo(session, geo)
        yield registry_url
    finally:
        server.stop()


@pytest.fixture(autouse=True)
def clean_ledger(request: pytest.FixtureRequest) -> None:
    if "database" not in request.fixturenames:
        return
    from mavuno_import_api.gen2.db import session_scope
    with session_scope() as session:
        session.execute(text("TRUNCATE pula_gen2.event, pula_gen2.media, pula_gen2.submission, "
                             "pula_gen2.intake, pula_gen2.farmer_map RESTART IDENTITY CASCADE"))


@pytest.fixture
def api(database: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    from mavuno_import_api.gen2.api import routes_imports
    from mavuno_import_api.gen2.api.app import install
    # Tests drive the worker directly; nothing is sent to Redis.
    monkeypatch.setattr(routes_imports, "enqueue", lambda ids: None)
    app = FastAPI()
    install(app)
    with TestClient(app, headers={"X-Mavuno-Api-Key": API_KEY}) as client:
        yield client


@pytest.fixture
def registry(database: str) -> Iterator[FakeRegistry]:
    engine = create_engine(database)
    fake = FakeRegistry(engine)
    fake.seed()
    yield fake
    engine.dispose()


@pytest.fixture
def context(registry: FakeRegistry) -> Iterator[object]:
    from mavuno_import_api.gen2.config import get_settings
    from mavuno_import_api.gen2.registry.register import Register
    from mavuno_import_api.gen2.worker import make_context
    settings = get_settings().model_copy(update={
        "backoff_base_seconds": 0, "dispatch_interval_seconds": 0, "track_interval_seconds": 0})
    files = httpx.Client(transport=httpx.MockTransport(registry.files))
    staff = httpx.Client(transport=httpx.MockTransport(registry.handler))
    yield make_context(settings, files, staff, Register(registry.engine, settings))
    files.close()
    staff.close()
