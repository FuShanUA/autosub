import os
import sys
import unittest
from unittest.mock import patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
COMMON_DIR = os.path.join(os.path.dirname(os.path.dirname(CURRENT_DIR)), "common")
if COMMON_DIR not in sys.path:
    sys.path.insert(0, COMMON_DIR)

from llm_utils import LLMClient, LLMProvider


class TestCustomProvider(unittest.TestCase):
    def test_custom_provider_dispatch_uses_base_url(self):
        env = {"CUSTOM_API_BASE": "https://example.com/v1", "CUSTOM_API_KEY": "k"}
        with patch.dict(os.environ, env):
            client = LLMClient()
            with patch.object(client, "_call_openai_compatible", return_value="ok") as call:
                out = client._execute_provider_call(LLMProvider.CUSTOM, "m", "hi", "k")
        self.assertEqual(out, "ok")
        self.assertEqual(call.call_args[0][2], "https://example.com/v1")

    def test_custom_provider_requires_base(self):
        with patch.dict(os.environ, {}):
            os.environ.pop("CUSTOM_API_BASE", None)
            client = LLMClient()
            with self.assertRaises(Exception):
                client._execute_provider_call(LLMProvider.CUSTOM, "m", "hi", "k")


if __name__ == "__main__":
    unittest.main()
