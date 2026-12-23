"""Transport layer interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any


class Transport(ABC):
    @abstractmethod
    def connect(self) -> None:
        ...

    @abstractmethod
    def publish_telemetry(self, payload: dict[str, Any]) -> bool:
        """Publish telemetry. Return True if delivered, False if buffered/offline."""

    @abstractmethod
    def subscribe_commands(self, callback: Callable[[dict[str, Any]], None]) -> None:
        ...

    def publish_catalogue(self, payload: dict[str, Any]) -> bool:
        """The devices of the site (catalogue.py). True if done, or if this
        transport has nobody to tell."""
        return True

    @abstractmethod
    def publish_feedback(self, payload: dict[str, Any]) -> bool:
        ...

    @abstractmethod
    def disconnect(self) -> None:
        ...

    @property
    @abstractmethod
    def connected(self) -> bool:
        ...
