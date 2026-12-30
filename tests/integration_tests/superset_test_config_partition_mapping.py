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
# flake8: noqa
# type: ignore

"""Config for the partition-filter-mapping Playwright step only.

Partition filter mapping applies only on engines whose spec sets
``supports_partition_filter_mapping``, and the PostgreSQL examples database the
E2E jobs run against does not. The integration tests in
``tests/integration_tests/datasets/partition_mapping_tests.py`` monkeypatch the
attribute for their own duration; a gunicorn serving Playwright cannot be
patched from the browser, so this config opens the same gate once the app is
built. PostgreSQL is used for its native declarative partitions, not to test
the engine gate, which the unit tests cover.

Kept out of ``superset_test_config`` so that no other suite or Playwright step
sees PostgreSQL advertise the capability. The feature flag itself comes from
``SUPERSET_FEATURE_PARTITION_FILTER_MAPPING``, set on the same CI step, so this
config does not turn the feature on by itself.
"""

from flask import Flask

from .superset_test_config import *  # noqa: F403


def FLASK_APP_MUTATOR(app: Flask) -> None:  # noqa: N802
    # Imported here rather than at module level: the config module is read
    # while the app is being created, before the engine specs are importable.
    from superset.db_engine_specs.postgres import PostgresEngineSpec

    PostgresEngineSpec.supports_partition_filter_mapping = True
