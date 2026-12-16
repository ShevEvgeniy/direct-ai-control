"""All bridge tests are offline and may use only temporary storage."""
import os
import socket
import sqlite3
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
import requests


@pytest.fixture(autouse=True)
def offline_bridge(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError('Real HTTP is forbidden in bridge tests')
    monkeypatch.setattr(requests.sessions.Session, 'request', blocked)
    monkeypatch.setattr(socket, 'create_connection', blocked)
    monkeypatch.setattr(socket.socket, 'connect', blocked)
    monkeypatch.setattr(socket.socket, 'connect_ex', blocked)
    for name in tuple(os.environ):
        if name.startswith(('BRIDGE_', 'BITRIX24_', 'YANDEX_', 'ROISTAT_')):
            monkeypatch.delenv(name)
    original = sqlite3.connect
    temporary = Path(tempfile.gettempdir()).resolve()
    def connect(database, *args, **kwargs):
        if str(database) != ':memory:':
            raw = str(database)
            if raw.startswith('file:'):
                raw = unquote(urlsplit(raw).path)
                if len(raw) > 2 and raw[0] == '/' and raw[2] == ':':
                    raw = raw[1:]
            resolved = Path(raw).resolve()
            if temporary not in resolved.parents:
                raise AssertionError('SQLite must use a temporary directory')
        return original(database, *args, **kwargs)
    monkeypatch.setattr(sqlite3, 'connect', connect)
    original_open = Path.open
    def safe_open(path, *args, **kwargs):
        root = Path('C:/DirectAI_Data').resolve()
        resolved = path.resolve()
        if root == resolved or root in resolved.parents:
            raise AssertionError('Production storage is forbidden')
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', safe_open)

