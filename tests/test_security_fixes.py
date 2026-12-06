#!/usr/bin/env python3
# pylint: disable=protected-access
"""Regression tests for the high-severity audit fixes."""

from __future__ import annotations

import importlib
import importlib.metadata
import inspect
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import unquote

import pytest
import requests
from fastmcp.server.auth.oauth_proxy.proxy import OAuthProxy
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from packaging.version import Version


def _reload(env: dict[str, str]) -> Any:
    """Reload the server module against one environment."""
    module = importlib.import_module("azure_fhir_mcp_server.server")
    with patch.dict(os.environ, env, clear=True):
        return importlib.reload(module)


class TestListenGuard:
    """H1: every HTTP and SSE listen path fails closed."""

    pytestmark = pytest.mark.usefixtures("mock_env_vars")

    @pytest.mark.asyncio
    async def test_run_async_refuses_http_and_sse_without_auth(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        server = _reload(dict(mock_env_vars))
        try:
            for transport in ("http", "sse", "streamable-http"):
                with pytest.raises(ValueError, match="Refusing to start"):
                    await server.mcp.run_async(
                        transport=transport, host="0.0.0.0", port=9
                    )
        finally:
            _reload(dict(mock_env_vars))

    def test_http_app_refuses_without_auth(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        server = _reload(dict(mock_env_vars))
        try:
            with pytest.raises(ValueError, match="Refusing to start"):
                server.mcp.http_app(transport="sse")
        finally:
            _reload(dict(mock_env_vars))

    def test_opt_in_forces_loopback_and_origin_protection(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        env = dict(mock_env_vars)
        env["ALLOW_UNAUTHENTICATED_LOCALHOST"] = "true"
        server = _reload(env)
        try:
            prepared = server._origin_protected_kwargs(
                "http", {"host": "0.0.0.0", "port": 9}, set_host=True
            )
        finally:
            _reload(dict(mock_env_vars))

        assert prepared["host"] == "127.0.0.1"
        assert prepared["host_origin_protection"] is True
        assert "127.0.0.1" in prepared["allowed_hosts"]
        assert "localhost" in prepared["allowed_hosts"]

    def test_oauth_http_keeps_caller_host_and_protects_origin(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        server = _reload(dict(mock_env_vars))
        try:
            with (
                patch.object(server, "USE_FAST_MCP_OAUTH_PROXY", True),
                patch.dict(
                    os.environ,
                    {
                        "FASTMCP_SERVER_AUTH_AZURE_BASE_URL":
                            "https://mcp.example.com"
                    },
                    clear=False,
                ),
            ):
                prepared = server._origin_protected_kwargs(
                    "sse", {"host": "0.0.0.0"}, set_host=True
                )
        finally:
            _reload(dict(mock_env_vars))

        assert prepared["host"] == "0.0.0.0"
        assert prepared["host_origin_protection"] is True
        assert "mcp.example.com" in prepared["allowed_hosts"]


class TestOauthRedirects:
    """H2: redirect allow-list, and clients do not receive the Azure token."""

    pytestmark = pytest.mark.usefixtures("mock_env_vars")

    def test_public_base_url_requires_an_allow_list(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        env = dict(mock_env_vars)
        env["USE_FAST_MCP_OAUTH_PROXY"] = "true"
        env["HTTP_TRANSPORT"] = "true"
        env["FASTMCP_SERVER_AUTH_AZURE_BASE_URL"] = "https://mcp.example.com"
        try:
            with pytest.raises(ValueError, match="OAUTH_ALLOWED_CLIENT_REDIRECT_URIS"):
                _reload(env)
        finally:
            _reload(dict(mock_env_vars))

    def test_loopback_default_rejects_a_public_client_redirect(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        server = _reload(dict(mock_env_vars))
        patterns = server._oauth_client_redirect_uris("http://127.0.0.1:9002")
        from fastmcp.server.auth.redirect_validation import validate_redirect_uri

        assert validate_redirect_uri("http://127.0.0.1:9999/callback", patterns)
        assert validate_redirect_uri("https://evil.example/callback", patterns) is False

    def test_proxy_returns_its_own_access_token(self) -> None:
        """The token endpoint response is a FastMCP JWT, not the Azure token."""
        source = inspect.getsource(OAuthProxy.exchange_authorization_code)
        assert "issue_access_token" in source
        assert "access_token=fastmcp_access_token" in source
        assert "OAuthToken(**idp_tokens)" not in source


class TestDependencyFloor:
    """H3 and H5: PyPI FastMCP and an MCP SDK with the server fixes."""

    def test_fastmcp_and_mcp_meet_the_floor(self) -> None:
        assert Version(importlib.metadata.version("fastmcp")) >= Version("4.2.7")
        assert Version(importlib.metadata.version("mcp")) >= Version("2.3.0")
        project = Path(__file__).resolve().parents[1] / "pyproject.toml"
        text = project.read_text(encoding="utf-8")
        assert "git+" not in text
        assert "fastmcp>=" in text

    def test_streamable_http_sessions_are_bound_to_the_credential(self) -> None:
        source = inspect.getsource(
            StreamableHTTPSessionManager._handle_stateful_request
        )
        assert "_session_owners" in source
        assert "credential does not match" in source


class TestFhirIdValidation:
    """H4: resource ids are FHIR tokens, and redirects are not followed."""

    pytestmark = pytest.mark.usefixtures("mock_env_vars")

    @staticmethod
    def _server() -> Any:
        return importlib.import_module("azure_fhir_mcp_server.server")

    @pytest.mark.asyncio
    async def test_traversal_id_never_calls_fhir(self) -> None:
        server = self._server()
        with (
            patch.object(server, "get_fhir_token", AsyncMock()) as token,
            patch("requests.get") as get,
        ):
            result = await server._fetch_fhir_resource(
                "Patient", resource_id=unquote("..%2FObservation%2F1")
            )
        assert result == {}
        token.assert_not_awaited()
        get.assert_not_called()

    @pytest.mark.asyncio
    async def test_query_and_operation_ids_are_rejected(self) -> None:
        server = self._server()
        for resource_id in ("x?_include=Patient:link", "$export", "abc/$everything"):
            with (
                patch.object(server, "get_fhir_token", AsyncMock()) as token,
                patch("requests.get") as get,
            ):
                result = await server._fetch_fhir_resource(
                    "Patient", resource_id=resource_id
                )
            assert result == {}
            token.assert_not_awaited()
            get.assert_not_called()

    @pytest.mark.asyncio
    async def test_valid_id_is_quoted_and_redirects_are_disabled(self) -> None:
        server = self._server()
        response = Mock(spec=requests.Response)
        response.status_code = 200
        response.json.return_value = {"resourceType": "Patient", "id": "abc.1"}

        with (
            patch.object(server, "FHIR_URL", "https://workspace.example/fhir"),
            patch.object(
                server, "get_fhir_token", AsyncMock(return_value="fhir-token")
            ),
            patch("requests.get", return_value=response) as get,
        ):
            result = await server._fetch_fhir_resource("Patient", resource_id="abc.1")

        assert result["id"] == "abc.1"
        get.assert_called_once_with(
            "https://workspace.example/fhir/Patient/abc.1",
            headers={"Authorization": "Bearer fhir-token"},
            timeout=30,
            allow_redirects=False,
        )
