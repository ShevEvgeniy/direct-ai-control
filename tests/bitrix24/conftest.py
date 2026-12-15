import os
from pathlib import Path
import socket
import sqlite3

import pytest
import requests

@pytest.fixture(autouse=True)
def isolate_diagnostics(monkeypatch, tmp_path):
    """Fail closed on network or production storage access, even with live env vars."""
    def blocked(*args, **kwargs):
        raise AssertionError('Real HTTP is forbidden in offline tests')
    monkeypatch.setattr(requests.sessions.Session, 'request', blocked)
    monkeypatch.setattr(socket, 'create_connection', blocked)
    monkeypatch.setattr(socket.socket, 'connect', blocked)
    monkeypatch.setattr(socket.socket, 'connect_ex', blocked)
    for name in tuple(os.environ):
        if name.startswith('BITRIX24_'):
            monkeypatch.delenv(name)

    production = Path('C:/DirectAI_Data').resolve()
    original_open, original_mkdir = Path.open, Path.mkdir
    original_connect = sqlite3.connect

    def check_path(path):
        resolved = Path(path).resolve()
        if resolved == production or production in resolved.parents:
            raise AssertionError('Production storage is forbidden in offline tests')

    def safe_open(path, *args, **kwargs):
        check_path(path)
        return original_open(path, *args, **kwargs)

    def safe_mkdir(path, *args, **kwargs):
        check_path(path)
        return original_mkdir(path, *args, **kwargs)

    def safe_connect(database, *args, **kwargs):
        if database != ':memory:':
            resolved = Path(database).resolve()
            if tmp_path != resolved and tmp_path not in resolved.parents:
                raise AssertionError('SQLite must stay inside the test temporary directory')
        return original_connect(database, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', safe_open)
    monkeypatch.setattr(Path, 'mkdir', safe_mkdir)
    monkeypatch.setattr(sqlite3, 'connect', safe_connect)
