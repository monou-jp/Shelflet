import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import shelflet  # noqa: E402


@pytest.fixture
def db_dir(tmp_path):
    """Model.base_dir を一時ディレクトリに向け、テスト後に元へ戻す"""
    original = shelflet.Model.base_dir
    shelflet.Model.base_dir = str(tmp_path)
    try:
        yield str(tmp_path)
    finally:
        shelflet.Model.base_dir = original
