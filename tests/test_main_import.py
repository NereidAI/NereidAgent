# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
import pytest


@pytest.fixture(scope="module")
def app_module():
    """Import nereid_agent.main; skip when app-functions-sdk-py is broken."""
    try:
        from nereid_agent.main import App, SERVICE_KEY
    except ImportError as exc:
        pytest.skip(f"app-functions-sdk-py unavailable: {exc}")
    return App, SERVICE_KEY


def test_app_entrypoint(app_module):
    App, SERVICE_KEY = app_module
    assert SERVICE_KEY == "nereid-agent"
    assert isinstance(App(), App)
