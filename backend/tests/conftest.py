"""S1 test harness.

Tests drive the HTTP API through a test client against a real PostgreSQL 16 started
with Testcontainers (once per test session). Fixtures:

- ``anonymous_client``: a test client with no session.
- ``signed_in_client``: a test client signed in as ``signed_in_user`` (a regular
  user) through the API; it sends the CSRF token on every request.
- ``admin_client``: the same, signed in as ``admin_user`` (an admin).
- ``create_user``: creates a user (default: a regular user) and returns its
  credentials; sign in with ``tests.helpers.sign_in``.
- ``clock``: the app's clock, a ``FakeClock`` the test moves with ``advance``.
- ``outbox``: captures every email the app sends (``outbox.messages``); it stands in
  for the SMTP server, so emails reach it once SMTP settings are saved (without
  them, links are kept for admins). ``outbox.fail_with(reason)`` makes sends fail.
- ``jobs``: the job runner; in tests background work always runs inline.
- ``fake_llm``: the scripted fake LLM provider behind every registered provider.
- ``fresh_database_url``: an empty, unmigrated database for tests that need one.
- ``real_password_hashing``: argon2 at the production parameters; every other test
  hashes passwords with cheap parameters (the same argon2id format, just faster).
- ``roles``: a client per permission-matrix role (anonymous, non-member user,
  viewer, editor, owner, non-member admin) on one Workspace; see ``tests/roles.py``.

The container starts lazily, so tests that need no database don't pay for it. The test
database is migrated once per session; test apps skip migrating on startup (tests of
migrations or startup use ``fresh_database_url`` and turn it back on).
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer

from dawam.app import Services, create_app
from dawam.modules.auth import AuthService, SystemRole
from dawam.modules.auth import service as auth_service_module
from dawam.modules.jobs import InlineJobRunner
from dawam.modules.llm import FakeAdapter, role_service
from dawam.modules.workspaces import WorkspaceService
from dawam.platform.clock import FakeClock
from dawam.platform.config import Settings
from dawam.platform.csrf import CSRF_HEADER
from dawam.platform.db import Base
from dawam.platform.email import InMemoryOutbox
from dawam.platform.migrations import upgrade_to_head
from tests.docker_pulls import retry_image_pulls
from tests.helpers import csrf_token, sign_in
from tests.no_real_model import _no_real_model_calls  # noqa: F401  (autouse guard)
from tests.roles import RoleClients
from tests.sample_source import sample_source  # noqa: F401  (fixture for every test)
from tests.sample_source.oracle import oracle_source  # noqa: F401  (fixture for `oracle` tests)
from tests.sample_source.sqlserver import (  # noqa: F401  (fixtures; the container starts on use)
    sample_source_sqlserver,
    sqlserver,
)

POSTGRES_IMAGE = "pgvector/pgvector:pg16"
POSTGRES_COMMAND = "postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off"
"""The test database is thrown away, so it skips flushing to disk: where disk flushes are
slow (Docker Desktop), the TRUNCATE after every test is then about 15x faster."""
TEST_ENCRYPTION_KEY = secrets.token_bytes(32)
"""A fresh encryption key per test run; tests never need a real one."""
CHEAP_PASSWORD_HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
"""argon2id with the smallest parameters: a hash and a check take microseconds instead of
the ~50 ms (64 MiB) of the production defaults, which every user created and every
sign-in pays. The hash format and verification stay real."""


def pytest_configure(config: pytest.Config) -> None:
    retry_image_pulls()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--shard",
        default=None,
        metavar="K/N",
        help="run only shard K of N (1-based): every Nth test, so CI can split the suite",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    shard = config.getoption("--shard")
    if shard is None:
        return
    k, n = (int(part) for part in shard.split("/"))
    if not 1 <= k <= n:
        raise pytest.UsageError(f"--shard {shard}: K must be between 1 and N")
    # Round-robin, not contiguous blocks: a slow file (the permission matrix) is spread
    # over every shard instead of landing on one.
    selected = items[k - 1 :: n]
    kept = set(selected)
    config.hook.pytest_deselected(items=[item for item in items if item not in kept])
    items[:] = selected


@pytest.fixture(scope="session")
def postgres() -> Iterator[PostgresContainer]:
    with PostgresContainer(POSTGRES_IMAGE, driver="psycopg").with_command(
        POSTGRES_COMMAND
    ) as container:
        yield container


@pytest.fixture(scope="session")
def database_url(postgres: PostgresContainer) -> str:
    return postgres.get_connection_url()


@pytest.fixture(scope="session")
def migrated_database_url(database_url: str) -> str:
    """The test database, migrated to head once for the whole session."""
    engine = sa.create_engine(database_url)
    try:
        upgrade_to_head(engine)
    finally:
        engine.dispose()
    return database_url


@pytest.fixture(scope="session", autouse=True)
def _cheap_password_hashing() -> Iterator[None]:
    """Hash passwords with ``CHEAP_PASSWORD_HASHER`` in every test (see
    ``real_password_hashing`` for the production parameters)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(auth_service_module, "_hasher", CHEAP_PASSWORD_HASHER)
        patch.setattr(auth_service_module, "_DUMMY_HASH", CHEAP_PASSWORD_HASHER.hash("dummy"))
        yield


@pytest.fixture
def real_password_hashing(monkeypatch: pytest.MonkeyPatch) -> PasswordHasher:
    """The auth module's production password hasher, for this test only."""
    hasher = PasswordHasher()
    monkeypatch.setattr(auth_service_module, "_hasher", hasher)
    monkeypatch.setattr(auth_service_module, "_DUMMY_HASH", hasher.hash("dummy"))
    return hasher


@pytest.fixture
def fresh_database_url(database_url: str) -> Iterator[str]:
    """An empty database in the test PostgreSQL server, dropped afterwards."""
    name = f"fresh_{uuid.uuid4().hex[:12]}"
    admin = sa.create_engine(database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    try:
        yield sa.make_url(database_url).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def settings(migrated_database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=migrated_database_url,
        run_migrations_on_startup=False,  # migrated once per session (migrated_database_url)
        storage_path=str(tmp_path / "files"),
        encryption_key=TEST_ENCRYPTION_KEY,  # type: ignore[arg-type]
        document_parser="basic",  # the Docling engine is never loaded in the default run
        document_ocr="off",
        score_debounce_seconds=0,  # a design change is scored before its request returns
    )


@pytest.fixture
def outbox() -> InMemoryOutbox:
    return InMemoryOutbox()


@pytest.fixture
def jobs() -> InlineJobRunner:
    return InlineJobRunner()


@pytest.fixture(autouse=True)
def _reset_ai_rate_limits() -> None:
    """The rate-limit counts are module state: start every test with none."""
    role_service._rate_counts.clear()
    role_service._rate_window[0] = 0


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(datetime(2026, 1, 5, 9, 0, tzinfo=UTC))


@pytest.fixture
def services(outbox: InMemoryOutbox, jobs: InlineJobRunner, clock: FakeClock) -> Services:
    return Services(email=outbox, jobs=jobs, clock=clock)


@pytest.fixture
def fake_llm(services: Services) -> FakeAdapter:
    """The scripted fake LLM provider every provider of the app uses: queue replies with
    ``fake_llm.script(Reply(...))``; ``fake_llm.calls`` records what was asked."""
    fake = FakeAdapter()
    services.llm_adapters = lambda kind, config: fake
    return fake


@pytest.fixture
def app(settings: Settings, services: Services) -> Iterator[FastAPI]:
    application = create_app(settings, services=services)
    yield application
    _reset_database(application.state.engine)


@pytest.fixture
def anonymous_client(app: FastAPI) -> Iterator[TestClient]:
    """A client with no session. Entering it runs startup (the database is already
    migrated, so startup skips migrating)."""
    with TestClient(app) as client:
        yield client


@dataclass(frozen=True)
class CreatedUser:
    id: uuid.UUID
    email: str
    password: str
    display_name: str


UserFactory = Callable[..., CreatedUser]


@pytest.fixture
def auth_service(app: FastAPI, anonymous_client: TestClient, clock: FakeClock) -> AuthService:
    """The auth module's service on the test app (startup has migrated the database)."""
    return AuthService(app.state.engine, app.state.settings, clock=clock)


@pytest.fixture
def create_user(auth_service: AuthService) -> UserFactory:
    """Create a user through the auth module's service."""
    service = auth_service

    def create(
        email: str = "grace@example.com",
        password: str = "correct horse battery",
        display_name: str = "Grace Hopper",
        system_role: SystemRole = "user",
    ) -> CreatedUser:
        user = service.create_user(
            email=email, password=password, display_name=display_name, system_role=system_role
        )
        return CreatedUser(
            id=user.id, email=user.email, password=password, display_name=display_name
        )

    return create


@pytest.fixture
def signed_in_user(create_user: UserFactory) -> CreatedUser:
    return create_user(
        email="ada@example.com", password="analytical engine", display_name="Ada Lovelace"
    )


@pytest.fixture
def signed_in_client(app: FastAPI, signed_in_user: CreatedUser) -> Iterator[TestClient]:
    """A client signed in as ``signed_in_user`` (a regular user) through the API.

    It carries the session cookie and sends the CSRF token on every request, as the
    frontend does. It is separate from ``anonymous_client``, so a test can use both.
    """
    with TestClient(app) as client:
        response = sign_in(client, signed_in_user.email, signed_in_user.password)
        assert response.status_code == 200, response.text
        client.headers[CSRF_HEADER] = csrf_token(client)
        yield client


@pytest.fixture
def roles(app: FastAPI, auth_service: AuthService, clock: FakeClock) -> Iterator[RoleClients]:
    """A client per permission-matrix role on one Workspace (see ``tests/roles.py``)."""
    with ExitStack() as stack:
        yield RoleClients(app, auth_service, WorkspaceService(app.state.engine, clock=clock), stack)


@pytest.fixture
def admin_user(create_user: UserFactory) -> CreatedUser:
    return create_user(
        email="root@example.com",
        password="administrator password",
        display_name="Root Admin",
        system_role="admin",
    )


@pytest.fixture
def admin_client(app: FastAPI, admin_user: CreatedUser) -> Iterator[TestClient]:
    """A client signed in as ``admin_user`` (an admin) through the API, sending the
    CSRF token on every request like ``signed_in_client``."""
    with TestClient(app) as client:
        response = sign_in(client, admin_user.email, admin_user.password)
        assert response.status_code == 200, response.text
        client.headers[CSRF_HEADER] = csrf_token(client)
        yield client


def _reset_database(engine: sa.Engine) -> None:
    """Empty every application table and restart every sequence between tests; the
    schema itself is kept.

    A test fills only a few of the ~90 tables, and TRUNCATE has a fixed cost per call
    (new files for each table it cascades to), so this asks which tables have rows and
    DELETEs only those, with foreign-key checks off for the transaction (every filled
    table is emptied, so none is left dangling), then restarts the sequences used.
    """
    tables = [table.name for table in Base.metadata.sorted_tables]
    with engine.begin() as conn:
        filled = conn.scalars(
            sa.text(
                " UNION ALL ".join(
                    f"SELECT '{name}' WHERE EXISTS (SELECT FROM {name})" for name in tables
                )
            )
        ).all()
        used_sequences = conn.scalars(
            sa.text(
                "SELECT s.oid::regclass::text FROM pg_class s"
                " JOIN pg_depend d ON d.objid = s.oid AND d.refclassid = 'pg_class'::regclass"
                " JOIN pg_class t ON t.oid = d.refobjid"
                " WHERE s.relkind = 'S' AND t.relname = ANY(:tables)"
                " AND t.relnamespace = current_schema()::regnamespace"
                # CASE, so the planner never asks a non-sequence for its last value
                " AND CASE WHEN s.relkind = 'S'"
                " THEN pg_sequence_last_value(s.oid) IS NOT NULL END"
            ),
            {"tables": tables},
        ).all()
        if filled:
            conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
            for name in filled:
                conn.execute(sa.text(f"DELETE FROM {name}"))
        for sequence in used_sequences:
            conn.execute(sa.text(f"ALTER SEQUENCE {sequence} RESTART"))
    engine.dispose()
