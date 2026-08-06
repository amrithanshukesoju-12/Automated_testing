"""Thin OpenAI wrapper. Degrades gracefully when no API key is configured."""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

from .config import AgentConfig


class LLMClient:
    def __init__(self, config: AgentConfig):
        self.config = config
        self._client = None
        if config.ai_enabled:
            try:
                from openai import OpenAI

                kwargs: Dict[str, Any] = {"api_key": config.openai_api_key}
                if config.openai_base_url:
                    kwargs["base_url"] = config.openai_base_url
                self._client = OpenAI(**kwargs)
            except Exception:  # noqa: BLE001
                self._client = None

    @property
    def available(self) -> bool:
        return self._client is not None

    def complete_json(self, system: str, user: str, max_tokens: int = 2000) -> Optional[Dict[str, Any]]:
        """Return parsed JSON from the model, or None on any failure."""
        if not self.available:
            return None
        try:
            resp = self._client.chat.completions.create(
                model=self.config.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                response_format={"type": "json_object"},
                temperature=0.2,
                max_tokens=max_tokens,
            )
            content = resp.choices[0].message.content or "{}"
            return json.loads(content)
        except Exception:  # noqa: BLE001
            return None

    def complete_text(self, system: str, user: str, max_tokens: int = 800) -> Optional[str]:
        if not self.available:
            return None
        try:
            resp = self._client.chat.completions.create(
                model=self.config.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=0.3,
                max_tokens=max_tokens,
            )
            return resp.choices[0].message.content
        except Exception:  # noqa: BLE001
            return None
