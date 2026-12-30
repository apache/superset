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
"""The SPA shell loads its assets from Superset's own bundle.

The language picker's flag sprite used to be pulled from Flask-AppBuilder's
static folder (``/static/appbuilder/css/flags/flags16.css``). It is now
bundled by webpack with the picker, so ``spa.html`` should not reference
anything under ``/static/appbuilder/``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATES_DIR = REPO_ROOT / "superset/templates"
LANGUAGE_PICKER = REPO_ROOT / "superset-frontend/src/features/home/LanguagePicker.tsx"

_STUBS = {
    "appbuilder/general/lib.html": "",
    "head_custom_extra.html": "",
    "tail_js_custom_extra.html": "",
}


def _render_spa(assets_prefix: str) -> str:
    env = Environment(  # noqa: S701
        loader=ChoiceLoader([DictLoader(_STUBS), FileSystemLoader(TEMPLATES_DIR)]),
        autoescape=True,
    )
    return env.get_template("superset/spa.html").render(
        config={"FAVICONS": []},
        assets_prefix=assets_prefix,
        application_root_rstrip="",
        js_manifest=lambda bundle: [],
        css_manifest=lambda bundle: [],
        entry="spa",
        bootstrap_data="{}",
        theme_tokens={},
    )


@pytest.mark.parametrize("assets_prefix", ["", "/superset", "https://cdn.example"])
def test_spa_html_does_not_reference_fab_static_folder(assets_prefix: str) -> None:
    html = _render_spa(assets_prefix)
    assert "/static/appbuilder/" not in html


def test_language_picker_bundles_flag_sprite() -> None:
    """The flag classes the picker renders come from the bundled stylesheet."""
    source = LANGUAGE_PICKER.read_text()
    assert "import 'world-flags-sprite/stylesheets/flags16.css';" in source
    assert 'className="f16"' in source
