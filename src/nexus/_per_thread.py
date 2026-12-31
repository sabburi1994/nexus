"""An attribute that keeps a separate value for every thread."""

from __future__ import annotations

import threading
from typing import Any, Generic, TypeVar, overload

T = TypeVar("T")


class PerThread(Generic[T]):
    """Class attribute whose value is ``None`` until the current thread sets it.

    Providers are shared by stages that run in parallel. With a plain attribute, one call could
    read the usage of another.
    """

    def __set_name__(self, owner: type, name: str) -> None:
        self._slot = f"_{name}_per_thread"

    def _values(self, instance: Any) -> threading.local:
        # dict.setdefault is atomic, so two threads never create two stores.
        store: threading.local = instance.__dict__.setdefault(self._slot, threading.local())
        return store

    @overload
    def __get__(self, instance: None, owner: type) -> None: ...

    @overload
    def __get__(self, instance: object, owner: type) -> T | None: ...

    def __get__(self, instance: object | None, owner: type) -> T | None:
        if instance is None:
            return None
        return getattr(self._values(instance), "value", None)

    def __set__(self, instance: object, value: T | None) -> None:
        self._values(instance).value = value
