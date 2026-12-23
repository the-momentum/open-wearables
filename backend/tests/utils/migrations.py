import importlib.util
from pathlib import Path
from types import ModuleType
from typing import cast

VERSIONS = Path(__file__).resolve().parents[2] / "migrations/versions"
# The migrations whose SHORT_ID_SQL a schema built from the models needs, in order
SHORT_ID_MIGRATIONS = (
    "2026_12_21_1200-0b1e044e76aa_short_ids.py",
    "2026_12_23_1200-bc7919069555_series_sample_fill_short_ids.py",
)


def load_migration(filename: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(Path(filename).stem, VERSIONS / filename)
    assert spec is not None
    assert spec.loader is not None
    module = cast(ModuleType, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(module)
    return module
