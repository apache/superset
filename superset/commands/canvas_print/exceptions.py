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
from typing import TypedDict

from flask_babel import lazy_gettext as _

from superset.commands.exceptions import CommandException, ForbiddenError


class CanvasPdfSnapshotNotFoundError(CommandException):
    # Missing, expired and other users' snapshots all look the same, so a key's
    # existence is not revealed to anyone but its owner
    status = 404
    message = _("Print snapshot not found.")


class CanvasPdfForbiddenError(ForbiddenError):
    message = _("PDF export is not available for this user.")


class CanvasPdfBlockFailure(TypedDict):
    """Safe block identifiers and failure categories, without query details."""

    node_id: str
    reason: str


class CanvasPdfRenderError(CommandException):
    status = 422
    message = _("The Canvas could not be rendered to PDF.")

    def __init__(self, blocks: list[CanvasPdfBlockFailure] | None = None) -> None:
        """Retain structured diagnostics from the snapshot-backed print page."""
        super().__init__()
        self.blocks = blocks or []


class CanvasPdfTimeoutError(CanvasPdfRenderError):
    status = 504
    message = _("PDF generation did not finish in time.")


class CanvasPdfBusyError(CommandException):
    status = 429
    message = _("Too many PDF exports are running. Try again shortly.")


class CanvasPdfUnavailableError(CommandException):
    status = 503
    message = _("PDF generation is not available on this server.")
