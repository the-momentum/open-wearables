# Backend Development Guide

This file extends the root AGENTS.md with backend-specific patterns.

## Tech Stack
- Python 3.14+
- FastAPI for API framework
- SQLAlchemy 2.0 for ORM
- PostgreSQL for database
- Alembic for migrations
- Celery + Redis for background jobs
- Ruff for linting/formatting

## Project Structure

```
app/
├── api/
│   └── routes/v1/       # API endpoints
├── models/              # SQLAlchemy models
├── schemas/             # Pydantic schemas
├── services/            # Business logic
│   └── providers/       # Wearable provider integrations
├── repositories/        # Data access layer
├── integrations/        # External services (Celery, Redis)
├── utils/               # Utilities and helpers
└── config.py            # Settings
migrations/              # Alembic migrations
scripts/                 # Utility scripts
```

## Common Patterns

### Creating New Endpoints

```python
# app/api/routes/v1/users.py
from uuid import UUID
from fastapi import APIRouter, status
from app.database import DbSession
from app.schemas.user import UserCreate, UserRead, UserUpdate
from app.services import ApiKeyDep, user_service

router = APIRouter()


@router.get("/users", response_model=list[UserRead])
def list_users(db: DbSession, _api_key: ApiKeyDep):
    """List all users."""
    return db.query(user_service.crud.model).all()


@router.post("/users", status_code=status.HTTP_201_CREATED, response_model=UserRead)
def create_user(payload: UserCreate, db: DbSession, _api_key: ApiKeyDep):
    """Create a new user."""
    return user_service.create(db, payload)
```

### Service Pattern

```python
# app/services/user_service.py
from app.database import DbSession
from app.models import User
from app.repositories.user_repository import UserRepository
from app.schemas import UserCreate, UserCreateInternal
from app.services.services import AppService


class UserService(AppService[UserRepository, User, UserCreateInternal, UserUpdateInternal]):
    def __init__(self, **kwargs):
        super().__init__(crud_model=UserRepository, model=User, **kwargs)

    def create(self, db_session: DbSession, creator: UserCreate) -> User:
        """Create user with server-generated id and created_at."""
        internal_creator = UserCreateInternal(**creator.model_dump())
        return super().create(db_session, internal_creator)


# Instantiate as singleton. Log with `logger = get_logger(__name__)` (see Logging below).
user_service = UserService()
```

### Repository Pattern

```python
# app/repositories/user_repository.py
from datetime import datetime
from sqlalchemy import func
from app.database import DbSession
from app.repositories.repositories import CrudRepository


class UserRepository(CrudRepository[User, UserCreateInternal, UserUpdateInternal]):
    def get_count_in_range(self, db: DbSession, start: datetime, end: datetime) -> int:
        return (
            db.query(func.count(self.model.id))
            .filter(self.model.created_at >= start, self.model.created_at < end)
            .scalar()
            or 0
        )
```

### Database Models

```python
# app/models/user.py
from uuid import UUID
from sqlalchemy.orm import Mapped, relationship
from app.database import BaseDbModel
from app.mappings import PrimaryKey, datetime_tz, str_100


class User(BaseDbModel):
    id: Mapped[PrimaryKey[UUID]]
    created_at: Mapped[datetime_tz]
    first_name: Mapped[str_100 | None]
    last_name: Mapped[str_100 | None]
```

### Pydantic Schemas

```python
# app/schemas/user.py
from datetime import datetime, timezone
from uuid import UUID, uuid4
from pydantic import BaseModel, ConfigDict, Field


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    created_at: datetime
    first_name: str | None = None


class UserCreate(BaseModel):
    first_name: str | None = Field(None, max_length=100)


class UserCreateInternal(UserCreate):
    id: UUID = Field(default_factory=uuid4)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
```

### Error Handling

**General rule:** Let exceptions propagate up to the global handlers in `app/main.py`.

Services and repositories raise domain errors from `app/utils/exceptions.py`, they also run in Celery tasks, which catch them by type:

| Error | Status |
|---|---|
| `InvalidInputError` (`InvalidCursorError`, `DatetimeParseError`, `UnsupportedProviderError`, `ProviderTokenUnavailableError`) | 400 |
| `AuthenticationError` (adds `WWW-Authenticate: Bearer`; `WebhookVerificationError` doesn't) | 401 |
| `PermissionDeniedError` | 403 |
| `NotFoundError` (`ResourceNotFoundError`, `ProviderNotConnectedError`) | 404 |
| `ConflictError` (`ReauthRequiredError`) | 409 |
| `IntegrityError`: unique violation / foreign key to a missing row | 409 / 400 |
| `UpstreamError` (`ProviderError`, `ProviderAuthRejectedError`) | 502, with its `detail` |
| `ServiceUnavailableError`; `ProviderRateLimitError` (a `ProviderError`, not a `ServiceUnavailableError`); `ConfigurationError` (`TokenDecryptionError`, `SecretKeyMismatchError`) | 503, with its `detail` |
| anything else, incl. other `IntegrityError`s and a bare `AppError` | 500 `INTERNAL_ERROR`, detail `Internal server error` |

Every error response is RFC 9457 Problem Details (`app/utils/problem.py`, `application/problem+json`): `{"title", "status", "detail", "code"}`, plus `errors` on a 422 from request validation, which lists every failure without the submitted values. `code` is part of the API contract (listed in `docs/api-reference/guides/error-handling.mdx`): an `AppError` takes it from its class, a status' base class (`NotFoundError` → `NOT_FOUND`) has the status' name, and an `HTTPException` gets that name from its status. Give a subclass its own `code` only where a client can act on the difference (`ProviderNotConnectedError`, `InvitationExpiredError`), and add it to the docs table.

Celery tasks don't retry a 4xx domain error, a `ConfigurationError` or an `IntegrityError` (webhook push does retry a duplicate: two pushes racing): the same input fails the same way on every attempt. A violation the client didn't cause (NOT NULL, CHECK) still fails the task, so it reaches Sentry.

**Provider integrations** raise these too, never `HTTPException`. `api_client` turns a failed call into `provider_error_from_response(...)`: a 429 that outlasts the backoff is a `ProviderRateLimitError` (503), a 401 after the token was refreshed (or with nothing to refresh it with) a `ProviderAuthRejectedError` (502: often an endpoint the user did not consent to, not proof the grant is dead), anything else (also no response at all) a `ProviderError` (502). A `ProviderError` keeps the provider's status in `upstream_status` and its answer in `upstream_body` - branch on those (a task's retry/drop decision, "no data" 404s), and never put the provider's answer into `detail`, which the client sees. The user's own connection state is a `ProviderConnectionError`, never a 401 (which would read as a bad API key) and never worth a retry: `ProviderNotConnectedError` (404), `ProviderTokenUnavailableError` (400) and `ReauthRequiredError` (409), raised only once the connection is revoked - a rejected refresh token, or a day of nothing but rejections. A provider's answer about the user's state (`is_provider_state_error`: 401, 403, 404, 409, 410, 412, 429, or a `ProviderRateLimitError` by type) is logged as a warning and stays out of Sentry. Everything else upstream is reported, grouped per provider and status by `before_send`: an outage (a 5xx, no response, a storage failure) breaks syncs for every user, and a request the provider rejected (`ProviderError.request_rejected`: any other 4xx) most likely means it changed its API. A missing or rejected setting (bucket, credentials) is a `ConfigurationError`: the client sees the 503 and its detail, it reaches Sentry, and tasks do not retry it. Every `AppError` has a stable `code`; sync history and webhooks report `error_code_of(exc)`: the provider's status (`http_404`) or that code in lower case (`reauth_required`).

```python
from app.utils.exceptions import ConflictError

# In services - use raise_404=True, or raise a domain error
user = user_service.get(db, user_id, raise_404=True)
if user_repository.get_by_email(db, email):
    raise ConflictError("User with this email already exists.")

# In routes - raise HTTPException directly
from fastapi import HTTPException, status

if not user:
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
```

A 500 is re-raised after the response is sent, so it keeps its traceback in the access log and reaches Sentry. A 4xx domain error or a provider's answer about the user's state passed as `exc_info` is logged as a warning and stays out of Sentry, like a 4xx `HTTPException`; any other `UpstreamError` is reported. Don't map a generic `ValueError`/`AttributeError` to a 4xx - raise `InvalidInputError` where the input is the client's fault.

On a unique violation `CrudRepository.create` (`@handle_duplicates`) returns the existing row as if it had just been created, instead of raising. Where a duplicate must be a 409, check it in the service before creating (see `UserService.create`).

**Handled exceptions in background tasks:**

When catching exceptions that are intentionally not propagated (e.g., to collect partial errors), log them at `error` with `exc_info=` so they are reported to Sentry:

```python
from app.utils.structured_logging import get_logger

logger = get_logger(__name__)

# DON'T - error never reaches Sentry
try:
    process_item(item)
except Exception as e:
    logger.error("Failed to process item", item_id=item.id, user_id=user_id, error=str(e))
    continue

# DO - error is logged (with its traceback) AND captured in Sentry
try:
    process_item(item)
except Exception as e:
    logger.error("Failed to process item", exc_info=e, item_id=item.id, user_id=user_id)
    continue
```

**What reaches Sentry:**
- ✅ `logger.error(..., exc_info=e)` - Celery tasks that return error responses instead of failing, batch processing that continues despite errors, multi-provider sync where one failure shouldn't stop others
- ✅ `alert=True` - always reported, also without an exception (`logger.error("S3 storage requested but no S3 bucket configured", alert=True)`), below `error` (`logger.warning(..., exc_info=e, alert=True)` - the line is a warning, the Sentry event an error, as for every captured exception) and whatever `LOG_LEVEL` is
- ❌ `logger.warning(..., exc_info=e)` - expected failures nobody needs to be alerted about (a provider rejecting a revoked token, a malformed optional field): the line keeps the traceback, Sentry gets nothing
- ❌ `logger.error(...)` without `exc_info` or `alert` - logged only
- An exception that is re-raised: log it without `exc_info`. Celery or the global handler reports it as unhandled; passing it here would report it first as handled, and deduplication drops the unhandled event.

4xx `HTTPException`s and `AppError`s passed as `exc_info` are logged as warnings and not captured, unless the line has `alert=True`; a warning that should alert on every other exception passes `alert=not is_client_error(e)`. Reporting does not follow `LOG_LEVEL`: an error with `exc_info` reaches Sentry even when `LOG_LEVEL=CRITICAL` keeps it out of the logs. App code reports to Sentry through the logger itself: Sentry's logging integration ignores the `app` loggers, so app lines never become breadcrumbs.

**Keep health data and PII out of Sentry:** for reported lines, the message and all attributes are sent to Sentry as event context. Put only identifiers and categories in them (`user_id`, `provider`, `data_type`, counts, error locations) - never measurements, raw payloads or records, names or emails. The same applies to messages of exceptions you raise, since they become Sentry events. `app/integrations/sentry.py` masks known PII keys, emails and pydantic `input_value`s, but it cannot recognise a heart rate under an arbitrary key or in prose.

### Logging

**Rule:** All app code logs through a logger from `get_logger(__name__)` (`app.utils.structured_logging`) - never through a `logging.getLogger(...)` logger. Logs are emitted as single-line JSON, making them queryable by attribute (`@user_id:...`, `@action:...`) in Railway, GCP, Vercel, etc.

```python
from app.utils.structured_logging import get_logger

logger = get_logger(__name__)

# DON'T - unstructured, not queryable by attribute
logger.warning(f"Failed to save {key} sample for user {user_id} at {recorded_at}: {e}")

# DO - structured, queryable
logger.warning(
    "Failed to save activity sample",
    provider=self.provider_name,
    action="save_activity_sample_failed",
    user_id=str(user_id),
    series=key,
    recorded_at=recorded_at,
    exc_info=e,
)
```

- Define `logger = get_logger(__name__)` once per module, below the imports. Scripts outside `app/` pass an explicit name (`get_logger("app.scripts.create_svix_db")`).
- Pass the message as a stable, human-readable string and put the variable parts in keyword arguments (don't f-string them into the message; ruff's `G00` rules enforce it). `provider=` is printed right after the message; every other keyword becomes an attribute of the line.
- Attributes cannot be named `timestamp`, `level` or `message` (the line's own fields).
- `trace_id` is injected automatically from context when not supplied; the logger name (shown with `LOG_FORMAT=text` and in log export) is the module name.
- Levels: `logger.debug/info/warning/error/critical`, or `logger.log(level, ...)` for a computed level. `debug` lines are dropped unless `LOG_LEVEL=DEBUG`.
- Output format follows `LOG_FORMAT` (`legacy` default, `json`, `text`) and `LOG_LEVEL` (see `app/utils/logging_setup.py`). The `app` logger has its own stdout handler and does not propagate to the root logger.
- Keep attribute values JSON-serializable. The test suite raises `TypeError` at the call site for a value that is not (also when `LOG_LEVEL` filters the call out); in production the line is printed with `str()` of that value.
- In tests, patch the module's logger (`mocker.patch("app.x.logger")`) and assert on `mock.error.call_args.kwargs`.

### Provider Strategy Pattern

See `docs/dev-guides/how-to-add-new-provider.mdx` for the full guide.

```python
# app/services/providers/garmin/strategy.py
class GarminStrategy(BaseProviderStrategy):
    @property
    def name(self) -> str:
        return "garmin"

    @property
    def api_base_url(self) -> str:
        return "https://apis.garmin.com"
```

When adding a capability to one provider, check whether other providers will need it. If so, define it on the relevant shared base (`BaseProviderStrategy`, `BaseOAuthTemplate`, `BaseWebhookService`, `BaseWorkoutsTemplate`, ...) following that base's existing convention for unsupported operations, and override it in the specific provider rather than implementing it in isolation.

## Database Migrations

Schema changes use Alembic:

```bash
make create_migration m="Add user table"  # Create
make migrate                               # Apply
make downgrade                             # Rollback
```

### Resolving migration conflicts

When you rebase and `main` gained a migration in the meantime, `alembic heads` shows two heads. Resolve it by moving **your** migration to the end of the chain. Never touch a migration that is already on `main`: databases that applied it treat everything inserted before it as already done and skip it silently.

1. Set `down_revision` of your migration to the head from `main`.
2. Rename your file so its date is later than the last migration on `main`. Keep the `rev` id. If your dev database already ran this migration, run `make downgrade` before re-pointing and `make migrate` after; otherwise the database keeps your revision as current and never applies the migration from `main`.
3. CI checks the chain and fails on a second head, on a changed `down_revision` in a migration already on `main`, and on a deleted or renamed migration.

### Data migrations

One-off data corrections, backfills, or clean-ups that can't be expressed as a
zero-downtime Alembic migration live in `scripts/data_migrations/`. Each must be
idempotent and support a `--dry-run` flag, and its **module docstring is the source
of truth** for the rationale (the problem it fixes, what it changes, and any details
such as conflict handling) — put it there, not in the docs.

A script whose idle run is expensive (it has to scan a large table to find there is nothing
to do) runs through `data_migration_service.run`, which records a clean run in the
`data_migration` table and skips the script afterwards. Cheap scripts stay unrecorded, so they
keep catching rows an old pod writes during a rolling deploy.

`data_type_coverage` holds the span of data we hold per user, provider and type, and only the
write paths widen it. A script that deletes series or event rows, or moves them to another
type, provider or user, must narrow the coverage of the keys it touched in the same
transaction (`DataTypeCoverageRepository` has the primitives).

See `docs/dev-guides/data-migrations.mdx` for how to run them and how they're wired
into startup.

## Code Style
- Line length: 120 characters
- Type hints required on all functions
- Imports sorted by isort
- All imports at module level — never inside functions or methods
- PEP 8 naming conventions
- Tests patch with `mocker.patch(...)` (fixture typed `mocker: MockerFixture`), not `@patch` decorators: a decorator stack hands mocks to the test by position, in reverse order

## Commands

```bash
cd backend

# Lint and format (run after changes)
uv run ruff check . --fix && uv run ruff format .

# Type check
uv run ty check .

# Run tests (in parallel via pytest-xdist; add -n0 for --pdb or breakpoint())
uv run pytest --cov=app
```

Use `uv add <package-name>` to add new dependencies (automatically updates pyproject.toml, lockfile, and venv).
Run `uv run ruff check . --fix && uv run ruff format .` after making changes.

### Provider test data

Use the Polyfactory factories in `tests/providers/factories.py` for synthetic provider data:

## Detailed Layer Rules

### Models Layer (`app/models/`)

Models define SQL table structure using SQLAlchemy. Each model represents one table.

**Required files:**
- `app/database.py` - Contains `BaseDbModel` class with `type_annotation_map`, custom Python to SQL type mappings
- `app/mappings.py` - Defines custom Python types with `Annotated` syntax, relationship types and foreign keys

**Model structure:**
```python
from sqlalchemy.orm import Mapped
from app.database import BaseDbModel
from app.mappings import PrimaryKey, Unique, datetime_tz, email, OneToMany, ManyToOne, FKUser


class User(BaseDbModel):
    id: Mapped[PrimaryKey[UUID]]
    email: Mapped[Unique[email]]
    created_at: Mapped[datetime_tz]
    workouts: Mapped[OneToMany["Workout"]]


class Workout(BaseDbModel):
    user_id: Mapped[FKUser]
    user: Mapped[ManyToOne["User"]]
```

**Custom types:**
- `PrimaryKey[T]`, `Unique[T]`, `UniqueIndex[T]`, `Indexed[T]` - Constraints with generic type
- `str_10`, `str_50`, `str_100`, `str_255` - String length limits
- `email`, `numeric_10_2`, `numeric_15_5`, `datetime_tz` - Specialized types
- `FKUser` - Pre-defined foreign key relationships
- `OneToMany[T]`, `ManyToOne[T]` - Relationship types

### Repositories Layer (`app/repositories/`)

Repositories handle **ONLY** database operations. Input/output must be SQLAlchemy models only (no Pydantic schemas).

**CRUD repository:**
```python
from app.repositories.repositories import CrudRepository


class UserRepository(CrudRepository[User, UserCreate, UserUpdate]):
    def __init__(self, model: type[User]):
        super().__init__(model)

    def get_by_email(self, db_session: DbSession, email: str) -> User | None:
        return db_session.query(self.model).filter(self.model.email == email).one_or_none()
```

**Flow:** database → SQLAlchemy model → repository → SQLAlchemy model → service

### Schemas Layer (`app/schemas/`)

Schemas define API data format through Pydantic models. Handle validation and serialization.

- Use **Pydantic 2+ syntax** exclusively
- Implement validation in schemas, not database models
- Set default values in schemas to avoid database-level defaults
- `response_model` automatically converts SQLAlchemy to Pydantic

### Services Layer (`app/services/`)

Services contain business logic. They **NEVER** perform database operations directly.

**Type annotations are mandatory for all parameters and return types.**

```python
from app.services.services import AppService


class UserService(AppService[UserRepository, User, UserCreate, UserUpdate]):
    def __init__(self, crud_model: type[UserRepository], model: type[User], **kwargs):
        super().__init__(crud_model, model, **kwargs)


# Mixin pattern for additional functionality
class ActivityMixin:
    def __init__(self, activity_repository: ActivityRepository = Depends(), **kwargs):
        self.activity_repository = activity_repository
        super().__init__(**kwargs)

    def is_user_active(self: "UserService", object_id: UUID) -> bool:
        return self.activity_repository.is_user_active(object_id)
```

**Error handling:** Raise domain errors from `app.utils.exceptions` and let them propagate (see Error Handling above)

**Flow:** repository → SQLAlchemy model → service → SQLAlchemy model → route

### Routes Layer (`app/api/routes/`)

**Directory structure:**
```
app/api/routes/
├── __init__.py          # Head router (imports all versions)
├── v1/                  # API version 1
│   ├── __init__.py      # Version router (includes all v1 routes)
│   └── example.py       # Specific routes
```

**Router hierarchy:**
1. Module routers - `router = APIRouter()` without prefixes or tags
2. Version router (`v1/__init__.py`) - Includes module routers with tags (singular + kebab-case), NO prefix
3. Head router (`routes/__init__.py`) - Includes version routers with version prefix from settings
4. Main router (`main.py`) - Includes head_router, NO prefix

**Route implementation:**
- Use `@router.method()` decorator with HTTP method and path
- Add `response_model` (Pydantic)
- Set `status_code` (fastapi.status) only when the success response is not 200: `HTTP_201_CREATED` for creates, `HTTP_202_ACCEPTED` for background work, `HTTP_204_NO_CONTENT` for deletes without a body. FastAPI defaults to 200, so never write `status_code=status.HTTP_200_OK`
- Define functions as `async` by default
- Use **kebab-case** for paths: `/heart-rate`, `/import-data`
- Keep route code minimal, delegate to services
- **Never call repositories directly from routes** - always go through a service layer
- **No trailing slashes:** Use `""` (empty string) instead of `"/"` for root routes on prefixed routers. A `"/"` path creates a trailing-slash canonical URL, causing FastAPI 307 redirects that break behind HTTPS reverse proxies.

**Flow:**
- Request: request → main.py → head_router → version_router → router → endpoint → service
- Response: service → response_model validation → router → version_router → head_router → main.py → client

## Verifying Changes

When asked or when you consider it appropriate, you can verify changes in several ways:

### API Testing
```bash
# Test endpoints with curl (app runs on localhost:8000)
curl -X GET http://localhost:8000/api/v1/endpoint
curl -X POST http://localhost:8000/api/v1/endpoint -H "Content-Type: application/json" -d '{"key": "value"}'
```

### Database Verification
```bash
# Connect to PostgreSQL
docker exec -it postgres__open-wearables psql -U open-wearables -d open-wearables

# Example queries
SELECT * FROM table_name LIMIT 5;
\dt  # list tables
```

### Logs
```bash
docker compose logs -f app          # API logs
docker compose logs -f celery-worker # Worker logs
```
