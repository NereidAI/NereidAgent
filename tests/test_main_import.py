# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
from nereid_agent.main import App, SERVICE_KEY


def test_app_entrypoint():
    assert SERVICE_KEY == "nereid-agent"
    assert isinstance(App(), App)
