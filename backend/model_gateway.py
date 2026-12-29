"""SiliconFlow gateway used by the intent and memory modules.

The gateway keeps provider details in one place. Callers receive provider-neutral
methods and never see the API key or the OpenAI SDK client.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Sequence

from openai import OpenAI
from openai import OpenAIError


class ModelGatewayError(RuntimeError):
    """A provider request or configuration error safe to show to a user."""


class ModelNotConfigured(ModelGatewayError):
    """Raised when an external model key has not been configured."""


class ModelResponseError(ModelGatewayError):
    """Raised when the provider rejects or cannot complete a request."""


@dataclass(frozen=True)
class ModelSettings:
    api_key: str
    base_url: str = "https://api.siliconflow.cn/v1"
    chat_model: str = "deepseek-ai/DeepSeek-V4-Flash"
    embedding_model: str = "Qwen/Qwen3-Embedding-8B"
    embedding_dimensions: int = 4096
    timeout_seconds: float = 30.0
    max_retries: int = 1
    embedding_version: str = ""

    @classmethod
    def from_env(cls) -> "ModelSettings":
        dimensions = int(os.getenv("XINGXV_EMBEDDING_DIMENSIONS", "4096"))
        if dimensions <= 0:
            raise ValueError("XINGXV_EMBEDDING_DIMENSIONS must be positive")
        return cls(
            api_key=os.getenv("SILICONFLOW_API_KEY", "").strip(),
            base_url=os.getenv(
                "SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1"
            ).strip().rstrip("/"),
            chat_model=os.getenv(
                "XINGXV_LLM_MODEL_ID", "deepseek-ai/DeepSeek-V4-Flash"
            ).strip(),
            embedding_model=os.getenv(
                "XINGXV_EMBEDDING_MODEL_ID", "Qwen/Qwen3-Embedding-8B"
            ).strip(),
            embedding_dimensions=dimensions,
            embedding_version=os.getenv("XINGXV_EMBEDDING_VERSION", "").strip(),
            timeout_seconds=float(os.getenv("XINGXV_MODEL_TIMEOUT_SECONDS", "30")),
            max_retries=int(os.getenv("XINGXV_MODEL_MAX_RETRIES", "1")),
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def public_description(self) -> dict[str, object]:
        """Return safe configuration metadata without exposing the API key."""
        return {
            "provider": "siliconflow",
            "configured": self.configured,
            "chat_model": self.chat_model,
            "embedding_model": self.embedding_model,
            "embedding_dimensions": self.embedding_dimensions,
        }


class SiliconFlowGateway:
    def __init__(self, settings: ModelSettings | None = None) -> None:
        self.settings = settings or ModelSettings.from_env()
        self._client: OpenAI | None = None

    @property
    def configured(self) -> bool:
        return self.settings.configured

    def _client_or_raise(self) -> OpenAI:
        if not self.settings.configured:
            raise ModelNotConfigured(
                "SiliconFlow API key is not configured. "
                "Set SILICONFLOW_API_KEY to enable model requests."
            )
        if self._client is None:
            self._client = OpenAI(
                api_key=self.settings.api_key,
                base_url=self.settings.base_url,
                timeout=self.settings.timeout_seconds,
                max_retries=self.settings.max_retries,
            )
        return self._client

    def chat(self, messages: Sequence[dict[str, str]]) -> str:
        if not messages:
            raise ValueError("messages must not be empty")
        try:
            response = self._client_or_raise().chat.completions.create(
                model=self.settings.chat_model,
                messages=list(messages),
            )
            content = response.choices[0].message.content
        except (IndexError, TypeError, AttributeError) as exc:
            raise ModelResponseError(
                "SiliconFlow returned an invalid chat response."
            ) from exc
        except (OpenAIError, OSError, TimeoutError) as exc:
            raise ModelResponseError(
                "SiliconFlow chat request failed."
            ) from exc
        if not content:
            raise ModelResponseError("SiliconFlow returned empty chat content.")
        return content

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts or any(not text.strip() for text in texts):
            raise ValueError("texts must contain non-empty strings")
        try:
            response = self._client_or_raise().embeddings.create(
                model=self.settings.embedding_model,
                input=list(texts),
                encoding_format="float",
                dimensions=self.settings.embedding_dimensions,
            )
            vectors = [list(item.embedding) for item in response.data]
        except (IndexError, TypeError, AttributeError) as exc:
            raise ModelResponseError(
                "SiliconFlow returned an invalid embedding response."
            ) from exc
        except (OpenAIError, OSError, TimeoutError) as exc:
            raise ModelResponseError(
                "SiliconFlow embedding request failed."
            ) from exc
        if len(vectors) != len(texts):
            raise ModelResponseError("SiliconFlow returned an incomplete embedding.")
        return vectors
