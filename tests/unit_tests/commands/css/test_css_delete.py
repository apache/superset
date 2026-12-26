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
import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset.commands.css.delete import DeleteCssTemplateCommand
from superset.commands.css.exceptions import CssTemplateNotFoundError
from superset.commands.css.export_css import ExportCssTemplatesCommand
from superset.commands.css.import_templates import ImportCssTemplatesCommand
from superset.models.core import CssTemplate


def _create_templates(session: Session) -> list[CssTemplate]:
    CssTemplate.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    templates = [
        CssTemplate(template_name="Light", css=".a { color: white; }"),
        CssTemplate(template_name="Dark", css=".a { color: black; }"),
    ]
    session.add_all(templates)
    session.commit()
    return templates


def test_delete_css_templates_deletes_matching_models(session: Session) -> None:
    light, dark = _create_templates(session)

    DeleteCssTemplateCommand([light.id, dark.id]).run()

    assert session.query(CssTemplate).count() == 0


def test_delete_css_templates_missing_id_raises(session: Session) -> None:
    light, _ = _create_templates(session)

    with pytest.raises(CssTemplateNotFoundError):
        DeleteCssTemplateCommand([light.id, 999_999]).run()

    assert session.query(CssTemplate).count() == 2


def test_css_commands_validate_does_not_mutate_state(
    session: Session, mocker: MockerFixture
) -> None:
    light, _ = _create_templates(session)
    mocker.patch(
        "superset.commands.css.import_templates.security_manager.can_access",
        return_value=True,
    )

    for cmd in (
        DeleteCssTemplateCommand([light.id]),
        ExportCssTemplatesCommand([light.id]),
        ImportCssTemplatesCommand([("theme.css", "body { color: red; }")]),
    ):
        before = dict(cmd.__dict__)
        cmd.validate()
        assert cmd.__dict__ == before
