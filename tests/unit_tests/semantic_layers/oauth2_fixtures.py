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

"""OAuth lifecycle tests with real private storage and isolated transactions."""

from __future__ import annotations

import os

# ruff: noqa: S105, S106
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from uuid import uuid4

import pytest
from flask import Flask
from pydantic import BaseModel, SecretStr
from sqlalchemy import Column, create_engine, Integer, MetaData, Table
from sqlalchemy.orm import Session
from superset_core.semantic_layers.oauth2 import OAuth2Config

from superset.extensions.context import use_context
from superset.extensions.storage.secret_model import ExtensionSecret
from superset.extensions.storage.secrets import semantic_secret_resource
from superset.semantic_layers.drafts import SemanticLayerDraft
from superset.semantic_layers.models import SemanticLayer
from superset.semantic_layers.oauth2_client import (
    OAuth2Attempt,
)
from tests.unit_tests.extensions.storage.conftest import (
    create_context,
    create_manifest,
    set_user,
)


class Configuration(BaseModel):
    """A provider with explicit protected destination identity."""

    host: str = "https://data.example"
    label: str = ""
    client_secret: SecretStr = SecretStr("client-secret")


class Provider:
    """Minimal standard OAuth declaration, without provider callback code."""

    configuration_class = Configuration
    result_cache_version = None

    @classmethod
    def get_oauth2_config(cls, config: Configuration) -> OAuth2Config:
        """Bind tokens to both the issuer and the data-bearing origin."""
        return OAuth2Config(
            authorization_url="https://auth.example/authorize",
            token_url="https://auth.example/token",
            client_id="client",
            client_secret=config.client_secret.get_secret_value(),
            resource_origins=(config.host,),
            scopes=("read",),
        )


@pytest.fixture
def flow(app: Flask, tmp_path: Path, mocker: Any) -> Iterator[SimpleNamespace]:
    """Real scoped tables with only the authenticated host and HTTP boundary mocked."""
    engine = create_engine(
        os.environ.get(
            "SL_OAUTH_TEST_DATABASE_URI", f"sqlite:///{tmp_path / 'oauth.db'}"
        )
    )
    metadata = MetaData()
    users = Table("ab_user", metadata, Column("id", Integer, primary_key=True))
    for table in [
        SemanticLayer.__table__,
        SemanticLayerDraft.__table__,
        ExtensionSecret.__table__,
        OAuth2Attempt.__table__,
    ]:
        table.to_metadata(metadata)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(users.insert(), [{"id": 42}, {"id": 43}])
    session = Session(engine)
    store = SimpleNamespace(session=session)
    mocker.patch("superset.extensions.storage.secrets.db", store)
    mocker.patch("superset.semantic_layers.oauth2_client.db", store)
    mocker.patch("superset.semantic_layers.drafts.db", store)
    mocker.patch(
        "superset.semantic_layers.oauth2_client.metadata_namespace",
        return_value="customer-a",
    )
    mocker.patch("superset.semantic_layers.drafts.require_manager", return_value=42)
    mocker.patch(
        "superset.semantic_layers.oauth2_client._authenticated_user", return_value=42
    )
    mocker.patch.dict(
        "superset.semantic_layers.registry._extension_manifests",
        {"test": create_manifest()},
    )
    mocker.patch.dict("superset.semantic_layers.registry.registry", {"test": Provider})
    transport = mocker.Mock()
    mocker.patch(
        "superset.semantic_layers.oauth2_client.build_provider_transport",
        return_value=transport,
    )
    app.config["SECRET_KEY"] = "test-secret"
    with app.app_context():
        draft = SemanticLayerDraft(
            uuid=uuid4(),
            user_fk=42,
            type="test",
            configuration='{"host":"https://data.example"}',
            generation=uuid4(),
            expires_on=datetime.utcnow() + timedelta(hours=1),
        )
        session.add(draft)
        session.commit()
        identifier = str(draft.uuid)
        session.rollback()
    with app.test_request_context(), use_context(create_context()):
        set_user(42)
        token = semantic_secret_resource.set(identifier)
        try:
            yield SimpleNamespace(
                app=app,
                engine=engine,
                session=session,
                draft=draft,
                identifier=identifier,
                transport=transport,
                config={"host": "https://data.example"},
            )
        finally:
            semantic_secret_resource.reset(token)
            session.close()
            metadata.drop_all(engine)
            engine.dispose()
