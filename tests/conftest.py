import os

import pytest
from fastapi.testclient import TestClient

os.environ["REDIS_URL"] = "memory://"
os.environ["RATEBUDGET_MOCK_PROVIDERS"] = "true"
os.environ["RATEBUDGET_CONFIG"] = "config/gateway.yaml"
os.environ["RATEBUDGET_ADMIN_KEY"] = "rb_admin_demo_change_me"
os.environ["OTEL_TRACES_EXPORTER"] = "none"
os.environ["OPENAI_API_KEY"] = ""
os.environ["ANTHROPIC_API_KEY"] = ""

from app.settings import get_settings

get_settings.cache_clear()

from app.main import create_app


@pytest.fixture
def client():
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
