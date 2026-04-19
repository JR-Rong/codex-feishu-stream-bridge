from __future__ import annotations

import json
import os
import threading
from typing import Any


class ThreadStore:
    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._data: dict[str, str] = {}
        self._loaded = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            self._data = self._read_file()
            self._loaded = True

    def _read_file(self) -> dict[str, str]:
        if not os.path.exists(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                obj: Any = json.load(f)
        except Exception:
            return {}
        if not isinstance(obj, dict):
            return {}
        out: dict[str, str] = {}
        for k, v in obj.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                out[k] = v
        return out

    def _write_file(self) -> None:
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, self.path)

    def get(self, key: str) -> str | None:
        self._ensure_loaded()
        with self._lock:
            return self._data.get(key)

    def set(self, key: str, thread_id: str) -> None:
        self._ensure_loaded()
        with self._lock:
            self._data[key] = thread_id
            self._write_file()

    def delete(self, key: str) -> None:
        self._ensure_loaded()
        with self._lock:
            if key in self._data:
                self._data.pop(key, None)
                self._write_file()
