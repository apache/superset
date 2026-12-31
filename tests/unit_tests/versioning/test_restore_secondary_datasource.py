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
"""Chart version restore and the saved secondary datasource."""

from collections.abc import Iterator
from uuid import UUID

import pytest
from flask_appbuilder import Model
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset import security_manager
from superset.app import SupersetApp
from superset.commands.chart.exceptions import ChartForbiddenError
from superset.connectors.sqla.models import SqlaTable
from superset.exceptions import SupersetSecurityException
from superset.extensions import db
from superset.models.slice import Slice
from superset.utils import json
from tests.unit_tests.versioning.test_restore_query_context import (
    _latest_version,
    _restore,
    _table,
)

pytestmark: pytest.MarkDecorator = pytest.mark.parametrize(
    "app", [{"SQLALCHEMY_DATABASE_URI": "sqlite://"}], indirect=True
)


@pytest.fixture
def capture_session(app: SupersetApp) -> Iterator[Session]:
    """Keep native listeners while all metadata lives in disposable SQLite."""
    assert db.engine.url.get_backend_name() == "sqlite"
    assert not db.engine.url.database
    Model.metadata.create_all(db.engine)
    session: Session = db.session()
    yield session
    db.session.remove()
    Model.metadata.drop_all(db.engine)


def _chart_with_removed_secondary(session: Session) -> tuple[Slice, SqlaTable, UUID]:
    """A chart whose older version declared a secondary that was then removed."""
    primary = _table(session, "primary")
    secondary = _table(session, "secondary")
    chart = Slice(
        slice_name="chart",
        datasource_type="table",
        datasource_id=primary.id,
        viz_type="mixed_timeseries",
        params=json.dumps(
            {"use_secondary_dataset": True, "datasource_b": f"{secondary.id}__table"}
        ),
        secondary_datasource_id=secondary.id,
        secondary_datasource_type="table",
    )
    session.add(chart)
    session.commit()
    older = _latest_version(session, chart)
    chart.params = json.dumps({"use_secondary_dataset": False})
    chart.secondary_datasource_id = None
    chart.secondary_datasource_type = None
    session.commit()
    return chart, secondary, older


def test_restore_keeps_an_accessible_secondary(
    capture_session: Session, mocker: MockerFixture
) -> None:
    chart, secondary, older = _chart_with_removed_secondary(capture_session)
    mocker.patch.object(security_manager, "raise_for_access")

    restored = _restore(capture_session, chart, older)

    assert restored.secondary_datasource_ref == (secondary.id, "table")


def test_restore_without_secondary_access_rolls_back(
    capture_session: Session, mocker: MockerFixture
) -> None:
    chart, _, older = _chart_with_removed_secondary(capture_session)
    chart_id = chart.id
    mocker.patch(
        "superset.commands.chart.utils.raise_for_chart_datasource_access",
        side_effect=SupersetSecurityException(mocker.MagicMock()),
    )

    with pytest.raises(ChartForbiddenError):
        _restore(capture_session, chart, older)

    capture_session.expire_all()
    live = capture_session.get(Slice, chart_id)
    assert live is not None
    assert live.secondary_datasource_id is None
    assert json.loads(live.params) == {"use_secondary_dataset": False}


def test_restore_clears_a_secondary_that_no_longer_exists(
    capture_session: Session,
) -> None:
    chart, secondary, older = _chart_with_removed_secondary(capture_session)
    capture_session.delete(secondary)
    capture_session.commit()

    restored = _restore(capture_session, chart, older)

    assert restored.params_dict["use_secondary_dataset"] is True
    assert restored.secondary_datasource_id is None
    assert restored.secondary_datasource_type is None
