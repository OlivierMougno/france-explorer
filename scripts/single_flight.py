"""Coalesce concurrent calls for the same key without serializing other keys."""

from threading import Event, Lock


class SingleFlight:
    def __init__(self):
        self._lock = Lock()
        self._entries = {}

    def run(self, key, callback):
        with self._lock:
            entry = self._entries.get(key)
            owner = entry is None
            if owner:
                entry = {"event": Event(), "result": None, "error": None}
                self._entries[key] = entry

        if not owner:
            entry["event"].wait()
            if entry["error"] is not None:
                raise entry["error"]
            return entry["result"]

        try:
            entry["result"] = callback()
            return entry["result"]
        except BaseException as error:
            entry["error"] = error
            raise
        finally:
            with self._lock:
                if self._entries.get(key) is entry:
                    del self._entries[key]
            entry["event"].set()
