"""Stable control-plane failures; never include subprocess output."""
from __future__ import annotations


class ManagerError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)
