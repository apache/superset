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
"""Unit tests for Superset"""

from typing import Any
from unittest.mock import patch

import pytest

from superset.extensions import cache_manager, db
from superset.models.cache import CacheKey
from superset.utils.core import get_example_default_schema
from tests.integration_tests.base_tests import (
    SupersetTestCase,
    post_assert_metric,
)
from tests.integration_tests.constants import ALPHA_USERNAME, GAMMA_USERNAME
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)
from tests.integration_tests.fixtures.public_role import (
    public_role_like_gamma_scoped,  # noqa: F401
)


@pytest.fixture
def invalidate(test_client, login_as_admin):
    def _invalidate(params: dict[str, Any]):
        return post_assert_metric(
            test_client, "api/v1/cachekey/invalidate", params, "invalidate"
        )

    return _invalidate


def test_invalidate_cache(invalidate):
    rv = invalidate({"datasource_uids": ["3__table"]})
    assert rv.status_code == 201


def test_invalidate_existing_cache(invalidate):
    db.session.add(CacheKey(cache_key="cache_key", datasource_uid="3__table"))
    db.session.commit()
    cache_manager.data_cache.set("cache_key", "value")

    rv = invalidate({"datasource_uids": ["3__table"]})

    assert rv.status_code == 201
    assert cache_manager.data_cache.get("cache_key") is None  # noqa: E711
    assert (
        not db.session.query(CacheKey).filter(CacheKey.cache_key == "cache_key").first()
    )


def test_invalidate_uses_data_cache_not_default_cache(invalidate):
    """Regression test for #40489.

    Chart query results are written through ``cache_manager.data_cache``
    (``DATA_CACHE_CONFIG``). When ``CACHE_CONFIG`` and ``DATA_CACHE_CONFIG``
    use distinct ``CACHE_KEY_PREFIX`` values, deleting via the default
    ``cache_manager.cache`` silently misses the underlying Redis keys
    because flask-caching prepends the wrong prefix to the DEL call.
    """
    db.session.add(CacheKey(cache_key="cache_key", datasource_uid="3__table"))
    db.session.commit()

    with (
        patch.object(cache_manager.data_cache, "delete_many") as data_delete,
        patch.object(cache_manager.cache, "delete_many") as default_delete,
    ):
        data_delete.return_value = True
        rv = invalidate({"datasource_uids": ["3__table"]})

    assert rv.status_code == 201
    # Chart-data cache backend (the one that wrote the keys) must be hit.
    data_delete.assert_called_once_with("cache_key")
    # The default cache must NOT be touched — that's the #40489 regression.
    default_delete.assert_not_called()


def test_invalidate_cache_empty_input(invalidate):
    rv = invalidate({"datasource_uids": []})
    assert rv.status_code == 201

    rv = invalidate({"datasources": []})
    assert rv.status_code == 201

    rv = invalidate({"datasource_uids": [], "datasources": []})
    assert rv.status_code == 201


def test_invalidate_cache_bad_request(invalidate):
    rv = invalidate(
        {
            "datasource_uids": [],
            "datasources": [{"datasource_name": "", "datasource_type": None}],
        }
    )
    assert rv.status_code == 400

    rv = invalidate(
        {
            "datasource_uids": [],
            "datasources": [{"datasource_name": "", "datasource_type": "bla"}],
        }
    )
    assert rv.status_code == 400

    rv = invalidate(
        {
            "datasource_uids": "datasource",
            "datasources": [{"datasource_name": "", "datasource_type": "bla"}],
        }
    )
    assert rv.status_code == 400


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
def test_invalidate_existing_caches(invalidate):
    schema = get_example_default_schema() or ""
    bn = SupersetTestCase.get_birth_names_dataset()

    db.session.add(CacheKey(cache_key="cache_key1", datasource_uid="3__druid"))
    db.session.add(CacheKey(cache_key="cache_key2", datasource_uid="3__druid"))
    db.session.add(CacheKey(cache_key="cache_key4", datasource_uid=f"{bn.id}__table"))
    db.session.add(CacheKey(cache_key="cache_keyX", datasource_uid="X__table"))
    db.session.commit()

    cache_manager.data_cache.set("cache_key1", "value")
    cache_manager.data_cache.set("cache_key2", "value")
    cache_manager.data_cache.set("cache_key4", "value")
    cache_manager.data_cache.set("cache_keyX", "value")

    rv = invalidate(
        {
            "datasource_uids": ["3__druid", "4__druid"],
            "datasources": [
                {
                    "datasource_name": "birth_names",
                    "database_name": "examples",
                    "schema": schema,
                    "datasource_type": "table",
                },
                {  # table exists, no cache to invalidate
                    "datasource_name": "energy_usage",
                    "database_name": "examples",
                    "schema": schema,
                    "datasource_type": "table",
                },
                {  # table doesn't exist
                    "datasource_name": "does_not_exist",
                    "database_name": "examples",
                    "schema": schema,
                    "datasource_type": "table",
                },
                {  # database doesn't exist
                    "datasource_name": "birth_names",
                    "database_name": "does_not_exist",
                    "schema": schema,
                    "datasource_type": "table",
                },
                {  # database doesn't exist
                    "datasource_name": "birth_names",
                    "database_name": "examples",
                    "schema": "does_not_exist",
                    "datasource_type": "table",
                },
            ],
        }
    )

    assert rv.status_code == 201
    assert cache_manager.data_cache.get("cache_key1") is None
    assert cache_manager.data_cache.get("cache_key2") is None
    assert cache_manager.data_cache.get("cache_key4") is None
    assert cache_manager.data_cache.get("cache_keyX") == "value"
    assert (
        not db.session.query(CacheKey)
        .filter(CacheKey.cache_key.in_({"cache_key1", "cache_key2", "cache_key4"}))
        .first()
    )
    assert (
        db.session.query(CacheKey)
        .filter(CacheKey.cache_key == "cache_keyX")
        .first()
        .datasource_uid
        == "X__table"
    )


@pytest.mark.usefixtures("public_role_like_gamma_scoped")
@pytest.mark.parametrize("username", [GAMMA_USERNAME, ALPHA_USERNAME])
def test_invalidate_forbidden_for_stock_alpha_and_gamma(
    test_client, login_as, username
):
    """Stock Alpha/Gamma must not invalidate arbitrary datasource caches.

    The endpoint deletes cached results for any datasource uid with no
    per-datasource access check, so it is admin-only (like cache warm-up).
    The ``public_role_like_gamma_scoped`` fixture re-syncs role definitions
    (what ``superset init`` runs on upgrade) and restores the Public role's
    exact prior state afterwards, so the sync does not leak into other tests.
    """
    key = CacheKey(cache_key="forbidden_cache_key", datasource_uid="3__table")
    db.session.add(key)
    db.session.commit()
    key_id = key.id
    try:
        login_as(username)
        rv = test_client.post(
            "api/v1/cachekey/invalidate", json={"datasource_uids": ["3__table"]}
        )

        assert rv.status_code == 403
        assert db.session.get(CacheKey, key_id) is not None
    finally:
        if row := db.session.get(CacheKey, key_id):
            db.session.delete(row)
            db.session.commit()
