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
# isort:skip_file
"""Integration tests for alert/report schedule export and import."""

import uuid
from datetime import datetime
from io import BytesIO
from typing import Any
from zipfile import ZipFile

import rison
import yaml

import tests.integration_tests.test_app  # noqa: F401
from superset import db
from superset.commands.export.assets import ExportAssetsCommand
from superset.commands.importers.v1.assets import ImportAssetsCommand
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.reports.models import (
    ReportRecipients,
    ReportRecipientType,
    ReportSchedule,
    ReportScheduleType,
)
from superset.utils import json
from superset.utils.database import get_example_database
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.conftest import with_feature_flags
from tests.integration_tests.constants import (
    ADMIN_USERNAME,
    ALPHA_USERNAME,
    GAMMA_USERNAME,
)
from tests.integration_tests.reports.utils import (
    _subjects_for_users,
    insert_report_schedule,
)

PREFIX = "export_import_test_"


class TestReportScheduleExportImport(SupersetTestCase):
    def setUp(self) -> None:
        self.login(ADMIN_USERNAME)
        admin = self.get_user(ADMIN_USERNAME)
        self.admin_subjects = _subjects_for_users([admin])
        self.database = get_example_database()
        self.chart = Slice(
            slice_name=f"{PREFIX}chart",
            viz_type="table",
            datasource_type="table",
            datasource_id=1,
            editors=self.admin_subjects,
        )
        self.dashboard = Dashboard(
            dashboard_title=f"{PREFIX}dashboard",
            slug=f"{PREFIX}dashboard",
            published=True,
            editors=self.admin_subjects,
        )
        db.session.add_all([self.chart, self.dashboard])
        db.session.commit()

    def tearDown(self) -> None:
        for schedule in (
            db.session.query(ReportSchedule)
            .filter(ReportSchedule.name.like(f"{PREFIX}%"))
            .all()
        ):
            db.session.delete(schedule)
        db.session.delete(self.chart)
        db.session.delete(self.dashboard)
        db.session.commit()
        self.logout()

    def insert_report(self, name: str = f"{PREFIX}report") -> ReportSchedule:
        return insert_report_schedule(
            ReportScheduleType.REPORT,
            name=name,
            crontab="0 9 * * *",
            timezone="UTC",
            description="Daily report",
            chart=self.chart,
            editors=self.admin_subjects,
            recipients=[
                ReportRecipients(
                    type=ReportRecipientType.EMAIL,
                    recipient_config_json=json.dumps(
                        {"target": "admin@fab.org", "ccTarget": "alpha@fab.org"}
                    ),
                )
            ],
        )

    def export_configs(self, ids: list[int]) -> dict[str, Any]:
        rv = self.client.get(f"/api/v1/report/export/?q={rison.dumps(ids)}")
        assert rv.status_code == 200, rv.data
        configs = {}
        with ZipFile(BytesIO(rv.data)) as bundle:
            for file_name in bundle.namelist():
                if "/reports/" in file_name:
                    configs[file_name] = yaml.safe_load(bundle.read(file_name))
        return configs

    def import_configs(
        self, configs: list[dict[str, Any]], overwrite: bool = False
    ) -> Any:
        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            metadata = {
                "version": "1.0.0",
                "type": "ReportSchedule",
                "timestamp": datetime.now().isoformat(),
            }
            bundle.writestr("root/metadata.yaml", yaml.safe_dump(metadata))
            for index, config in enumerate(configs):
                bundle.writestr(
                    f"root/reports/schedule_{index}.yaml", yaml.safe_dump(config)
                )
        buf.seek(0)
        form_data: dict[str, Any] = {"formData": (buf, "report_export.zip")}
        if overwrite:
            form_data["overwrite"] = "true"
        return self.client.post(
            "/api/v1/report/import/",
            data=form_data,
            content_type="multipart/form-data",
        )

    def test_export_zip_contents(self) -> None:
        report = self.insert_report()
        alert = insert_report_schedule(
            ReportScheduleType.ALERT,
            name=f"{PREFIX}alert",
            crontab="*/30 * * * *",
            timezone="UTC",
            sql="SELECT 1",
            database=self.database,
            validator_type="operator",
            validator_config_json=json.dumps({"op": ">", "threshold": 0}),
            editors=self.admin_subjects,
            recipients=[
                ReportRecipients(
                    type=ReportRecipientType.EMAIL,
                    recipient_config_json=json.dumps({"target": "admin@fab.org"}),
                )
            ],
        )
        configs = self.export_configs([report.id, alert.id])
        assert len(configs) == 2
        by_name = {config["name"]: config for config in configs.values()}
        exported = by_name[report.name]
        assert exported["type"] == "Report"
        assert exported["crontab"] == "0 9 * * *"
        assert exported["chart_uuid"] == str(self.chart.uuid)
        assert exported["dashboard_uuid"] is None
        assert exported["recipients"] == [
            {
                "type": "Email",
                "recipient_config_json": {
                    "target": "admin@fab.org",
                    "ccTarget": "alpha@fab.org",
                },
            }
        ]
        assert exported["editors"] == [{"type": "user", "name": ADMIN_USERNAME}]
        assert exported["version"] == "1.0.0"
        exported_alert = by_name[alert.name]
        assert exported_alert["database_uuid"] == str(self.database.uuid)
        assert exported_alert["sql"] == "SELECT 1"

    def test_import_round_trip_lands_inactive(self) -> None:
        report = self.insert_report()
        report.active = True
        db.session.commit()
        config = next(iter(self.export_configs([report.id]).values()))
        assert config["active"] is True
        db.session.delete(report)
        db.session.commit()

        rv = self.import_configs([config])
        assert rv.status_code == 200, rv.data
        imported = db.session.query(ReportSchedule).filter_by(name=config["name"]).one()
        # Imported schedules never start sending on their own.
        assert imported.active is False
        assert imported.chart_id == self.chart.id
        assert imported.crontab == "0 9 * * *"
        assert len(imported.recipients) == 1
        assert json.loads(imported.recipients[0].recipient_config_json) == {
            "target": "admin@fab.org",
            "ccTarget": "alpha@fab.org",
        }
        admin = self.get_user(ADMIN_USERNAME)
        assert any(editor.user_id == admin.id for editor in imported.editors)

    def test_import_overwrite(self) -> None:
        report = self.insert_report()
        config = next(iter(self.export_configs([report.id]).values()))
        config["description"] = "Updated description"
        config["recipients"] = [
            {
                "type": "Email",
                "recipient_config_json": {"target": "alpha@fab.org"},
            }
        ]

        rv = self.import_configs([config])
        assert rv.status_code == 422, rv.data
        assert "overwrite=true" in rv.data.decode()

        report.active = True
        db.session.commit()
        rv = self.import_configs([config], overwrite=True)
        assert rv.status_code == 200, rv.data
        db.session.expire_all()
        updated = db.session.get(ReportSchedule, report.id)
        assert updated.description == "Updated description"
        assert updated.active is False
        assert len(updated.recipients) == 1
        assert json.loads(updated.recipients[0].recipient_config_json) == {
            "target": "alpha@fab.org"
        }

    def test_import_missing_reference(self) -> None:
        report = self.insert_report()
        config = next(iter(self.export_configs([report.id]).values()))
        missing_uuid = str(uuid.uuid4())
        config["name"] = f"{PREFIX}missing_ref"
        config["chart_uuid"] = missing_uuid
        rv = self.import_configs([config])
        assert rv.status_code == 422, rv.data
        assert missing_uuid in rv.data.decode()

    @with_feature_flags(ALERT_REPORT_DYNAMIC_EXECUTOR=True)
    def test_import_run_as_resolution(self) -> None:
        report = self.insert_report()
        base_config = next(iter(self.export_configs([report.id]).values()))

        # A resolvable executor is preserved for an admin importer.
        config = {
            **base_config,
            "name": f"{PREFIX}run_as_admin",
            "run_as": ADMIN_USERNAME,
            "run_as_type": "fixed_user",
        }
        rv = self.import_configs([config])
        assert rv.status_code == 200, rv.data
        imported = db.session.query(ReportSchedule).filter_by(name=config["name"]).one()
        assert imported.run_as.username == ADMIN_USERNAME

        # An unresolvable executor is dropped, never reassigned.
        config = {
            **base_config,
            "name": f"{PREFIX}run_as_missing",
            "run_as": "no_such_user",
            "run_as_type": "fixed_user",
        }
        rv = self.import_configs([config])
        assert rv.status_code == 200, rv.data
        imported = db.session.query(ReportSchedule).filter_by(name=config["name"]).one()
        assert imported.run_as is None
        assert imported.run_as_type == "fixed_user"
        assert imported.active is False

        # A non-admin importer cannot create a schedule that executes as
        # someone else; the executor is dropped instead.
        config = {
            **base_config,
            "name": f"{PREFIX}run_as_other",
            "run_as": ADMIN_USERNAME,
            "run_as_type": "fixed_user",
            "editors": [{"type": "user", "name": ALPHA_USERNAME}],
        }
        self.logout()
        self.login(ALPHA_USERNAME)
        rv = self.import_configs([config])
        assert rv.status_code == 200, rv.data
        imported = db.session.query(ReportSchedule).filter_by(name=config["name"]).one()
        assert imported.run_as is None
        assert imported.run_as_type == "fixed_user"

    def test_gamma_cannot_export_or_import(self) -> None:
        report = self.insert_report()
        config = next(iter(self.export_configs([report.id]).values()))
        self.logout()
        self.login(GAMMA_USERNAME)
        rv = self.client.get(f"/api/v1/report/export/?q={rison.dumps([report.id])}")
        assert rv.status_code == 403
        rv = self.import_configs([config], overwrite=True)
        assert rv.status_code == 403

    def test_assets_bundle_includes_reports(self) -> None:
        report = self.insert_report()
        exported = dict(ExportAssetsCommand().run())
        report_files = [name for name in exported if name.startswith("reports/")]
        assert len(report_files) == 1
        config = yaml.safe_load(exported[report_files[0]]())
        assert config["name"] == report.name

        # The same file imports through the assets bundle, after the
        # chart it references.
        config["name"] = f"{PREFIX}from_assets"
        contents = {
            "metadata.yaml": yaml.safe_dump(
                {
                    "version": "1.0.0",
                    "type": "assets",
                    "timestamp": datetime.now().isoformat(),
                }
            ),
            report_files[0]: yaml.safe_dump(config),
        }
        ImportAssetsCommand(contents).run()
        imported = db.session.query(ReportSchedule).filter_by(name=config["name"]).one()
        assert imported.chart_id == self.chart.id
        assert imported.active is False
