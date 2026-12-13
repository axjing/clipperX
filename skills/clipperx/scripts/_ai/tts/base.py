"""Base abstractions and registry for pluggable autoregressive TTS providers."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Type


@dataclass
class TTSRequest:
    text: str
    output_wav: str
    language: str = "zh"
    dialect: Optional[str] = None
    ref_audio: Optional[str] = None
    ref_text: Optional[str] = None
    instruct: Optional[str] = None
    speed: float = 1.0
    target_duration: Optional[float] = None
    seed: Optional[int] = None
    model: Optional[str] = None


@dataclass
class TTSResult:
    wav_path: str
    duration_seconds: float
    sample_rate: int
    provider: str
    model: str
    peak_dbfs: Optional[float] = None
    extra: Dict[str, Any] = field(default_factory=dict)


class BaseTTSProvider(ABC):
    name: str = "base"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}

    @abstractmethod
    def capabilities(self) -> Dict[str, Any]:
        ...

    @abstractmethod
    def synthesize(self, req: TTSRequest) -> TTSResult:
        ...

    def cleanup(self) -> None:
        pass


_REGISTRY: Dict[str, Type[BaseTTSProvider]] = {}


def register_provider(name: str, cls: Type[BaseTTSProvider]) -> None:
    _REGISTRY[name.lower()] = cls


def get_provider_class(name: str) -> Type[BaseTTSProvider]:
    key = name.lower()
    if key not in _REGISTRY:
        raise ValueError(f"Unknown TTS provider '{name}'. Available: {', '.join(sorted(_REGISTRY))}")
    return _REGISTRY[key]


def list_registered_providers() -> list[str]:
    return sorted(_REGISTRY.keys())
