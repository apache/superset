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
from flask_babel import lazy_gettext as _

from superset.commands.exceptions import (
    CommandException,
    CommandInvalidError,
    DeleteFailedError,
    ImportFailedError,
)


class SavedQueryDeleteFailedError(DeleteFailedError):
    message = _("Saved queries could not be deleted.")


class SavedQueryNotFoundError(CommandException):
    message = _("Saved query not found.")


class SavedQueryImportError(ImportFailedError):
    message = _("Import saved query failed for an unknown reason.")


class SavedQueryInvalidError(CommandInvalidError):
    message = _("Saved query parameters are invalid.")


class SavedQueryLabelDuplicateError(CommandException):
    status = 422
    message = _("A saved query with this name already exists")


class SavedQueryDatabaseNotAccessibleError(CommandInvalidError):
    # One message for a missing database and for one the caller has no grant
    # for, so the response cannot be used to enumerate database ids.
    message = _("The database does not exist or is not accessible.")
