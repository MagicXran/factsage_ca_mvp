"""Keep application import side effects away from the user's database and work files."""
import os
import sys
import tempfile
from pathlib import Path

_runtime = tempfile.TemporaryDirectory(prefix="factsage-tests-")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DB_PATH"] = str(Path(_runtime.name) / "test.db")
os.environ["WORK_ROOT"] = str(Path(_runtime.name) / "work")
os.environ["MOCK_MODE"] = "true"


def pytest_sessionfinish(session, exitstatus):
    module = sys.modules.get("app.services.job_manager")
    if module:
        module.job_manager._db.close()
    _runtime.cleanup()
