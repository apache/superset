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
from datetime import datetime
from io import BytesIO
from zipfile import is_zipfile, ZipFile

from flask import request, Response
from flask_appbuilder.api import expose, protect

from superset.commands.export.assets import ExportAssetsCommand
from superset.commands.importers.exceptions import (
    IncorrectFormatError,
    NoValidFilesFoundError,
)
from superset.commands.importers.v1.assets import ImportAssetsCommand
from superset.commands.importers.v1.utils import (
    get_contents_from_bundle,
    open_import_bundle,
)
from superset.extensions import event_logger
from superset.utils.core import (
    parse_boolean_string,
    send_export_zip,
    write_zip_entry,
)
from superset.views.base_api import (
    BaseSupersetApi,
    parse_json_form_field,
    requires_form_data,
    statsd_metrics,
)


class ImportExportRestApi(BaseSupersetApi):
    """
    API for exporting all assets or importing them.
    """

    resource_name = "assets"
    openapi_spec_tag = "Import/export"
    allow_browser_login = True

    @expose("/export/", methods=("GET",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.export",
        log_to_statsd=False,
    )
    def export(self) -> Response:
        """Export all assets.
        ---
        get:
          summary: Export all assets
          description: >-
            Gets a ZIP file with all the Superset assets (databases, datasets, charts,
            dashboards, saved queries) as YAML files.
          responses:
            200:
              description: ZIP file
              content:
                application/zip:
                  schema:
                    type: string
                    format: binary
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        root = f"assets_export_{timestamp}"
        filename = f"{root}.zip"

        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            for file_name, file_content in ExportAssetsCommand().run():
                write_zip_entry(bundle, f"{root}/{file_name}", file_content().encode())
        buf.seek(0)

        return send_export_zip(buf, filename)

    @expose("/import/", methods=("POST",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.import_",
        log_to_statsd=False,
        # The form carries secrets.
        include_request_data=False,
    )
    @requires_form_data
    def import_(self) -> Response:
        """Import multiple assets.
        ---
        post:
          summary: Import multiple assets
          requestBody:
            required: true
            content:
              multipart/form-data:
                schema:
                  type: object
                  properties:
                    bundle:
                      description: upload file (ZIP or JSON)
                      type: string
                      format: binary
                    passwords:
                      description: >-
                        JSON map of passwords for each featured database in the
                        ZIP file. If the ZIP includes a database config in the path
                        `databases/MyDatabase.yaml`, the password should be provided
                        in the following format:
                        `{"databases/MyDatabase.yaml": "my_password"}`.
                      type: string
                    ssh_tunnel_passwords:
                      description: >-
                        JSON map of passwords for each ssh_tunnel associated to a
                        featured database in the ZIP file. If the ZIP includes a
                        ssh_tunnel config in the path `databases/MyDatabase.yaml`,
                        the password should be provided in the following format:
                        `{"databases/MyDatabase.yaml": "my_password"}`.
                      type: string
                    ssh_tunnel_private_keys:
                      description: >-
                        JSON map of private_keys for each ssh_tunnel associated to a
                        featured database in the ZIP file. If the ZIP includes a
                        ssh_tunnel config in the path `databases/MyDatabase.yaml`,
                        the private_key should be provided in the following format:
                        `{"databases/MyDatabase.yaml": "my_private_key"}`.
                      type: string
                    ssh_tunnel_private_key_passwords:
                      description: >-
                        JSON map of private_key_passwords for each ssh_tunnel associated
                        to a featured database in the ZIP file. If the ZIP includes a
                        ssh_tunnel config in the path `databases/MyDatabase.yaml`,
                        the private_key should be provided in the following format:
                        `{"databases/MyDatabase.yaml": "my_private_key_password"}`.
                      type: string
                    encrypted_extra_secrets:
                      description: >-
                        JSON map of secret values for masked encrypted_extra fields.
                        Each key is a database file path and the value is a map of
                        JSONPath expressions to secret values. For example:
                        `{"databases/db.yaml": {"$.credentials_info.secret": "foo"}}`.
                      type: string
                    sparse:
                      description: allow sparse update of resources
                      type: boolean
                    overwrite:
                      description: >-
                        overwrite existing assets? Defaults to ``true`` for
                        backwards compatibility. When ``false``, the import
                        fails if any of the assets already exist.
                      type: boolean
                    adjust_time_ranges:
                      description: >-
                        apply the changes a dashboard's time ranges need to fit
                        the time range limits? Without it, an import that needs
                        them answers 422 listing the changes, and nothing is
                        imported.
                      type: boolean
                    time_range_adjustments_fingerprint:
                      description: >-
                        the time_range_adjustments_fingerprint of the 422 the
                        caller agreed to. With it, adjust_time_ranges applies
                        only those changes and answers a new 422 if they changed
                        since; without it, whatever changes are needed.
                      type: string
                    ignore_unknown_fields:
                      description: >-
                        skip fields this Superset version doesn't recognise;
                        skipped fields are returned in `warnings`
                      type: boolean
          responses:
            200:
              description: Assets import result
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
                      warnings:
                        description: >-
                          import warnings: fields skipped because this
                          Superset version doesn't recognise them, as
                          `<file>: <field path>`, and canvas references
                          that could not be resolved here (a deleted
                          chart, dataset or saved widget, say) kept as
                          placeholders, as full sentences
                        type: array
                        items:
                          type: string
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              description: >-
                The bundle is invalid, or the time ranges of its dashboards
                need changes the request has not agreed to. Nothing is
                imported. For
                time range changes, errors[0].extra maps each dashboard file to
                {"time_range_adjustments": [...]} and holds
                time_range_adjustments_fingerprint.
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/TimeRangeAdjustmentsImportErrorSchema'
            500:
              $ref: '#/components/responses/500'
        """
        upload = request.files.get("bundle")
        if not upload:
            return self.response_400()
        if not is_zipfile(upload):
            raise IncorrectFormatError("Not a ZIP file")

        with open_import_bundle(upload) as bundle:
            contents = get_contents_from_bundle(bundle)

        if not contents:
            raise NoValidFilesFoundError()
        sparse = request.form.get("sparse") == "true"
        # Defaults to True for backwards compatibility: historically this
        # endpoint always overwrote existing assets.
        overwrite = parse_boolean_string(request.form.get("overwrite", "true"))
        ignore_unknown_fields = parse_boolean_string(
            request.form.get("ignore_unknown_fields", "false")
        )

        passwords = parse_json_form_field("passwords")
        ssh_tunnel_passwords = parse_json_form_field("ssh_tunnel_passwords")
        ssh_tunnel_private_keys = parse_json_form_field("ssh_tunnel_private_keys")
        ssh_tunnel_priv_key_passwords = parse_json_form_field(
            "ssh_tunnel_private_key_passwords"
        )
        encrypted_extra_secrets = parse_json_form_field("encrypted_extra_secrets")

        command = ImportAssetsCommand(
            contents,
            sparse=sparse,
            overwrite=overwrite,
            adjust_time_ranges=request.form.get("adjust_time_ranges") == "true",
            time_range_adjustments_fingerprint=request.form.get(
                "time_range_adjustments_fingerprint"
            ),
            ignore_unknown_fields=ignore_unknown_fields,
            passwords=passwords,
            ssh_tunnel_passwords=ssh_tunnel_passwords,
            ssh_tunnel_private_keys=ssh_tunnel_private_keys,
            ssh_tunnel_priv_key_passwords=ssh_tunnel_priv_key_passwords,
            encrypted_extra_secrets=encrypted_extra_secrets,
        )
        command.run()
        return self.response(200, message="OK", warnings=command.warnings)
