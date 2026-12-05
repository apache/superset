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
"""
Regression coverage: a guest token minted for an embedded dashboard inherits
the minting principal's own effective REGULAR row-level rules, mirroring the
object-level delegation already enforced by
``_raise_for_guest_token_datasource_access``. A principal may only delegate the
row scope it is itself entitled to.
"""

from __future__ import annotations

from typing import cast
from unittest.mock import patch

import jwt
import pytest
from flask import g

from superset import db, security_manager
from superset.connectors.sqla.models import RowLevelSecurityFilter
from superset.daos.dashboard import EmbeddedDashboardDAO
from superset.security.guest_token import (
    GuestToken,
    GuestTokenResourceType,
    GuestTokenRlsRule,
)
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices_class_scope,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)

# The minting principal is restricted to girls by a REGULAR row-level rule.
ISSUER_CLAUSE = "gender = 'girl'"
# A narrow per-tenant rule a broadly-entitled backend supplies on the request.
TENANT_CLAUSE = "name like 'A%'"

# Reuse a seeded role (its ROLE-type Subject already exists) for the restricted
# minting principal, so the test does not depend on new-role subject syncing.
ISSUER_ROLE = "Gamma"
ISSUER_USER = "guest_delegation_issuer"
RLS_NAME = "guest_delegation_girls_only"


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices_class_scope")
class TestGuestTokenRlsDelegation(SupersetTestCase):
    def setUp(self) -> None:
        # Defensive cleanup of a leftover rule from a previous aborted run.
        # No rollback here: the class-scoped dashboard fixture holds its freshly
        # created dashboard in the (uncommitted) session, and a rollback would
        # discard it.
        if stale := (
            db.session.query(RowLevelSecurityFilter).filter_by(name=RLS_NAME).first()
        ):
            db.session.delete(stale)
            db.session.commit()

        self.dash = self.get_dash_by_slug("births")
        self.embedded = EmbeddedDashboardDAO.upsert(self.dash, [])
        self.table = self.get_table(name="birth_names")

        # The restricted minting principal and the ROLE-type subject its RLS
        # rule binds to.
        self.role = security_manager.find_role(ISSUER_ROLE)
        self.subject = (
            db.session.query(Subject)
            .filter_by(role_id=self.role.id, type=SubjectType.ROLE)
            .one()
        )
        self.issuer = self.create_user_with_roles(ISSUER_USER, [ISSUER_ROLE])

        # REGULAR row-level rule binding the role to girls on birth_names.
        with db.session.no_autoflush:
            self.rls = RowLevelSecurityFilter(
                name=RLS_NAME,
                clause=ISSUER_CLAUSE,
                filter_type="Regular",
                tables=[self.table],
            )
            self.rls.subjects.append(self.subject)
            db.session.add(self.rls)
        db.session.commit()

    def tearDown(self) -> None:
        db.session.rollback()
        if entry := (
            db.session.query(RowLevelSecurityFilter).filter_by(name=RLS_NAME).first()
        ):
            db.session.delete(entry)
        if user := security_manager.find_user(ISSUER_USER):
            # Unbind the restricting role; leaving the user row avoids the
            # Subject-sync circular-delete, and the fixture is idempotent.
            user.roles = []
        db.session.commit()

    def _mint(self, rls: list[GuestTokenRlsRule]) -> GuestToken:
        token = security_manager.create_guest_access_token(
            user={"username": "embedded_guest"},
            resources=[
                {
                    "type": GuestTokenResourceType.DASHBOARD,
                    "id": str(self.embedded.uuid),
                }
            ],
            rls=rls,
        )
        return cast(GuestToken, jwt.decode(token, options={"verify_signature": False}))

    def test_restricted_issuer_bounds_guest_to_its_own_rows(self) -> None:
        """
        A principal restricted to girls mints a token requesting no rules; the
        guest's effective row scope is still bound to girls (boy rows excluded).
        """
        g.user = self.issuer
        claims = self._mint(rls=[])

        # The issuer's own girls-only rule is carried into the token, scoped to
        # the dashboard's dataset.
        inherited = [
            rule
            for rule in claims["rls_rules"]
            if rule["clause"] == ISSUER_CLAUSE
            and str(rule.get("dataset")) == str(self.table.id)
        ]
        assert len(inherited) == 1, claims["rls_rules"]

        # And it reaches the guest at query time: the effective row-level
        # clauses the query builder applies for this guest include the bound.
        guest = security_manager.get_guest_user_from_token(claims)
        g.user = guest
        assert ISSUER_CLAUSE in security_manager.get_guest_rls_filters_str(self.table)

    def test_requested_rls_is_anded_with_issuer_bound(self) -> None:
        """A narrower requested rule coexists with the inherited bound (AND)."""
        g.user = self.issuer
        claims = self._mint(rls=[{"dataset": None, "clause": TENANT_CLAUSE}])

        clauses = {rule["clause"] for rule in claims["rls_rules"]}
        assert TENANT_CLAUSE in clauses
        assert ISSUER_CLAUSE in clauses

    def test_unrestricted_issuer_leaves_token_unchanged(self) -> None:
        """
        Backward compatibility: a principal with no REGULAR row-level rule on
        the dataset (the normal embedding backend) has nothing added, so a
        narrow per-tenant rule it supplies is the token's only rule.
        """
        g.user = security_manager.find_user("admin")
        claims = self._mint(rls=[{"dataset": None, "clause": TENANT_CLAUSE}])

        assert claims["rls_rules"] == [{"dataset": None, "clause": TENANT_CLAUSE}]
