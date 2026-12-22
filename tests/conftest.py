import pytest

from aion_crawler.store import Store
from helpers import Clock


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    return Store(tmp_path), Clock()
