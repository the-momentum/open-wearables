from .api_key import ApiKey
from .app_registration import AppRegistration
from .application import Application
from .archival_setting import ArchivalSetting
from .data_migration import DataMigration
from .data_point_series_archive import DataPointSeriesArchive
from .data_source import DataSource
from .data_type_coverage import DataTypeCoverage
from .developer import Developer
from .device_type_priority import DeviceTypePriority
from .event_record import EventRecord
from .event_record_aggregate import EventRecordAggregate
from .event_record_detail import DetailType, EventRecordDetail
from .instance_settings import InstanceSettings
from .legal_acceptance import LegalAcceptance
from .health_event_details import HealthEventDetails
from .health_score import HealthScore
from .invitation import Invitation
from .meal_details import MealDetails
from .menstrual_cycle_details import MenstrualCycleDetails
from .personal_record import PersonalRecord
from .provider_priority import ProviderPriority
from .provider_setting import ProviderSetting
from .provider_token_encryption import ProviderTokenEncryption
from .refresh_token import RefreshToken
from .reproductive_health_details import ReproductiveHealthDetails
from .series_aggregate import SeriesAggregate
from .series_sample import SeriesSample
from .series_sample_backup import SeriesSampleBackup
from .series_type_definition import SeriesTypeDefinition
from .sleep_details import SleepDetails
from .symptom_details import SymptomDetails
from .sync_run import SyncRun
from .sync_run_data_type import SyncRunDataType
from .telemetry_state import TelemetryState
from .user import User
from .user_connection import UserConnection
from .user_invitation_code import UserInvitationCode
from .workout_details import WorkoutDetails

# Single source of truth mapping detail_type -> concrete model, derived from the
# EventRecordDetail subclasses defined above. Adding a new detail model (and
# importing it here, as every model must be for the ORM) registers it automatically.
DETAIL_MODELS: dict[DetailType, type[EventRecordDetail]] = {
    model.detail_type: model for model in EventRecordDetail.__subclasses__()
}

__all__ = [
    "ApiKey",
    "Application",
    "ArchivalSetting",
    "DataMigration",
    "Developer",
    "DataSource",
    "DataPointSeriesArchive",
    "DeviceTypePriority",
    "Invitation",
    "ProviderPriority",
    "ProviderSetting",
    "ProviderTokenEncryption",
    "RefreshToken",
    "User",
    "UserConnection",
    "UserInvitationCode",
    "EventRecord",
    "EventRecordAggregate",
    "EventRecordDetail",
    "MealDetails",
    "MenstrualCycleDetails",
    "ReproductiveHealthDetails",
    "SymptomDetails",
    "HealthEventDetails",
    "SleepDetails",
    "WorkoutDetails",
    "PersonalRecord",
    "SeriesSample",
    "SeriesSampleBackup",
    "DataTypeCoverage",
    "SeriesAggregate",
    "SeriesTypeDefinition",
    "SyncRun",
    "SyncRunDataType",
    "HealthScore",
    "DetailType",
    "DETAIL_MODELS",
    "TelemetryState",
    "InstanceSettings",
    "AppRegistration",
    "LegalAcceptance",
]
