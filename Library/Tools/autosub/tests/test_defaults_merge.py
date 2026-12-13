"""defaults.json and settings.json must merge, with saved settings winning.

autosub.py used to assign DEFAULTS = json.load(settings.json), which discarded
every factory default that has no GUI control. batch_pro imports the same dict.
"""

import json
import os
import sys
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import autosub

FACTORY_PATH = os.path.join(AUTOSUB_DIR, "defaults.json")
SAVED_PATH = os.path.join(AUTOSUB_DIR, "settings.json")


def _load(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


class TestDefaultsMerge(unittest.TestCase):
    def setUp(self):
        if not (os.path.exists(FACTORY_PATH) and os.path.exists(SAVED_PATH)):
            self.skipTest("both defaults.json and settings.json must exist")
        self.factory = _load(FACTORY_PATH)
        self.saved = _load(SAVED_PATH)

    def test_factory_only_keys_survive(self):
        only_factory = set(self.factory) - set(self.saved)
        if not only_factory:
            self.skipTest("settings.json already covers every factory key")
        for key in sorted(only_factory):
            self.assertEqual(autosub.DEFAULTS.get(key), self.factory[key], key)

    def test_saved_settings_win_conflicts(self):
        shared = set(self.factory) & set(self.saved)
        self.assertTrue(shared, "expected the two files to share keys")
        for key in sorted(shared):
            self.assertEqual(autosub.DEFAULTS.get(key), self.saved[key], key)

    def test_legacy_whisper_model_does_not_shadow_saved_model(self):
        """The GUI persists "model"; defaults.json's "whisper_model" must lose."""
        for name in ("autosub.py", "autosub_batch_pro.py"):
            path = os.path.join(AUTOSUB_DIR, name)
            with open(path, "r", encoding="utf-8") as handle:
                source = handle.read()
            self.assertNotIn(
                'DEFAULTS.get("whisper_model", DEFAULTS.get("model"',
                source,
                f"{name} still lets whisper_model shadow the saved model",
            )


if __name__ == "__main__":
    unittest.main()
