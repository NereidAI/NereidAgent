# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Framework-agnostic transport authentication for the delivery route.

The EdgeX/FastAPI layer supplies a plain header mapping and the TCP peer
host; all trust decisions live here so tests can exercise them without the
EdgeX SDK.

Trust rule (fail closed):

* loopback peers (``127.0.0.1`` / ``::1`` / ``localhost``) are trusted local
  callers unless ``NEREIDAGENT_TRUST_LOOPBACK`` is set to a false value;
* every other peer must present ``Authorization: Bearer <NEREIDAGENT_EDGE_TOKEN>``
  with a non-empty configured secret compared in constant time;
* there is intentionally no hard-coded production bypass and no trust of
  arbitrary body-supplied context.
"""
from __future__ import annotations

import hmac
import os
from dataclasses import dataclass, field
from typing import Mapping, Protocol

from .errors import DeliveryAuthError

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


@dataclass(frozen=True)
class TransportContext:
    """Authenticated caller facts passed to the delivery handler."""

    client_host: str = ""
    authenticated: bool = False
    mode: str = "unauthenticated"  # loopback | edge_bearer | test
    headers: Mapping[str, str] = field(default_factory=dict)


class Authenticator(Protocol):
    def authenticate(self, headers: Mapping[str, str], client_host: str) -> TransportContext: ...


def _header(headers: Mapping[str, str], name: str) -> str:
    # Case-insensitive lookup for ASGI/raw header mappings.
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return str(value)
    return ""


class EdgeTokenAuthenticator:
    """Loopback trust plus an optional shared edge bearer secret."""

    def __init__(
        self,
        token: str = "",
        *,
        trust_loopback: bool = True,
        trusted_hosts: frozenset[str] | set[str] | None = None,
    ) -> None:
        self._token = token
        self._trust_loopback = trust_loopback
        self._trusted_hosts = set(trusted_hosts or ()) | set(LOOPBACK_HOSTS)

    @classmethod
    def from_env(cls) -> "EdgeTokenAuthenticator":
        token = os.environ.get("NEREIDAGENT_EDGE_TOKEN", "")
        trust_loopback = os.environ.get("NEREIDAGENT_TRUST_LOOPBACK", "true").strip().lower()
        return cls(token=token, trust_loopback=trust_loopback not in ("0", "false", "no"))

    def authenticate(self, headers: Mapping[str, str], client_host: str) -> TransportContext:
        host = (client_host or "").split("%", 1)[0]  # strip IPv6 zone id
        if self._trust_loopback and host in self._trusted_hosts:
            return TransportContext(
                client_host=host, authenticated=True, mode="loopback", headers=dict(headers)
            )

        authorization = _header(headers, "authorization")
        if authorization.startswith("Bearer "):
            presented = authorization[len("Bearer "):].strip()
            if self._token and hmac.compare_digest(presented, self._token):
                return TransportContext(
                    client_host=host,
                    authenticated=True,
                    mode="edge_bearer",
                    headers=dict(headers),
                )

        raise DeliveryAuthError(
            "delivery endpoint requires a loopback peer or a valid "
            "Authorization: Bearer <NEREIDAGENT_EDGE_TOKEN> credential"
        )


class TestAuthenticator:
    """Test-only authenticator with an explicit allow switch.

    Production wiring must use :class:`EdgeTokenAuthenticator`; tests use
    this to avoid coupling delivery semantics to transport secrets.
    """

    #: Prevent pytest from collecting this helper as a test class.
    __test__ = False

    def __init__(self, *, allow: bool = True, mode: str = "test") -> None:
        self.allow = allow
        self.mode = mode

    def authenticate(self, headers: Mapping[str, str], client_host: str) -> TransportContext:
        if not self.allow:
            raise DeliveryAuthError("test authenticator denied the request")
        return TransportContext(
            client_host=client_host, authenticated=True, mode=self.mode, headers=dict(headers)
        )
