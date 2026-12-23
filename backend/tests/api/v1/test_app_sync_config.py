"""Tests for what the Connect app syncs: health data types and history depth, set in the instance settings."""

from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy.orm import Session

from app.constants.app_health_types import APP_HEALTH_TYPES


def _patch(client: TestClient, prefix: str, headers: dict[str, str], **fields: object) -> Response:
    return client.patch(f"{prefix}/instance/settings", headers=headers, json=fields)


class TestAppSyncConfig:
    def test_defaults_ask_for_everything(
        self, client: TestClient, db: Session, api_v1_prefix: str, auth_headers: dict[str, str]
    ) -> None:
        info = client.get(f"{api_v1_prefix}/instance/info").json()
        settings = client.get(f"{api_v1_prefix}/instance/settings", headers=auth_headers).json()

        assert info["app_health_types"] is None
        assert info["app_sync_days_back"] is None
        assert settings["app_health_types"] is None
        assert settings["app_sync_days_back"] is None

    def test_saves_types_in_catalog_order_and_shows_them_in_info(
        self, client: TestClient, db: Session, api_v1_prefix: str, auth_headers: dict[str, str]
    ) -> None:
        response = _patch(
            client,
            api_v1_prefix,
            auth_headers,
            app_health_types=["sleep", "heartRate", "steps", "sleep"],
            app_sync_days_back=90,
        )

        assert response.status_code == 200, response.text
        assert response.json()["app_health_types"] == ["steps", "heartRate", "sleep"]
        info = client.get(f"{api_v1_prefix}/instance/info").json()
        assert info["app_health_types"] == ["steps", "heartRate", "sleep"]
        assert info["app_sync_days_back"] == 90

    def test_null_goes_back_to_everything_and_other_fields_leave_it_alone(
        self, client: TestClient, db: Session, api_v1_prefix: str, auth_headers: dict[str, str]
    ) -> None:
        _patch(client, api_v1_prefix, auth_headers, app_health_types=["steps"], app_sync_days_back=30)

        body = _patch(client, api_v1_prefix, auth_headers, organization_name="Acme").json()
        assert body["app_health_types"] == ["steps"]
        assert body["app_sync_days_back"] == 30

        body = _patch(client, api_v1_prefix, auth_headers, app_health_types=None, app_sync_days_back=None).json()
        assert body["app_health_types"] is None
        assert body["app_sync_days_back"] is None

    def test_rejects_unknown_or_empty_types(
        self, client: TestClient, db: Session, api_v1_prefix: str, auth_headers: dict[str, str]
    ) -> None:
        unknown = _patch(client, api_v1_prefix, auth_headers, app_health_types=["steps", "telepathy"])
        assert unknown.status_code == 422
        assert "Unknown health data type" in unknown.text
        assert "telepathy" not in unknown.text
        assert _patch(client, api_v1_prefix, auth_headers, app_health_types=[]).status_code == 422

    def test_rejects_days_out_of_range(
        self, client: TestClient, db: Session, api_v1_prefix: str, auth_headers: dict[str, str]
    ) -> None:
        assert _patch(client, api_v1_prefix, auth_headers, app_sync_days_back=0).status_code == 422
        assert _patch(client, api_v1_prefix, auth_headers, app_sync_days_back=3651).status_code == 422

    def test_catalog_lists_every_type_once(
        self, client: TestClient, db: Session, api_v1_prefix: str, auth_headers: dict[str, str]
    ) -> None:
        response = client.get(f"{api_v1_prefix}/instance/app-health-types", headers=auth_headers)

        assert response.status_code == 200
        types = [t for group in response.json() for t in group["types"]]
        assert types == list(APP_HEALTH_TYPES)
        assert len(types) == len(set(types))
        # SDK aliases of other types would let the same data be picked twice.
        assert "restingEnergy" not in types
        assert "bloodOxygen" not in types

    def test_catalog_has_the_reproductive_types_of_the_ios_sdk(self) -> None:
        assert {
            "intermenstrualBleeding",
            "infrequentMenstrualCycles",
            "irregularMenstrualCycles",
            "persistentIntermenstrualBleeding",
            "prolongedMenstrualPeriods",
            "progesteroneTestResult",
            "contraceptive",
            "pregnancy",
            "pregnancyTestResult",
            "lactation",
            "bleedingDuringPregnancy",
            "bleedingAfterPregnancy",
            "menopausalState",
            "bleedingAfterMenopause",
            "basalBodyTemperature",
        } <= set(APP_HEALTH_TYPES)

    def test_catalog_needs_a_developer(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        assert client.get(f"{api_v1_prefix}/instance/app-health-types").status_code == 401
