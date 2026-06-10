import os
import shutil

import pytest

from pcocc.context import Context
from pcocc.kvstore.memory import MemoryKeyStore
from pcocc.util.proc import FakeRunner


@pytest.fixture
def datadir(tmp_path, request):
    """Copies the data directory matching the test module name (e.g.
    tests/test_templates/ for test_templates.py) into a tmpdir so tests
    can use its files freely.
    """
    filename = request.module.__file__
    test_dir, _ = os.path.splitext(filename)

    if os.path.isdir(test_dir):
        shutil.copytree(test_dir, tmp_path, dirs_exist_ok=True)

    return tmp_path


@pytest.fixture
def fake_runner():
    return FakeRunner()


@pytest.fixture
def context(fake_runner):
    """A pcocc Context backed by an in-memory key/value store and a fake
    command runner (the modern descendant of the legacy dict-based etcd
    mock).
    """
    ctx = Context(runner=fake_runner)
    ctx.kvstore = MemoryKeyStore()
    return ctx
