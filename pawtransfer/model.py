"""Small shared types."""
from __future__ import annotations

from dataclasses import dataclass


class Cancelled(Exception):
    pass


class DeviceError(Exception):
    pass


class NoPhotos(DeviceError):
    """Connected, but DCIM is not visible: locked, not trusted yet, or empty."""


@dataclass(frozen=True)
class Entry:
    """One file on the device. rel is relative to DCIM, with '/'."""
    rel: str
    size: int
    mtime: float

    @property
    def name(self) -> str:
        return self.rel.rsplit("/", 1)[-1]

    @property
    def folder(self) -> str:
        return self.rel.rsplit("/", 1)[0] if "/" in self.rel else ""


@dataclass
class Device:
    udid: str
    name: str = ""
    product: str = ""
    ios: str = ""
