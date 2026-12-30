# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""
Main entry point for running the MCP service in stdio mode.
This allows running the service with: python -m superset.mcp_service
"""

import contextlib
import io
import logging
import os
import sys
from collections.abc import Callable
from typing import Any

# Must redirect click output BEFORE importing anything that uses it
import click

# Monkey-patch click to redirect output to stderr in stdio mode
if os.environ.get("FASTMCP_TRANSPORT", "stdio") == "stdio":
    original_echo = click.echo
    original_secho = click.secho

    def redirect_to_stderr(
        original_func: Callable[..., None],
        *args: Any,
        **kwargs: Any,
    ) -> None:
        if len(args) >= 2:
            args = (args[0], sys.stderr, *args[2:])
            kwargs.pop("file", None)
        else:
            kwargs["file"] = sys.stderr

        original_func(*args, **kwargs)

    def echo_to_stderr(*args: Any, **kwargs: Any) -> None:
        redirect_to_stderr(original_echo, *args, **kwargs)

    def secho_to_stderr(*args: Any, **kwargs: Any) -> None:
        redirect_to_stderr(original_secho, *args, **kwargs)

    click.echo = echo_to_stderr
    click.secho = secho_to_stderr

from superset.mcp_service.app import init_fastmcp_server, mcp
from superset.mcp_service.caching import create_response_caching_middleware
from superset.mcp_service.mcp_config import (
    MCP_RESULT_CONTRACT_ENABLED,
    MCP_STRUCTURED_OUTPUT_ENABLED,
)
from superset.mcp_service.middleware import create_response_size_guard_middleware
from superset.mcp_service.server import build_middleware_list


def _add_default_middlewares(
    *,
    structured_output_enabled: bool = MCP_STRUCTURED_OUTPUT_ENABLED,
    result_contract_enabled: bool = MCP_RESULT_CONTRACT_ENABLED,
) -> None:
    """Add the standard middleware stack to the MCP instance.

    Delegates to ``server.build_middleware_list()`` for the core stack so
    the stdio entry point stays in sync with the HTTP server without
    duplicating middleware ordering.  The optional response size guard and
    response caching middleware are appended separately (innermost
    position, same order as in run_server()).

    FastMCP wraps handlers so that the FIRST-added middleware is outermost.
    ``build_middleware_list()`` already returns middlewares in the correct
    outermost-first order.
    """
    for middleware in build_middleware_list(
        structured_output_enabled=structured_output_enabled,
        result_contract_enabled=result_contract_enabled,
    ):
        mcp.add_middleware(middleware)
    if result_contract_enabled:
        from superset.mcp_service.result_contract import advertise_result_contract

        advertise_result_contract(mcp)

    # Response size guard is innermost (added last), then response caching.
    if size_guard := create_response_size_guard_middleware():
        mcp.add_middleware(size_guard)
        limit = size_guard.max_bytes
        sys.stderr.write(f"[MCP] Response size guard enabled (max_bytes={limit})\n")

    if caching_middleware := create_response_caching_middleware():
        mcp.add_middleware(caching_middleware)
        sys.stderr.write("[MCP] Response caching enabled\n")


def main() -> None:
    """
    Run the MCP service in stdio mode with proper output suppression.
    """
    # Determine if we're running in stdio mode
    transport = os.environ.get("FASTMCP_TRANSPORT", "stdio")

    if transport == "stdio":
        # Suppress ALL output to stdout except for MCP messages
        # This includes Flask initialization messages, warnings, etc.

        # Redirect stderr to suppress logging output
        # We'll keep stderr for debugging if needed
        logging.basicConfig(
            level=logging.CRITICAL,  # Only show critical errors
            stream=sys.stderr,
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        )

        # Disable all Flask/Superset logging to stdout
        for logger_name in [
            "superset",
            "flask",
            "werkzeug",
            "sqlalchemy",
            "flask_appbuilder",
            "celery",
            "alembic",
        ]:
            logger = logging.getLogger(logger_name)
            logger.setLevel(logging.CRITICAL)
            # Filter out stdout handlers safely
            new_handlers = []
            for h in logger.handlers:
                if hasattr(h, "stream") and h.stream != sys.stdout:
                    new_handlers.append(h)
                elif not hasattr(h, "stream"):
                    # Keep handlers that don't have a stream attribute
                    new_handlers.append(h)
            logger.handlers = new_handlers

        # Capture any print statements during initialization
        captured_output = io.StringIO()

        # Set up Flask app context for database access
        from superset.mcp_service.flask_singleton import get_flask_app

        # Temporarily redirect stdout during Flask app creation
        with contextlib.redirect_stdout(captured_output):
            flask_app = get_flask_app()
            # Initialize the FastMCP server
            # Disable auth config for stdio mode to avoid Flask app output
            init_fastmcp_server()
            _add_default_middlewares(
                structured_output_enabled=flask_app.config.get(
                    "MCP_STRUCTURED_OUTPUT_ENABLED", MCP_STRUCTURED_OUTPUT_ENABLED
                ),
                result_contract_enabled=flask_app.config.get(
                    "MCP_RESULT_CONTRACT_ENABLED", MCP_RESULT_CONTRACT_ENABLED
                ),
            )

        # Log captured output to stderr for debugging (optional)
        captured = captured_output.getvalue()
        if captured and flask_app.config.get("MCP_DEBUG"):
            sys.stderr.write(f"[MCP] Suppressed initialization output:\n{captured}\n")

        # Run in Flask app context
        with flask_app.app_context():
            # Run in stdio mode - this will handle JSON-RPC communication
            sys.stderr.write("[MCP] Starting in stdio mode (stdin/stdout)\n")
            sys.stderr.flush()

            try:
                mcp.run(transport="stdio")
            except (BrokenPipeError, ConnectionResetError) as e:
                # Handle client disconnection gracefully
                sys.stderr.write(f"[MCP] Client disconnected: {e}\n")
                sys.exit(0)
    else:
        # For other transports (network listeners), install the same auth
        # provider as the supported entry point (`superset mcp run` ->
        # server.run_server()) instead of starting with no verifier at all.
        # _create_auth_provider fails closed (raises MCPAuthConfigError) when
        # auth is configured but a verifier could not be built, so letting
        # that propagate here refuses to start rather than silently running
        # this transport unauthenticated.
        from starlette.middleware import Middleware as StarletteMiddleware

        from superset.mcp_service.flask_singleton import get_flask_app
        from superset.mcp_service.jwt_verifier import TrailingSlashMiddleware
        from superset.mcp_service.server import _create_auth_provider

        flask_app = get_flask_app()
        auth_provider = _create_auth_provider(flask_app)
        init_fastmcp_server(auth=auth_provider)
        _add_default_middlewares(
            structured_output_enabled=flask_app.config.get(
                "MCP_STRUCTURED_OUTPUT_ENABLED", MCP_STRUCTURED_OUTPUT_ENABLED
            ),
            result_contract_enabled=flask_app.config.get(
                "MCP_RESULT_CONTRACT_ENABLED", MCP_RESULT_CONTRACT_ENABLED
            ),
        )

        middleware = [
            StarletteMiddleware(TrailingSlashMiddleware, sse=transport == "sse")
        ]
        if transport == "streamable-http":
            host = os.environ.get("FASTMCP_HOST", "127.0.0.1")
            port = int(os.environ.get("FASTMCP_PORT", "5008"))

            # See MCP_STATELESS_HTTP's docstring in mcp_config.py -- stateless
            # mode races a tool's progress notifications against the
            # transport teardown that follows its HTTP request.
            from superset.mcp_service.flask_singleton import get_flask_app
            from superset.mcp_service.mcp_config import MCP_STATELESS_HTTP

            stateless_http = get_flask_app().config.get(
                "MCP_STATELESS_HTTP", MCP_STATELESS_HTTP
            )
            mcp.run(
                transport=transport,
                host=host,
                port=port,
                stateless_http=stateless_http,
                middleware=middleware,
            )
        else:
            mcp.run(transport=transport, middleware=middleware)


if __name__ == "__main__":
    main()
