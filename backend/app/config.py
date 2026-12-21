from __future__ import annotations

import os
import warnings
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from pydantic import AnyHttpUrl, Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.schemas.enums import ProviderName
from app.schemas.enums.data_granularity import DataGranularity
from app.utils.config_utils import (
    AccessLogLevel,
    EncryptedField,
    EnvironmentType,
    FernetDecryptorField,
    LogFormat,
    LogLevel,
    derive_secret,
    parse_duration,
)

# Public in .env.example and the docs, so an account still using it is open to anyone.
DEFAULT_ADMIN_PASSWORD = "your-secure-password"

# SECRET_KEY signs every JWT (HS256); the old .env.example default is shorter, so it fails too
MIN_SECRET_KEY_LENGTH = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).parent.parent / "config" / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        # A rejected SECRET_KEY must not end up in the container logs
        hide_input_in_errors=True,
        # default env_file solution search .env every time BaseSettings is instantiated
        # dotenv search .env when module is imported, without usecwd it starts from the file it was called
    )

    # CORE SETTINGS
    fernet_decryptor: FernetDecryptorField = Field(FernetDecryptorField("MASTER_KEY"))
    environment: EnvironmentType = EnvironmentType.LOCAL

    # API SETTINGS
    api_name: str = "Open Wearables API"
    api_port: int = 8000
    api_v1: str = "/api/v1"
    api_latest: str = api_v1
    paging_limit: int = 100
    cors_origins: list[AnyHttpUrl] = []
    cors_allow_all: bool = False

    # None → derived in derive_access_log_level (prod: errors only, else: all)
    access_log_level: AccessLogLevel | None = None
    # Include the 4xx response body the client received in the access log.
    log_error_response_body: bool = False
    log_error_response_body_max_bytes: int = 8192  # truncate a logged body
    log_error_response_body_max_per_minute: int = 60  # cap logged bodies/min

    # LOGGING SETTINGS
    # legacy: JSON from the app logger, plain text from other loggers (the output before
    # LOG_FORMAT existed). json: every line JSON. text: every line human-readable.
    log_format: LogFormat = LogFormat.LEGACY
    # None keeps the per-logger defaults (INFO for the app and the root logger).
    log_level: LogLevel | None = None
    # Export logs over OTLP/HTTP as well (needs the `otel` extra). Endpoint, headers and
    # resource come from the standard OTEL_* variables; OTEL_SDK_DISABLED=true also turns it off.
    otel_enabled: bool = False
    # Comma-separated attribute names, added to the built-in list, whose values are
    # replaced with "REDACTED" in exported logs. Matching ignores case.
    otel_export_redact_keys: str = ""

    # DATABASE SETTINGS
    db_host: str = "db"
    db_port: int = 5432
    db_name: str = "open-wearables"
    db_user: str = "open-wearables"
    db_password: SecretStr = SecretStr("open-wearables")

    # Sentry
    SENTRY_ENABLED: bool = False
    SENTRY_DSN: str | None = None
    SENTRY_SAMPLES_RATE: float = 0.5
    SENTRY_ENV: str | None = None
    SENTRY_SERVER_NAME: str | None = None
    # Sends request bodies, stack-frame locals, log breadcrumbs and unfiltered error text to
    # Sentry. These carry health data and PII - only for dev/staging or a Sentry you may store PHI in.
    SENTRY_SEND_SENSITIVE_DATA: bool = False
    GIT_SHA: str | None = None

    # AUTH SETTINGS
    # Empty by default so a missing key gets the length check's message instead of "Field required"
    secret_key: str = ""
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    developer_refresh_token_expire_days: int = 30
    token_lifetime: int = 3600
    login_max_failed_attempts: int = 10
    login_lockout_seconds: int = 900

    # VALIDATION SETTINGS
    min_password_length: int = 8

    # REDIS SETTINGS
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: SecretStr | None = None
    redis_username: str | None = None  # Redis 6.0+ ACL
    redis_ssl: bool = False  # True for TLS (e.g. ElastiCache transit_encryption_enabled)

    # ADMIN ACCOUNT SEED
    admin_email: str = "admin@admin.com"
    admin_password: SecretStr = SecretStr(DEFAULT_ADMIN_PASSWORD)

    # Time to live for sleep state in Redis
    redis_sleep_ttl_seconds: int = 24 * 3600  # 24 hours

    # Time between sleep phases to conclude end of sleep session
    sleep_end_gap_minutes: int = 120  # 2 hours
    # Time without uploads to conclude end of Apple Watch sleep session
    sleep_upload_quiet_minutes: int = 15

    # Share of a sleep or workout a better-ranked source's sessions must cover for per-session selection to drop it
    session_duplicate_overlap: float = Field(default=0.5, gt=0, le=1)

    # SYNC SETTINGS
    sync_interval_seconds: int = 3600  # Default: 1 hour (3600 seconds)
    sleep_sync_interval_seconds: int = 300  # Default: 5 minutes (300 seconds)
    # Re-fetch a trailing window on each *live* pull sync so late provider revisions
    # (e.g. Oura finalising a day's step count after we already moved past it) are
    # picked up. Disabled by default. Set via a compact duration string: "2d", "20h",
    # "90m", "1d12h". Capped per provider by max_historical_days.
    pull_sync_lookback: timedelta | None = None
    # Grace-period flag: auto-dispatch historical sync after OAuth connect (default: true).
    # Pre-0.4.2 behaviour. Set to false once your integration calls /sync/historical explicitly.
    # Will default to false in a future release.
    historical_sync_on_connect: bool = True

    # Per-request timeout for provider API calls (connect/read/write/pool alike).
    provider_request_timeout_seconds: float = Field(30.0, gt=0, le=300)

    # How long a linked-account pull lock survives without renewal. The holder renews it
    # four times per lease from a daemon thread, so the lock dies with the worker process.
    linked_sync_pull_lease_seconds: int = Field(120, ge=30, le=3600)

    # Whether to ingest per-second workout samples (speed, cadence, power, GPS, etc.) into
    # series_sample on workout webhook arrival, and the route/samples of mobile SDK workouts.
    # Significantly increases DB storage.
    # Per-provider granularity will be added via ProviderSetting in a future release.
    ingest_workout_samples: bool = False

    # Whether to store raw FIT files in S3 when received via provider APIs.
    # Independent of ingest_workout_samples (DB samples) and raw_payload_storage (JSON payloads).
    store_fit_files: bool = False

    # Default 24/7 data granularity (raw | hourly | daily) for providers that support it,
    # used when a provider has no explicit ProviderSetting.data_granularity.
    # DANGER: anything but raw halts Google Health 24/7 ingestion. Its rollUp operation is
    # disabled (#1577), so every metric it would have driven is skipped and each sync reports
    # the failure. Sleep and basal energy are unaffected. Leave this at raw.
    default_data_granularity: DataGranularity = DataGranularity.RAW

    # SCORE SETTINGS
    # Open Wearables no longer computes scores of its own; provider-reported scores are stored as before.
    # ow_scores_enabled does nothing in the core; it stays for extensions that still read it.
    ow_scores_enabled: bool = False
    score_backfill_days: int = 30  # How far back the extension's missing-score queries look

    # SYNC RUN TRACKING
    sync_run_tracking_enabled: bool = True
    # Persist live runs too. WARNING: space-consuming — one row per webhook and per SDK
    # batch, so hundreds a day for an active user. Historical runs are a handful, ever.
    persist_live_sync_runs: bool = False
    # Closed as stale once this long passes with no event. Covers the gap between events,
    # not the whole run: the sweep leaves anything still reporting in Redis alone.
    sync_run_stale_after_hours: int = Field(2, ge=1)
    sync_run_sweep_interval_seconds: int = Field(1800, ge=60)
    # A user's sync.completed events within this window reach extensions as one task.
    extension_event_debounce_seconds: int = Field(300, ge=0)
    extension_event_sweep_interval_seconds: int = Field(60, ge=10)

    # API SETTINGS
    api_base_url: str = "http://localhost:8000"

    # SUUNTO OAUTH SETTINGS
    suunto_client_id: str | None = None
    suunto_client_secret: SecretStr | None = None
    suunto_redirect_uri: str | None = None  # Deprecated: use API_BASE_URL
    suunto_subscription_key: SecretStr | None = None
    suunto_default_scope: str = ""
    suunto_webhook_secret: SecretStr | None = None
    # Derived from secret_key if not set — configure the same value in Suunto developer portal.

    # GARMIN OAUTH SETTINGS
    garmin_client_id: str | None = None
    garmin_client_secret: SecretStr | None = None
    garmin_redirect_uri: str | None = None  # Deprecated: use API_BASE_URL
    garmin_default_scope: str = ""  # Scope is managed at app creation in Garmin Developer Portal
    # TODO: default to False in a later release, then drop: tokenless webhook URLs stay open until then.
    garmin_accept_webhooks_without_token: bool = True

    # POLAR OAUTH SETTINGS
    polar_client_id: str | None = None
    polar_client_secret: SecretStr | None = None
    polar_redirect_uri: str | None = None  # Deprecated: use API_BASE_URL
    polar_default_scope: str = "accesslink.read_all"

    # WHOOP OAUTH SETTINGS
    whoop_client_id: str | None = None
    whoop_client_secret: SecretStr | None = None
    whoop_redirect_uri: str | None = None  # Deprecated: use API_BASE_URL
    whoop_default_scope: str = "offline read:cycles read:sleep read:recovery read:workout"

    # SENSORBIO OAUTH SETTINGS
    sensorbio_client_id: str | None = None
    sensorbio_client_secret: SecretStr | None = None
    # Sensor Bio OAuth currently has no granular scopes defined in the developer portal.
    # Leave empty so the authorize URL omits scope= (mirrors Garmin/Suunto).
    sensorbio_default_scope: str = ""

    # FITBIT OAUTH SETTINGS
    fitbit_client_id: str | None = None
    fitbit_client_secret: SecretStr | None = None
    fitbit_redirect_uri: str | None = None  # Deprecated: use API_BASE_URL
    fitbit_default_scope: str = "activity heartrate sleep profile"

    # OURA OAUTH SETTINGS
    oura_client_id: str | None = None
    oura_client_secret: SecretStr | None = None
    oura_redirect_uri: str | None = None  # Deprecated: use API_BASE_URL
    oura_default_scope: str = "personal daily heartrate workout session spo2 ring_configuration heart_health"
    oura_webhook_verification_token: SecretStr | None = None

    # STRAVA OAUTH SETTINGS
    strava_client_id: str | None = None
    strava_client_secret: SecretStr | None = None
    strava_redirect_uri: str | None = None  # Deprecated: use API_BASE_URL
    strava_default_scope: str = "activity:read_all,profile:read_all"
    strava_webhook_verify_token: SecretStr | None = None
    strava_webhook_signature_tolerance_seconds: int = Field(300, ge=0)
    # Strava API max is 200 activities per page
    strava_events_per_page: int = 200
    # Delayed stream re-fetch when the webhook beats stream processing; delay triples per attempt.
    strava_stream_retry_max_attempts: int = Field(3, ge=0)
    strava_stream_retry_base_delay_seconds: int = Field(300, gt=0)

    # ULTRAHUMAN OAUTH SETTINGS
    ultrahuman_client_id: str | None = None
    ultrahuman_client_secret: SecretStr | None = None
    ultrahuman_redirect_uri: str | None = None  # Deprecated: use API_BASE_URL
    ultrahuman_default_scope: str = "ring_data cgm_data profile"

    # GOOGLE OAUTH SETTINGS
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_default_scope: str = (
        "openid email "
        "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly "
        "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly "
        "https://www.googleapis.com/auth/googlehealth.nutrition.readonly "
        "https://www.googleapis.com/auth/googlehealth.sleep.readonly "
        "https://www.googleapis.com/auth/googlehealth.settings.readonly"
    )
    # Bearer secret Google echoes in the Authorization header of every webhook
    # notification. Defaults to secret_key (see derive_google_webhook_secret).
    google_webhook_secret: SecretStr | None = None
    # GCP project NUMBER (not ID) for Health API subscriber registration.
    google_project_id: str | None = None
    # Path to the service-account JSON key used to authenticate project-level
    # subscriber registration. If unset, Application Default Credentials are used.
    google_service_account_file: str | None = None
    # How 24/7 data is fetched, at native resolution either way.
    # true - reconcile, false - list; for details check docs
    google_use_reconcile: bool = True
    # Compatibility patch: keep emitting the pre-split /oauth/google/callback redirect URI so
    # an upgrade needs no change to the registered OAuth client. Removed in 1.0.
    google_legacy_oauth_path: bool = True

    withings_client_id: str | None = None
    withings_client_secret: SecretStr | None = None
    withings_webhook_token: SecretStr | None = None
    withings_default_scope: str = "user.info,user.metrics,user.activity"

    # EMAIL SETTINGS (SMTP is used when SMTP_HOST is set, otherwise Resend)
    resend_api_key: SecretStr | None = None
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    email_from_address: str | None = None
    email_from_name: str = "Open Wearables"
    frontend_url: str = "http://localhost:3000"
    invitation_expire_days: int = 7
    email_max_retries: int = 5

    # SDK INVITATION CODE SETTINGS
    user_invitation_code_expire_days: int = 7
    # An 8-character code carries 40 bits, so validate and redeem are limited per client IP.
    # Behind a reverse proxy, set FORWARDED_ALLOW_IPS so the client IP is not the proxy's; without it
    # the whole instance shares one limit, so the default leaves room for onboarding a group at once.
    invitation_code_rate_limit_per_minute: int = 60
    # Page that opens the Open Wearables Connect app; the server and code ride in the URL fragment.
    connect_app_link_base: str = "https://connect.openwearables.io/i"
    # License server of the Open Wearables Connect app. Contacted only after an administrator
    # registers the instance in Settings > Mobile app.
    license_server_url: str = "https://licenses.openwearables.io"
    # Version of the Connect app free plan terms the administrator accepts when registering.
    connect_app_terms_version: str = "2026-10"
    # Shows Settings > Mobile app in the developer portal: the Connect app registration, the
    # organisation and its legal documents. Off by default; the app's own endpoints answer either way.
    mobile_app_enabled: bool = False

    # Lifetime of the token a shareable pairing link carries.
    connect_token_expire_days: int = 7
    # Extra OAuth redirect_uri targets, comma-separated; FRONTEND_URL and CORS_ORIGINS are always allowed.
    oauth_redirect_allowlist: str = "openwearables://oauth/callback"

    # AWS SETTINGS
    aws_bucket_name: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: SecretStr | None = None
    aws_region: str = "eu-north-1"
    # for topic ARN verification from SNS notification (signature is verified regardless)
    aws_sns_topic_arn: SecretStr | None = None
    # custom S3-compatible endpoint; enables path-style + SigV4. See Apple XML import docs.
    aws_endpoint_url: str | None = None
    # browser-facing endpoint for presigned URLs; falls back to aws_endpoint_url
    aws_public_endpoint_url: str | None = None
    # upload trigger: "client" (/complete) or "sns" (S3 bucket event); only one dispatches
    apple_xml_upload_completion_mode: Literal["client", "sns"] = "client"
    # max XML upload size, 5 MiB - 5 TiB (default 5 GiB)
    apple_xml_max_file_size_bytes: int = Field(
        5 * 1024 * 1024 * 1024,
        ge=5 * 1024 * 1024,
        le=5 * 1024 * 1024 * 1024 * 1024,
    )
    # browser multipart chunk size, 5 MiB - 5 GiB (default 100 MiB)
    apple_xml_multipart_part_size_bytes: int = Field(
        100 * 1024 * 1024,
        ge=5 * 1024 * 1024,
        le=5 * 1024 * 1024 * 1024,
    )

    xml_chunk_size: int = 50_000

    # DATA LIFECYCLE
    # Master switch for time-series archival and retention: the admin panel tab, the
    # /settings/archival endpoints and the daily archival task.
    data_lifecycle_enabled: bool = True

    # RECONCILE (merged days, stored by the 15-minute rollup)
    # Whether the rollup also stores a user's sources' movement series merged per day (source_selection=reconcile).
    # Off, reconcile reads merge every day on the fly, up to reconcile_on_the_fly_max_days a page.
    reconcile_enabled: bool = False
    # How far back from today the rollup stores merged days; older days are merged when a read asks for them.
    reconcile_stored_days: int = Field(default=30, ge=0)
    # The most days one page of a reconcile read merges on the fly; pages are shortened to it, and only a period
    # needing more on its own is refused (400). 31 fits a month.
    reconcile_on_the_fly_max_days: int = Field(default=31, ge=1, le=90)
    # Seconds a rollup run spends merging, after and on top of its own budget; kept under the task's soft limit.
    reconcile_seconds_per_run: int = Field(default=30, ge=0, le=50)
    # Seconds past each edge of a better-ranked device's sample that still count as covered by it, so two apps
    # reading one sensor in windows a few seconds apart merge as one stream instead of leaking duplicate steps.
    reconcile_edge_tolerance_seconds: int = Field(default=60, ge=0, le=300)

    # RAW PAYLOAD STORAGE
    raw_payload_storage: str = "disabled"  # disabled | log | s3
    raw_payload_max_size_bytes: int = 10 * 1024 * 1024  # 10 MB
    raw_payload_s3_bucket: str | None = None  # defaults to aws_bucket_name if not set
    raw_payload_s3_prefix: str = "raw-payloads"
    raw_payload_s3_endpoint_url: str | None = None  # for S3-compatible storage (e.g. Railway Object Storage)

    # SDK sync enqueues an S3 reference instead of the inline body, so a backlog stops eating
    # broker memory. Needs a bucket, not raw_payload_storage=s3 — archival is a debug aid,
    # not a reliability dependency.
    sdk_payload_s3_offload: bool = False

    # SDK BATCH DELIVERY
    # Retries of one SDK upload after a transient failure (database, broker, object storage), with
    # exponential backoff from sdk_upload_retry_base_seconds, capped at 10 minutes per wait. Only a
    # batch whose body is in S3 gets these; an inline one is retried once, right away, because a
    # waiting retry sits in worker memory with its whole body.
    sdk_upload_max_retries: int = Field(5, ge=0, le=10)
    sdk_upload_retry_base_seconds: int = Field(30, ge=1)
    # How often the sweep runs that requeues offloaded batches nobody finished, and how long a batch
    # has to sit untouched first. Keep the wait above the retry schedule (about 15 minutes with the
    # defaults) and above the time a backlog keeps a message queued, or the sweep queues duplicates.
    sdk_batch_sweep_interval_seconds: int = Field(600, ge=60)
    sdk_batch_stale_after_minutes: int = Field(60, ge=15)
    sdk_batch_max_requeues: int = Field(3, ge=0)
    sdk_batch_sweep_limit: int = Field(500, ge=1)
    # How long the record of a batch is kept: ingested ones briefly, failed and never-finished ones
    # long enough to look into.
    sdk_batch_ingested_retention_hours: int = Field(24, ge=1)
    sdk_batch_failed_retention_days: int = Field(7, ge=1)

    # SVIX WEBHOOK SETTINGS
    # Master switch for outgoing webhooks. Off by default so deployments without Svix
    # (no svix-server container) never build a client, emit, or register event types.
    outgoing_webhooks_enabled: bool = False
    svix_server_url: str = "http://svix-server:8071"
    # Signing secret used by the Svix server to verify JWTs.  Must match SVIX_JWT_SECRET in docker-compose.
    svix_jwt_secret: SecretStr | None = None
    # Bearer token for the Svix API.  If unset, auto-generated from svix_jwt_secret at startup.
    svix_auth_token: SecretStr | None = None
    # How long Svix keeps each message payload (health data). Svix accepts 5-90 days.
    # Must outlast the retry schedule (~28h, up to ~66h with Retry-After): Svix silently
    # drops a retry once the payload is gone.
    outgoing_webhook_payload_retention_days: int = Field(7, ge=5, le=90)

    # TELEMETRY SETTINGS
    # Anonymous usage telemetry: aggregate counts and config flags only, never
    # user data - see docs/dev-guides/telemetry.mdx for the full payload.
    telemetry_enabled: bool = True  # also off with DO_NOT_TRACK=1
    telemetry_endpoint_url: str = "https://telemetry.openwearables.io/api/v1/pings"
    telemetry_beat_interval_seconds: float = 3600.0  # how often to check if a ping is due
    telemetry_send_interval_seconds: float = 86400.0  # min gap between "daily" pings
    telemetry_startup_debounce_seconds: float = 43200.0  # min gap before a "startup" ping
    telemetry_usage_flush_interval_seconds: float = 30.0  # endpoint counters -> Redis

    @model_validator(mode="after")
    def honor_do_not_track(self) -> "Settings":
        # https://donottrack.sh - the cross-tool convention, read from the environment
        # only so it never ends up as a settings field of its own.
        if os.environ.get("DO_NOT_TRACK", "").strip().lower() in {"1", "true", "yes", "on"}:
            self.telemetry_enabled = False
        return self

    @model_validator(mode="after")
    def derive_access_log_level(self) -> "Settings":
        if self.access_log_level is None:
            self.access_log_level = (
                AccessLogLevel.ERRORS if self.environment == EnvironmentType.PRODUCTION else AccessLogLevel.ALL
            )
        return self

    @model_validator(mode="after")
    def check_sdk_payload_s3_offload(self) -> "Settings":
        """Fail at startup rather than degrading to inline payloads on the first request."""
        if self.sdk_payload_s3_offload and not self.raw_payload_bucket:
            raise ValueError(
                "SDK_PAYLOAD_S3_OFFLOAD is on but no S3 bucket is configured - "
                "set RAW_PAYLOAD_S3_BUCKET or AWS_BUCKET_NAME."
            )
        return self

    @model_validator(mode="after")
    def derive_svix_jwt_secret(self) -> "Settings":
        if self.svix_jwt_secret is None or self.svix_jwt_secret.get_secret_value() == "":
            self.svix_jwt_secret = SecretStr(self.secret_key)
        return self

    @model_validator(mode="after")
    def derive_suunto_webhook_secret(self) -> "Settings":
        if self.suunto_webhook_secret is None or self.suunto_webhook_secret.get_secret_value() == "":
            self.suunto_webhook_secret = SecretStr(self.secret_key)
        return self

    @model_validator(mode="after")
    def derive_strava_webhook_verify_token(self) -> "Settings":
        # Strava receives this token, so it must not be SECRET_KEY itself
        if self.strava_webhook_verify_token is None or self.strava_webhook_verify_token.get_secret_value() == "":
            self.strava_webhook_verify_token = SecretStr(derive_secret(self.secret_key, "strava-webhook-verify-token"))
        return self

    @model_validator(mode="after")
    def derive_oura_webhook_verification_token(self) -> "Settings":
        if (
            self.oura_webhook_verification_token is None
            or self.oura_webhook_verification_token.get_secret_value() == ""
        ):
            self.oura_webhook_verification_token = SecretStr(self.secret_key)
        return self

    @model_validator(mode="after")
    def derive_google_webhook_secret(self) -> "Settings":
        if self.google_webhook_secret is None or self.google_webhook_secret.get_secret_value() == "":
            self.google_webhook_secret = SecretStr(self.secret_key)
        return self

    @field_validator("secret_key", mode="after")
    @classmethod
    def reject_short_secret_key(cls, v: str) -> str:
        if len(v) < MIN_SECRET_KEY_LENGTH:
            problem = "is not set" if not v else f"must be at least {MIN_SECRET_KEY_LENGTH} characters"
            raise ValueError(
                f"SECRET_KEY {problem}. Run `make init` to generate one, or set it with `openssl rand -hex 32`."
            )
        return v

    @field_validator("cors_origins", mode="after")
    @classmethod
    def assemble_cors_origins(cls, v: str | list[str]) -> list[str] | str:
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",")]
        if isinstance(v, (list, str)):
            return v

        # This should never be reached given the type annotation, but ensures type safety
        raise ValueError(f"Unexpected type for cors_origins: {type(v)}")

    @field_validator("log_format", mode="before")
    @classmethod
    def _parse_log_format(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip().lower() or LogFormat.LEGACY
        return v

    @field_validator("log_level", mode="before")
    @classmethod
    def _parse_log_level(cls, v: Any) -> Any:
        if not isinstance(v, str):
            return v
        name = v.strip().upper()
        # Aliases the logging module accepts, common in shared LOG_LEVEL variables.
        name = {"WARN": "WARNING", "FATAL": "CRITICAL"}.get(name, name)
        if not name:
            return None
        if name not in LogLevel.__members__:
            # LOG_LEVEL is a common variable name; a value meant for another tool (TRACE,
            # NOTSET, ...) must not stop the backend from starting.
            warnings.warn(
                f"Ignoring LOG_LEVEL={v!r}: expected DEBUG, INFO, WARNING, ERROR or CRITICAL",
                stacklevel=2,
            )
            return None
        return name

    @field_validator("pull_sync_lookback", mode="before")
    @classmethod
    def _parse_pull_sync_lookback(cls, v: Any) -> timedelta | None:
        if v is None or isinstance(v, timedelta):
            return v
        if isinstance(v, str) and not v.strip():
            return None
        return parse_duration(str(v))  # "2d" / "20h" / "1d12h" → timedelta (fail fast at startup)

    def oauth_redirect_uri(self, provider: ProviderName) -> str:
        """Build OAuth redirect URI for a provider.

        Uses the legacy per-provider *_REDIRECT_URI env var if set,
        otherwise builds the URI from API_BASE_URL.
        """
        legacy_attr = f"{provider.value}_redirect_uri"
        legacy_value = getattr(self, legacy_attr, None)
        if legacy_value is not None:
            warnings.warn(
                f"{legacy_attr.upper()} is deprecated, use API_BASE_URL instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            return legacy_value
        return f"{self.api_base_url}/api/v1/oauth/{self._oauth_path(provider)}/callback"

    def _oauth_path(self, provider: ProviderName) -> str:
        """Path segment to publish for a provider's OAuth routes.

        Google Health was reachable at /google/ before it was split from Health Connect,
        and that path is in every pre-0.8.1 deployment's registered redirect URI.
        """
        if provider is ProviderName.GOOGLE_HEALTH and self.google_legacy_oauth_path:
            return "google"
        return provider.value

    @property
    def raw_payload_bucket(self) -> str | None:
        """Bucket for raw payload storage and SDK payload offload."""
        return self.raw_payload_s3_bucket or self.aws_bucket_name

    @property
    def redis_url(self) -> str:
        """Get Redis connection URL built from individual settings.

        Credentials are URL-encoded so tokens containing reserved characters
        (managed Redis AUTH tokens often do) don't corrupt the URL. When
        redis_ssl is set the scheme becomes rediss:// and TLS cert verification
        is required — needed for ElastiCache (transit_encryption_enabled).
        """
        auth_part = ""
        if self.redis_username and self.redis_password:
            auth_part = (
                f"{quote(self.redis_username, safe='')}:{quote(self.redis_password.get_secret_value(), safe='')}@"
            )
        elif self.redis_password:
            auth_part = f":{quote(self.redis_password.get_secret_value(), safe='')}@"
        elif self.redis_username:
            auth_part = f"{quote(self.redis_username, safe='')}@"

        scheme = "rediss" if self.redis_ssl else "redis"
        query = "?ssl_cert_reqs=required" if self.redis_ssl else ""
        return f"{scheme}://{auth_part}{self.redis_host}:{self.redis_port}/{self.redis_db}{query}"

    # Decryptor for encrypted fields
    @field_validator("*", mode="after")
    @classmethod
    def _decryptor(cls, v: Any, validation_info: ValidationInfo, *args, **kwargs) -> Any:
        if isinstance(v, EncryptedField):
            return v.get_decrypted_value(validation_info.data["fernet_decryptor"])
        return v

    @property
    def db_uri(self) -> str:
        return (
            f"postgresql+psycopg://"
            f"{self.db_user}:{self.db_password.get_secret_value()}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    # 0. pytest ini_options
    # 1. environment variables
    # 2. .env
    # 3. default values in pydantic settings


@lru_cache()
def _get_settings() -> Settings:
    # Tests set this so a developer's local config/.env can't change test behaviour
    if os.environ.get("OW_IGNORE_ENV_FILE"):
        return Settings(_env_file=None)
    return Settings()


settings = _get_settings()
