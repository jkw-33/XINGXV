import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from model_gateway import (
    ModelNotConfigured,
    ModelResponseError,
    ModelSettings,
    SiliconFlowGateway,
)


class ModelSettingsTests(unittest.TestCase):
    def test_defaults_and_public_description_do_not_include_key(self):
        with patch.dict(
            os.environ,
            {
                "SILICONFLOW_API_KEY": "test-secret",
                "XINGXV_EMBEDDING_DIMENSIONS": "4096",
            },
            clear=False,
        ):
            settings = ModelSettings.from_env()

        self.assertEqual(settings.chat_model, "deepseek-ai/DeepSeek-V4-Flash")
        self.assertEqual(settings.embedding_model, "Qwen/Qwen3-Embedding-8B")
        self.assertEqual(settings.embedding_dimensions, 4096)
        self.assertTrue(settings.public_description()["configured"])
        self.assertNotIn("test-secret", str(settings.public_description()))


class SiliconFlowGatewayTests(unittest.TestCase):
    def test_missing_key_fails_before_client_creation(self):
        gateway = SiliconFlowGateway(ModelSettings(api_key=""))
        with self.assertRaises(ModelNotConfigured):
            gateway.chat([{"role": "user", "content": "hello"}])

    def test_chat_and_embedding_normalize_provider_responses(self):
        fake_client = Mock()
        fake_client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="OK"))]
        )
        fake_client.embeddings.create.return_value = SimpleNamespace(
            data=[
                SimpleNamespace(embedding=[0.1, 0.2]),
                SimpleNamespace(embedding=[0.3, 0.4]),
            ]
        )
        gateway = SiliconFlowGateway(ModelSettings(api_key="test-secret"))

        with patch.object(gateway, "_client_or_raise", return_value=fake_client):
            self.assertEqual(
                gateway.chat([{"role": "user", "content": "hello"}]), "OK"
            )
            self.assertEqual(gateway.embed(["a", "b"]), [[0.1, 0.2], [0.3, 0.4]])

        fake_client.chat.completions.create.assert_called_once()
        fake_client.embeddings.create.assert_called_once()

    def test_network_timeout_is_safe_provider_error(self):
        fake_client = Mock()
        fake_client.chat.completions.create.side_effect = TimeoutError("fixture timeout")
        fake_client.embeddings.create.side_effect = OSError("fixture offline")
        gateway = SiliconFlowGateway(ModelSettings(api_key="test-secret"))

        with patch.object(gateway, "_client_or_raise", return_value=fake_client):
            with self.assertRaises(ModelResponseError):
                gateway.chat([{"role": "user", "content": "hello"}])
            with self.assertRaises(ModelResponseError):
                gateway.embed(["hello"])


if __name__ == "__main__":
    unittest.main()
