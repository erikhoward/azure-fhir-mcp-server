#!/usr/bin/env python3
# pylint: disable=protected-access
"""Proofs for the security audit in SECURITY_AUDIT.md.

These tests lock in observed behavior. They do not change the server.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import unquote

import pytest
import requests
from fastmcp.resources.template import build_regex
from fastmcp.server.auth.redirect_validation import validate_redirect_uri


def _reload(env: dict[str, str]) -> Any:
    """Reload the server module against a specific environment."""
    module = importlib.import_module("azure_fhir_mcp_server.server")
    with patch.dict(os.environ, env, clear=True):
        return importlib.reload(module)


class TestFailClosedEntryPoints:
    """The PR #7 gate covers main(), not every way to serve the object."""

    pytestmark = pytest.mark.usefixtures("mock_env_vars")

    def test_packaged_entry_point_refuses_unauthenticated_http(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        """HTTP_TRANSPORT=true without OAuth raises before a socket is opened."""
        env = dict(mock_env_vars)
        env["HTTP_TRANSPORT"] = "true"
        env["USE_FAST_MCP_OAUTH_PROXY"] = "false"
        env["ALLOW_UNAUTHENTICATED_LOCALHOST"] = "false"
        env["FASTMCP_HOST"] = "0.0.0.0"
        server = _reload(env)
        try:
            with patch.object(server.mcp, "run", Mock()) as run:
                with pytest.raises(ValueError, match="Refusing to start"):
                    server.main()
                run.assert_not_called()
        finally:
            _reload(dict(mock_env_vars))

    def test_truthy_but_not_true_does_not_enable_http(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        """Values such as '1', 'yes', and padded 'true' stay fail-closed."""
        for value in ("1", "yes", "true ", " true", "on"):
            env = dict(mock_env_vars)
            env["HTTP_TRANSPORT"] = value
            server = _reload(env)
            assert server.HTTP_TRANSPORT is False, value
        _reload(dict(mock_env_vars))

    def test_empty_oauth_credentials_fail_at_import(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        """Blank client id/secret/tenant abort startup instead of listening."""
        env = dict(mock_env_vars)
        env["USE_FAST_MCP_OAUTH_PROXY"] = "true"
        env["HTTP_TRANSPORT"] = "true"
        env["clientId"] = ""
        env["clientSecret"] = ""
        env["tenantId"] = ""
        try:
            with pytest.raises(ValueError, match="client_id is required"):
                _reload(env)
        finally:
            _reload(dict(mock_env_vars))

    def test_whitespace_oauth_credentials_are_accepted(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        """A whitespace client id passes AzureProvider and still builds auth."""
        env = dict(mock_env_vars)
        env["USE_FAST_MCP_OAUTH_PROXY"] = "true"
        env["HTTP_TRANSPORT"] = "true"
        env["clientId"] = " "
        env["clientSecret"] = " "
        env["tenantId"] = " "
        try:
            server = _reload(env)
            assert server.mcp.auth is not None
        finally:
            _reload(dict(mock_env_vars))

    @pytest.mark.asyncio
    async def test_framework_runner_skips_the_bind_gate(
        self, mock_env_vars: dict[str, str]
    ) -> None:
        """fastmcp run calls FastMCP.run_async and never consults _http_bind_host."""
        server = _reload(dict(mock_env_vars))
        assert server.mcp.auth is None
        with (
            patch.object(server, "_http_bind_host") as gate,
            patch.object(server.mcp, "run_http_async", new=AsyncMock()) as run_http,
        ):
            await server.mcp.run_async(transport="http", host="0.0.0.0", port=9)
            await server.mcp.run_async(transport="sse", host="0.0.0.0", port=9)
        gate.assert_not_called()
        assert run_http.await_count == 2


class TestFhirRequestConstruction:
    """Resource identifiers are decoded and then concatenated into the URL."""

    pytestmark = pytest.mark.usefixtures("mock_env_vars")

    @staticmethod
    def _server() -> Any:
        return importlib.import_module("azure_fhir_mcp_server.server")

    def test_template_unquotes_percent_encoded_slashes(self) -> None:
        """{id} rejects a raw slash, then unquote puts the slash back."""
        pattern = build_regex("fhir://Patient/{id}")
        encoded = "fhir://Patient/..%2FObservation%2F1"
        raw_slash = "fhir://Patient/../Observation/1"
        assert pattern.match(raw_slash) is None
        match = pattern.match(encoded)
        assert match is not None
        assert unquote(match.group("id")) == "../Observation/1"

    @pytest.mark.asyncio
    async def test_detail_id_traverses_to_another_resource(self) -> None:
        """requests normalizes ../ so the bearer is sent to a different path."""
        server = self._server()
        captured: dict[str, str] = {}

        def fake_get(url: str, headers: dict[str, str] | None = None, timeout: int = 30, **_: Any) -> Mock:
            prepared = requests.Request("GET", url, headers=headers).prepare()
            captured["built"] = url
            captured["sent"] = prepared.url
            captured["authorization"] = (headers or {}).get("Authorization", "")
            response = Mock()
            response.status_code = 200
            response.json.return_value = {"resourceType": "Observation", "id": "1"}
            assert timeout == 30
            return response

        with (
            patch.object(server, "FHIR_URL", "https://workspace.example/fhir"),
            patch.object(server, "get_fhir_token", AsyncMock(return_value="fhir-token")),
            patch("requests.get", side_effect=fake_get),
        ):
            await server._fetch_fhir_resource(
                "Patient", resource_id=unquote("..%2FObservation%2F1")
            )

        assert captured["built"].endswith("/fhir/Patient/../Observation/1")
        assert captured["sent"] == "https://workspace.example/fhir/Observation/1"
        assert captured["authorization"] == "Bearer fhir-token"

    @pytest.mark.asyncio
    async def test_detail_id_can_inject_a_query_string(self) -> None:
        """A decoded '?' in the id becomes a query on the FHIR request."""
        server = self._server()
        captured: dict[str, str] = {}

        def fake_get(url: str, headers: dict[str, str] | None = None, timeout: int = 30, **_: Any) -> Mock:
            prepared = requests.Request("GET", url, headers=headers).prepare()
            captured["sent"] = prepared.url
            response = Mock()
            response.status_code = 200
            response.json.return_value = {}
            assert timeout == 30
            return response

        with (
            patch.object(server, "FHIR_URL", "https://workspace.example/fhir"),
            patch.object(server, "get_fhir_token", AsyncMock(return_value="fhir-token")),
            patch("requests.get", side_effect=fake_get),
        ):
            await server._fetch_fhir_resource(
                "Patient", resource_id=unquote("x%3F_include=Patient:link")
            )

        assert captured["sent"].endswith("/Patient/x?_include=Patient:link")

    @pytest.mark.asyncio
    async def test_search_tool_rejects_a_resource_type_outside_the_catalog(self) -> None:
        """search_fhir allowlists resource types before it builds a URL."""
        server = self._server()
        with patch.object(server, "get_fhir_token", AsyncMock()) as token:
            result = await server.search_fhir.fn("Patient/../Observation", {})
        assert result == []
        token.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_error_body_is_logged_and_returned_to_the_client(
        self, mock_fastmcp_context: Mock, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Non-200 FHIR bodies are written to the log and to ctx.error."""
        server = self._server()
        response = Mock()
        response.status_code = 400
        response.text = "OperationOutcome identifier Smith"

        with (
            patch.object(server, "FHIR_URL", "https://workspace.example/fhir"),
            patch.object(server, "get_fhir_token", AsyncMock(return_value="fhir-token")),
            patch("requests.get", return_value=response),
            caplog.at_level(logging.ERROR),
        ):
            result = await server._fetch_fhir_resource(
                "Patient", mock_fastmcp_context, "abc"
            )

        assert result == {}
        assert "identifier Smith" in caplog.text
        mock_fastmcp_context.error.assert_awaited()
        echoed = mock_fastmcp_context.error.await_args.args[0]
        assert "identifier Smith" in echoed


class TestOauthRedirectPolicy:
    """The server leaves FastMCP's redirect allow-list unset."""

    def test_unset_patterns_allow_any_client_redirect(self) -> None:
        """None means every redirect URI is accepted in the pinned FastMCP."""
        assert validate_redirect_uri("https://evil.example/callback", None) is True
        assert validate_redirect_uri("https://evil.example/callback", []) is False
        assert (
            validate_redirect_uri(
                "https://evil.example/callback",
                ["http://127.0.0.1:*", "http://localhost:*"],
            )
            is False
        )


class _QuietHandler(BaseHTTPRequestHandler):
    """Record the Authorization header and optionally redirect."""

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler name
        auth = self.headers.get("Authorization")
        location = getattr(self.server, "redirects", {}).get(self.path)
        if location:
            self.send_response(302)
            self.send_header("Location", location)
            self.end_headers()
            return
        body = json.dumps({"auth": auth, "path": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return


def _serve() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
    server.redirects = {}  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    return server, f"http://127.0.0.1:{port}"


class TestRedirectHeaderBehavior:
    """Document where requests 2.32 keeps or drops the FHIR bearer."""

    def test_cross_host_redirect_drops_authorization(self) -> None:
        first, first_url = _serve()
        second, second_url = _serve()
        first.redirects["/start"] = f"{second_url}/landed"  # type: ignore[attr-defined]
        try:
            response = requests.get(
                f"{first_url}/start",
                headers={"Authorization": "Bearer fhir-token"},
                timeout=5,
            )
            seen = response.json()
        finally:
            first.shutdown()
            second.shutdown()
        assert seen["path"] == "/landed"
        assert seen["auth"] is None

    def test_same_host_redirect_keeps_authorization(self) -> None:
        server, base = _serve()
        server.redirects["/start"] = f"{base}/landed"  # type: ignore[attr-defined]
        try:
            response = requests.get(
                f"{base}/start",
                headers={"Authorization": "Bearer fhir-token"},
                timeout=5,
            )
            seen = response.json()
        finally:
            server.shutdown()
        assert seen["path"] == "/landed"
        assert seen["auth"] == "Bearer fhir-token"
