import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock

spec = importlib.util.spec_from_file_location(
    "launchd_registration", Path(__file__).resolve().parents[1]
    / "agents/perception/launchd_registration.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
DOMAIN, LABEL = "gui/501", "dev.cdaprod.companion.test"
ABSENT = subprocess.CompletedProcess([], 113, "", 'Could not find service "' + LABEL + '"')
LOADED = subprocess.CompletedProcess([], 0, "    pid = 123\n", "")
OK = subprocess.CompletedProcess([], 0, "", "")
ERROR = subprocess.CompletedProcess([], 5, "", "Input/output error")


class LaunchdRegistrationTests(unittest.TestCase):
    def test_waits_for_previous_process(self):
        invoke = Mock(side_effect=[LOADED, OK, ABSENT, ABSENT])
        alive = Mock(side_effect=[True, False])
        sleep = Mock()
        module.unload(DOMAIN, LABEL, invoke=invoke, alive=alive, sleep=sleep)
        sleep.assert_called_once_with(1)

    def test_retries_error_five_only_after_absence(self):
        invoke = Mock(side_effect=[ABSENT, ERROR, ABSENT, ABSENT, OK, LOADED])
        sleep = Mock()
        module.bootstrap(DOMAIN, LABEL, "/tmp/test.plist", invoke=invoke, sleep=sleep)
        sleep.assert_called_once_with(2)

    def test_rejects_ambiguous_registration(self):
        invoke = Mock(side_effect=[ABSENT, ERROR, LOADED])
        with self.assertRaisesRegex(RuntimeError, "ambiguous"):
            module.bootstrap(DOMAIN, LABEL, "/tmp/test.plist", invoke=invoke)

    def test_rejects_unknown_status(self):
        invoke = Mock(return_value=ERROR)
        with self.assertRaisesRegex(RuntimeError, "state unavailable"):
            module.bootstrap(DOMAIN, LABEL, "/tmp/test.plist", invoke=invoke)


if __name__ == "__main__":
    unittest.main()
