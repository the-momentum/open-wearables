import importlib.util
from pathlib import Path
from types import ModuleType
from typing import cast

VERSIONS = Path(__file__).resolve().parents[2] / "migrations/versions"


def load_migration(filename: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(Path(filename).stem, VERSIONS / filename)
    assert spec is not None
    assert spec.loader is not None
    module = cast(ModuleType, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(module)
    return module
