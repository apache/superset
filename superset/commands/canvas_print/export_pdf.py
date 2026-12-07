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
"""Generate a Canvas PDF from a validated print request."""

from __future__ import annotations

import logging
from typing import Any

from flask import current_app as app, g

from superset import security_manager
from superset.canvas_print.renderer import render_canvas_pdf
from superset.commands.base import BaseCommand
from superset.commands.canvas_print.exceptions import CanvasPdfForbiddenError
from superset.commands.canvas_print.snapshot import (
    CreateCanvasPrintSnapshotCommand,
    DeleteCanvasPrintSnapshotCommand,
)
from superset.utils.core import get_user_id
from superset.utils.urls import get_url_path

logger = logging.getLogger(__name__)


class ExportCanvasPdfCommand(BaseCommand):
    """Store a temporary snapshot, print it as the current user, then delete it."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def run(self) -> bytes:
        self.validate()
        key = CreateCanvasPrintSnapshotCommand(self._payload).run()
        try:
            url = get_url_path("DashboardBuilderV2View.print_view", key=str(key))
            return render_canvas_pdf(
                url,
                g.user,
                self._payload["layout"]["area"],
                app.config["CANVAS_PDF_RENDER_TIMEOUT"],
            )
        finally:
            try:
                DeleteCanvasPrintSnapshotCommand(key).run()
            except Exception:  # pylint: disable=broad-except
                # Expired snapshots are also purged on the next export and by
                # the prune_key_value task, so don't mask the render result.
                logger.warning("Failed to delete Canvas print snapshot", exc_info=True)

    def validate(self) -> None:
        # The rendering browser can only sign in as a real user, so guest-token
        # (embedded) and anonymous sessions cannot export.
        if security_manager.is_guest_user() or get_user_id() is None:
            raise CanvasPdfForbiddenError()
