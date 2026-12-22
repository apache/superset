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
"""Unit tests for Superset"""

from datetime import datetime
from unittest.mock import patch
from urllib import parse

import pytest
import rison
from freezegun import freeze_time
from markupsafe import Markup
from sqlalchemy import and_
from sqlalchemy.sql import func

from superset import db
from superset.connectors.sqla.models import SqlaTable
from superset.daos.tag import TagDAO
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.tags.models import (
    ObjectType,
    Tag,
    TaggedObject,
    TagType,
    user_favorite_tag_table,
)
from superset.utils import json
from tests.integration_tests.base_tests import (
    capture_statements,
    subjects_from_users,
    SupersetTestCase,
)
from tests.integration_tests.constants import (
    ADMIN_USERNAME,
    ALPHA_USERNAME,
    GAMMA_USERNAME,
)
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)
from tests.integration_tests.fixtures.world_bank_dashboard import (
    load_world_bank_dashboard_with_slices,  # noqa: F401
    load_world_bank_data,  # noqa: F401
)
from tests.integration_tests.insert_chart_mixin import InsertChartMixin

TAGS_FIXTURE_COUNT = 10

TAGS_LIST_COLUMNS = [
    "id",
    "name",
    "type",
    "description",
    "changed_by.first_name",
    "changed_by.last_name",
    "changed_on_delta_humanized",
    "created_on_delta_humanized",
    "created_by.first_name",
    "created_by.last_name",
]


class TestTagApi(InsertChartMixin, SupersetTestCase):
    def insert_tag(
        self,
        name: str,
        tag_type: str,
    ) -> Tag:
        tag_name = name.strip()
        tag = Tag(
            name=tag_name,
            type=tag_type,
        )
        db.session.add(tag)
        db.session.commit()
        return tag

    def insert_tagged_object(
        self,
        tag_id: int,
        object_id: int,
        object_type: ObjectType,
    ) -> TaggedObject:
        tag = db.session.query(Tag).filter(Tag.id == tag_id).first()
        tagged_object = TaggedObject(
            tag=tag, object_id=object_id, object_type=object_type.name
        )
        db.session.add(tagged_object)
        db.session.commit()
        return tagged_object

    @pytest.fixture
    def create_tags(self):
        with self.create_app().app_context():
            # clear tags table
            tags = db.session.query(Tag)
            for tag in tags:
                db.session.delete(tag)
                db.session.commit()
            tags = []
            for cx in range(TAGS_FIXTURE_COUNT):
                tags.append(
                    self.insert_tag(
                        name=f"example_tag_{cx}",
                        tag_type="custom",
                    )
                )
            yield

            # rollback changes
            for tag in tags:
                db.session.delete(tag)
                db.session.commit()

    def test_get_tag(self) -> None:
        """
        Query API: Test get query
        """
        with freeze_time("2024-01-01 12:00:00"):
            tag: Tag = Tag(
                name="test get tag",
                type=TagType.custom,
            )
            # Defaults capture real datetime.now at import, beyond freezegun's patch.
            tag.created_on = tag.changed_on = datetime.now()
            db.session.add(tag)
            db.session.commit()
            self.login(ADMIN_USERNAME)
            uri = f"api/v1/tag/{tag.id}"
            rv = self.client.get(uri)
        assert rv.status_code == 200
        expected_result = {
            "changed_by": None,
            "changed_on_delta_humanized": "now",
            "created_by": None,
            "id": tag.id,
            "name": "test get tag",
            "type": TagType.custom.value,
        }
        data = json.loads(rv.data.decode("utf-8"))
        for key, value in expected_result.items():
            assert value == data["result"][key]
        # rollback changes
        db.session.delete(tag)
        db.session.commit()

    def test_get_tag_user_fields(self):
        """
        Query API: Test get tag only returns first_name and last_name for
        created_by and changed_by fields
        """
        self.login(ADMIN_USERNAME)
        # Create tag via API to ensure created_by is set
        uri = "api/v1/tag/"
        rv = self.client.post(
            uri,
            json={"name": "test_user_fields_tag", "objects_to_tag": []},
        )
        assert rv.status_code == 201

        # Get the created tag
        tag = db.session.query(Tag).filter(Tag.name == "test_user_fields_tag").first()
        assert tag is not None

        # Fetch the tag via GET API
        uri = f"api/v1/tag/{tag.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 200

        data = json.loads(rv.data.decode("utf-8"))
        result = data["result"]

        # Verify created_by only contains first_name and last_name
        assert result["created_by"] is not None
        assert set(result["created_by"].keys()) == {"first_name", "last_name"}
        assert result["created_by"]["first_name"] is not None
        assert result["created_by"]["last_name"] is not None

        # Verify changed_by only contains first_name and last_name (or is None)
        if result["changed_by"] is not None:
            assert set(result["changed_by"].keys()) == {"first_name", "last_name"}

        # Cleanup
        db.session.delete(tag)
        db.session.commit()

    def test_get_tag_not_found(self):
        """
        Query API: Test get query not found
        """
        tag = self.insert_tag(name="test tag", tag_type="custom")
        max_id = db.session.query(func.max(Tag.id)).scalar()
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/tag/{max_id + 1}"
        rv = self.client.get(uri)
        assert rv.status_code == 404
        # cleanup
        db.session.delete(tag)
        db.session.commit()

    @pytest.mark.usefixtures("create_tags")
    def test_get_list_tag_statement_count_is_per_page(self):
        """
        Tag API: Test get list does not run a statement per row
        """
        self.login(ADMIN_USERNAME)

        def get_list(page_size: int):
            query = {"page_size": page_size}
            return self.client.get(f"api/v1/tag/?q={rison.dumps(query)}")

        get_list(1)
        counts = {}
        for page_size in (1, TAGS_FIXTURE_COUNT):
            with capture_statements() as statements:
                rv = get_list(page_size)
            assert rv.status_code == 200
            assert len(json.loads(rv.data.decode("utf-8"))["result"]) == page_size
            counts[page_size] = len(statements)
        assert counts[1] == counts[TAGS_FIXTURE_COUNT]

    @pytest.mark.usefixtures("create_tags")
    def test_get_list_tag(self):
        """
        Query API: Test get list query
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/tag/"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == TAGS_FIXTURE_COUNT
        # check expected columns
        assert data["list_columns"] == TAGS_LIST_COLUMNS

    def test_get_list_tag_filtered(self):
        """
        Query API: Test get list query applying filters for
        type == "custom" and type != "custom"
        """
        tags = [
            {"name": "Test custom Tag", "type": "custom"},
            {"name": "type:dashboard", "type": "type"},
            {"name": "editor:1", "type": "editor"},
            {"name": "Another Tag", "type": "custom"},
            {"name": "favorited_by:1", "type": "favorited_by"},
        ]

        for tag in tags:
            self.insert_tag(
                name=tag["name"],
                tag_type=tag["type"],
            )
        self.login(ADMIN_USERNAME)

        # Only user-created tags
        query = {
            "filters": [
                {
                    "col": "type",
                    "opr": "custom_tag",
                    "value": True,
                }
            ],
        }
        uri = f"api/v1/tag/?{parse.urlencode({'q': rison.dumps(query)})}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 2

        # Only system tags
        query["filters"][0]["value"] = False
        uri = f"api/v1/tag/?{parse.urlencode({'q': rison.dumps(query)})}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 3

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_add_tagged_objects(self):
        self.login(ADMIN_USERNAME)
        # clean up tags and tagged objects
        tags = db.session.query(Tag)
        for tag in tags:
            db.session.delete(tag)
            db.session.commit()
        tagged_objects = db.session.query(TaggedObject)
        for tagged_object in tagged_objects:
            db.session.delete(tagged_object)
            db.session.commit()
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "World Bank's Data")
            .first()
        )
        dashboard_id = dashboard.id
        dashboard_type = ObjectType.dashboard.value
        uri = f"api/v1/tag/{dashboard_type}/{dashboard_id}/"
        example_tag_names = ["example_tag_1", "example_tag_2"]
        data = {"properties": {"tags": example_tag_names}}
        rv = self.client.post(uri, json=data, follow_redirects=True)
        # successful request
        assert rv.status_code == 201
        # check that tags were created in database
        tags = db.session.query(Tag).filter(Tag.name.in_(example_tag_names))
        assert tags.count() == 2
        tag_ids = [tags[0].id, tags[1].id]
        tagged_objects = db.session.query(TaggedObject).filter(
            TaggedObject.tag_id.in_(tag_ids),
            TaggedObject.object_id == dashboard_id,
            TaggedObject.object_type == ObjectType.dashboard,
        )
        assert tagged_objects.count() == 2
        # clean up tags and tagged objects
        for tagged_object in tagged_objects:
            db.session.delete(tagged_object)
            db.session.commit()
        for tag in tags:
            db.session.delete(tag)
            db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @pytest.mark.usefixtures("create_tags")
    def test_delete_tagged_objects(self):
        self.login(ADMIN_USERNAME)
        # Use a dashboard that exists: removing a tag from an object that cannot
        # be found (missing or archived) is refused, since there is nothing to
        # authorize against.
        dashboard_id: int = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "World Bank's Data")
            .one()
            .id
        )
        dashboard_type = ObjectType.dashboard
        tag_names = ["example_tag_1", "example_tag_2"]
        tags = db.session.query(Tag).filter(Tag.name.in_(tag_names))
        assert tags.count() == 2
        self.insert_tagged_object(
            tag_id=tags.first().id, object_id=dashboard_id, object_type=dashboard_type
        )
        self.insert_tagged_object(
            tag_id=tags[1].id, object_id=dashboard_id, object_type=dashboard_type
        )
        tagged_object = (
            db.session.query(TaggedObject)
            .filter(
                TaggedObject.tag_id == tags.first().id,
                TaggedObject.object_id == dashboard_id,
                TaggedObject.object_type == dashboard_type.name,
            )
            .first()
        )
        other_tagged_object = (
            db.session.query(TaggedObject)
            .filter(
                TaggedObject.tag_id == tags[1].id,
                TaggedObject.object_id == dashboard_id,
                TaggedObject.object_type == dashboard_type.name,
            )
            .first()
        )
        assert tagged_object is not None
        uri = f"api/v1/tag/{dashboard_type.value}/{dashboard_id}/{tags.first().name}"
        rv = self.client.delete(uri, follow_redirects=True)
        # successful request
        assert rv.status_code == 200
        # ensure that tagged object no longer exists
        tagged_object = (
            db.session.query(TaggedObject)
            .filter(
                TaggedObject.tag_id == tags.first().id,
                TaggedObject.object_id == dashboard_id,
                TaggedObject.object_type == dashboard_type.name,
            )
            .first()
        )
        assert not tagged_object
        # ensure the other tagged objects still exist
        other_tagged_object = (
            db.session.query(TaggedObject)
            .filter(
                TaggedObject.object_id == dashboard_id,
                TaggedObject.object_type == dashboard_type.name,
                TaggedObject.tag_id == tags[1].id,
            )
            .first()
        )
        assert other_tagged_object is not None
        # clean up tagged object
        db.session.delete(other_tagged_object)

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @pytest.mark.usefixtures("create_tags")
    def test_get_objects_by_tag(self):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "World Bank's Data")
            .first()
        )
        dashboard_id = dashboard.id
        dashboard_type = ObjectType.dashboard
        tag_names = ["example_tag_1", "example_tag_2"]
        tags = db.session.query(Tag).filter(Tag.name.in_(tag_names))
        for tag in tags:
            self.insert_tagged_object(
                tag_id=tag.id, object_id=dashboard_id, object_type=dashboard_type
            )
        tagged_objects = db.session.query(TaggedObject).filter(
            TaggedObject.tag_id.in_([tag.id for tag in tags]),
            TaggedObject.object_id == dashboard_id,
            TaggedObject.object_type == dashboard_type.name,
        )
        assert tagged_objects.count() == 2
        uri = f"api/v1/tag/get_objects/?tags={','.join(tag_names)}"
        rv = self.client.get(uri)
        # successful request
        assert rv.status_code == 200
        fetched_objects = rv.json["result"]
        assert len(fetched_objects) == 1
        assert fetched_objects[0]["id"] == dashboard_id
        assert "viewers" in fetched_objects[0]
        assert fetched_objects[0]["published"] == dashboard.published
        # clean up tagged object
        tagged_objects.delete()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @pytest.mark.usefixtures("create_tags")
    def test_get_all_objects(self):
        self.login(ADMIN_USERNAME)
        # tag the dashboard with id 1
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "World Bank's Data")
            .first()
        )
        dashboard_id = dashboard.id
        dashboard_type = ObjectType.dashboard
        tag_names = ["example_tag_1", "example_tag_2"]
        tags = db.session.query(Tag).filter(Tag.name.in_(tag_names))
        for tag in tags:
            self.insert_tagged_object(
                tag_id=tag.id, object_id=dashboard_id, object_type=dashboard_type
            )
        tagged_objects = db.session.query(TaggedObject).filter(
            TaggedObject.tag_id.in_([tag.id for tag in tags]),
            TaggedObject.object_id == dashboard_id,
            TaggedObject.object_type == dashboard_type.name,
        )
        assert tagged_objects.count() == 2
        assert tagged_objects.first().object_id == dashboard_id
        uri = "api/v1/tag/get_objects/"
        rv = self.client.get(uri)
        # successful request
        assert rv.status_code == 200
        fetched_objects = rv.json["result"]
        assert dashboard_id in [obj["id"] for obj in fetched_objects]
        # clean up tagged object
        tagged_objects.delete()

    def test_get_tagged_objects_restricted(self):
        """
        Test that the get_objects endpoint returns only assets
        the user has access to.
        """
        owner = self.get_user(ADMIN_USERNAME)

        tag = self.insert_tag(
            name="test_tagged_objects_visibility",
            tag_type="custom",
        )

        first_dataset, second_dataset = (
            db.session.query(SqlaTable).order_by(SqlaTable.id).limit(2).all()
        )

        chart_first_dataset = self.insert_chart(
            "first_chart", [owner.id], first_dataset.id
        )
        first_tag_relation = self.insert_tagged_object(
            tag_id=tag.id,
            object_id=chart_first_dataset.id,
            object_type=ObjectType.chart,
        )

        # Create another chart and add it to a dashboard
        chart_second_dataset = self.insert_chart(
            "second_chart", [owner.id], second_dataset.id
        )
        second_tag_relation = self.insert_tagged_object(
            tag_id=tag.id,
            object_id=chart_second_dataset.id,
            object_type=ObjectType.chart,
        )
        dashboard = self.insert_dashboard(
            "test_dashboard",
            "test_dashboard",
            [owner.id],
            slices=[chart_second_dataset],
            published=True,
        )
        dashboard_tag_relation = self.insert_tagged_object(
            tag_id=tag.id,
            object_id=dashboard.id,
            object_type=ObjectType.dashboard,
        )

        # Create a user without access to these items
        user = self.create_user_with_roles(
            "test_restricted_user",
            ["testing_new_role"],
            should_create_roles=True,
        )
        self.login("test_restricted_user")

        uri = f"api/v1/tag/get_objects/?tagIds={tag.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        assert rv.json["result"] == []

        # grant access to the first dataset
        self.grant_role_access_to_table(first_dataset, "testing_new_role")

        rv = self.client.get(uri)
        assert rv.status_code == 200
        result = rv.json["result"]
        assert len(result) == 1
        assert result[0]["id"] == chart_first_dataset.id

        # grant access to the second dataset
        self.grant_role_access_to_table(second_dataset, "testing_new_role")

        rv = self.client.get(uri)
        assert rv.status_code == 200
        result = rv.json["result"]
        assert len(result) == 3
        assert sorted([res["id"] for res in result]) == sorted(
            [chart_first_dataset.id, chart_second_dataset.id, dashboard.id]
        )

        # Clean up
        db.session.delete(dashboard_tag_relation)
        db.session.delete(dashboard)
        db.session.delete(second_tag_relation)
        db.session.delete(chart_second_dataset)
        db.session.delete(first_tag_relation)
        db.session.delete(chart_first_dataset)
        db.session.delete(tag)
        self.revoke_role_access_to_table("testing_new_role", first_dataset)
        self.revoke_role_access_to_table("testing_new_role", second_dataset)
        db.session.delete(user.roles[0])
        db.session.delete(user)
        db.session.commit()

    @pytest.mark.usefixtures("create_tags")
    def test_delete_tags(self):
        self.login(ADMIN_USERNAME)
        # check that tags exist in the database
        example_tag_names = ["example_tag_1", "example_tag_2", "example_tag_3"]
        tags = db.session.query(Tag).filter(Tag.name.in_(example_tag_names))
        assert tags.count() == 3
        uri = f"api/v1/tag/?q={rison.dumps(example_tag_names[:1])}"
        rv = self.client.delete(uri, follow_redirects=True)
        # successful request
        assert rv.status_code == 200
        # check that tag does not exist in the database
        tag = db.session.query(Tag).filter(Tag.name == example_tag_names[0]).first()
        assert tag is None
        tags = db.session.query(Tag).filter(Tag.name.in_(example_tag_names))
        assert tags.count() == 2
        uri = f"api/v1/tag/?q={rison.dumps(example_tag_names[1:])}"
        rv = self.client.delete(uri, follow_redirects=True)
        # successful request
        assert rv.status_code == 200
        # check that tags are all gone
        tags = db.session.query(Tag).filter(Tag.name.in_(example_tag_names))
        assert tags.count() == 0

    @pytest.mark.usefixtures("create_tags")
    def test_delete_tag_by_pk(self):
        """
        Tag API: the single-object ``DELETE /api/v1/tag/<pk>`` route must
        share the same ownership/system-tag validation as bulk_delete
        (DeleteTagsCommand), not the FAB-generated model delete.
        """
        tag = db.session.query(Tag).filter(Tag.name == "example_tag_1").one()
        system_tag = Tag(name="system:pk_delete_example", type=TagType.type)
        db.session.add(system_tag)
        db.session.commit()

        try:
            # a non-admin, non-creator user may not delete via the pk route
            self.login(GAMMA_USERNAME)
            rv = self.client.delete(f"api/v1/tag/{tag.id}", follow_redirects=True)
            assert rv.status_code == 422
            assert db.session.query(Tag).filter(Tag.id == tag.id).count() == 1

            # system-generated tags are refused outright, even for an admin
            self.logout()
            self.login(ADMIN_USERNAME)
            rv = self.client.delete(
                f"api/v1/tag/{system_tag.id}", follow_redirects=True
            )
            assert rv.status_code == 422
            assert db.session.query(Tag).filter(Tag.id == system_tag.id).count() == 1

            # an admin may delete a custom tag via the pk route
            rv = self.client.delete(f"api/v1/tag/{tag.id}", follow_redirects=True)
            assert rv.status_code == 200
            assert db.session.query(Tag).filter(Tag.id == tag.id).count() == 0
        finally:
            db.session.query(Tag).filter(Tag.id == system_tag.id).delete()
            db.session.commit()

    def test_delete_tag_by_pk_not_found(self):
        self.login(ADMIN_USERNAME)
        existing_ids = [tag_id for (tag_id,) in db.session.query(Tag.id).all()]
        non_existent_id = max(existing_ids, default=0) + 1
        rv = self.client.delete(f"api/v1/tag/{non_existent_id}", follow_redirects=True)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_tags")
    def test_delete_favorite_tag(self):
        self.login(ADMIN_USERNAME)
        user_id = self.get_user(username="admin").get_id()
        tag = db.session.query(Tag).first()
        uri = f"api/v1/tag/{tag.id}/favorites/"
        tag = db.session.query(Tag).first()
        rv = self.client.post(uri, follow_redirects=True)

        assert rv.status_code == 200

        association_row = (
            db.session.query(user_favorite_tag_table)
            .filter(
                and_(
                    user_favorite_tag_table.c.tag_id == tag.id,
                    user_favorite_tag_table.c.user_id == user_id,
                )
            )
            .one_or_none()
        )

        assert association_row is not None

        uri = f"api/v1/tag/{tag.id}/favorites/"
        rv = self.client.delete(uri, follow_redirects=True)

        assert rv.status_code == 200
        association_row = (
            db.session.query(user_favorite_tag_table)
            .filter(
                and_(
                    user_favorite_tag_table.c.tag_id == tag.id,
                    user_favorite_tag_table.c.user_id == user_id,
                )
            )
            .one_or_none()
        )

        assert association_row is None

    @pytest.mark.usefixtures("create_tags")
    def test_get_list_tag_filtered_by_favorite(self):
        """
        Tag API: Test get list filtered by the ``tag_is_favorite`` filter
        returns only the tags the current user has (or has not) favorited.
        """
        self.login(ADMIN_USERNAME)
        # favorite a single tag for the current (admin) user
        favorited_tag = db.session.query(Tag).first()
        rv = self.client.post(
            f"api/v1/tag/{favorited_tag.id}/favorites/", follow_redirects=True
        )
        assert rv.status_code == 200

        # value=True returns only the favorited tag
        query = {
            "filters": [{"col": "id", "opr": "tag_is_favorite", "value": True}],
        }
        uri = f"api/v1/tag/?{parse.urlencode({'q': rison.dumps(query)})}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 1
        assert data["result"][0]["id"] == favorited_tag.id

        # value=False returns every other tag
        query["filters"][0]["value"] = False
        uri = f"api/v1/tag/?{parse.urlencode({'q': rison.dumps(query)})}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == TAGS_FIXTURE_COUNT - 1
        assert favorited_tag.id not in {tag["id"] for tag in data["result"]}

        # cleanup the favorite association
        rv = self.client.delete(
            f"api/v1/tag/{favorited_tag.id}/favorites/", follow_redirects=True
        )
        assert rv.status_code == 200

    @pytest.mark.usefixtures("create_tags")
    def test_add_tag_not_found(self):
        self.login(ADMIN_USERNAME)

        # Pick an id that is genuinely free: the tagging system mints implicit
        # tags as assets are saved, so no fixed id stays unused.
        existing_ids = [tag_id for (tag_id,) in db.session.query(Tag.id).all()]
        non_existent_id = max(existing_ids, default=0) + 1

        uri = f"api/v1/tag/{non_existent_id}/favorites/"
        rv = self.client.post(uri, follow_redirects=True)

        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_tags")
    def test_delete_favorite_tag_not_found(self):
        """
        Tag API: Test trying to remove an unexisting tag from the list
        of user favorites returns 404.
        """
        self.login(ADMIN_USERNAME)

        # Fetch all existing tag IDs
        existing_ids = [tag_id for (tag_id,) in db.session.query(Tag.id).all()]

        # Get an ID not in use
        non_existent_id = max(existing_ids, default=0) + 1

        uri = f"api/v1/tag/{non_existent_id}/favorites/"  # noqa: F541
        rv = self.client.delete(uri, follow_redirects=True)

        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_tags")
    @patch("superset.daos.tag.g")
    def test_add_tag_user_not_found(self, flask_g):
        self.login(ADMIN_USERNAME)
        flask_g.user = None
        uri = "api/v1/tag/123/favorites/"  # noqa: F541
        rv = self.client.post(uri, follow_redirects=True)

        assert rv.status_code == 422

    @pytest.mark.usefixtures("create_tags")
    @patch("superset.daos.tag.g")
    def test_delete_favorite_tag_user_not_found(self, flask_g):
        self.login(ADMIN_USERNAME)
        flask_g.user = None
        uri = "api/v1/tag/123/favorites/"  # noqa: F541
        rv = self.client.delete(uri, follow_redirects=True)

        assert rv.status_code == 422

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_post_tag(self):
        self.login(ADMIN_USERNAME)
        uri = "api/v1/tag/"  # noqa: F541
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "World Bank's Data")
            .first()
        )
        rv = self.client.post(
            uri,
            json={"name": "my_tag", "objects_to_tag": [["dashboard", dashboard.id]]},
        )

        assert rv.status_code == 201
        self.get_user(username="admin").get_id()  # noqa: F841
        tag = (
            db.session.query(Tag)
            .filter(Tag.name == "my_tag", Tag.type == TagType.custom)
            .one_or_none()
        )
        assert tag is not None

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_post_tag_no_name_400(self):
        self.login(ADMIN_USERNAME)
        uri = "api/v1/tag/"  # noqa: F541
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "World Bank's Data")
            .first()
        )
        rv = self.client.post(
            uri,
            json={"name": "", "objects_to_tag": [["dashboard", dashboard.id]]},
        )

        assert rv.status_code == 400

    def test_post_tag_missing_name_400(self):
        self.login(ADMIN_USERNAME)
        uri = "api/v1/tag/"  # noqa: F541
        rv = self.client.post(uri, json={"description": "no name"})

        assert rv.status_code == 400

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @pytest.mark.usefixtures("create_tags")
    def test_put_tag(self):
        self.login(ADMIN_USERNAME)

        tag_to_update = db.session.query(Tag).first()
        uri = f"api/v1/tag/{tag_to_update.id}"
        rv = self.client.put(
            uri, json={"name": "new_name", "description": "new description"}
        )

        assert rv.status_code == 200

        tag = (
            db.session.query(Tag)
            .filter(Tag.name == "new_name", Tag.description == "new description")
            .one_or_none()
        )
        assert tag is not None

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @pytest.mark.usefixtures("create_tags")
    def test_failed_put_tag(self):
        self.login(ADMIN_USERNAME)

        tag_to_update = db.session.query(Tag).first()
        uri = f"api/v1/tag/{tag_to_update.id}"
        rv = self.client.put(uri, json={"foo": "bar"})

        assert rv.status_code == 400

    @pytest.mark.usefixtures("create_tags")
    def test_put_tag_missing_name_400(self):
        self.login(ADMIN_USERNAME)

        tag_to_update = db.session.query(Tag).first()
        uri = f"api/v1/tag/{tag_to_update.id}"
        rv = self.client.put(uri, json={"description": "new description"})

        assert rv.status_code == 400

    @pytest.mark.usefixtures("create_tags")
    def test_put_tag_follows_delete_rules(self):
        """
        Tag API: ``PUT /api/v1/tag/<pk>`` applies the same ownership and
        system-tag rules as ``DeleteTagsCommand``.
        """
        tag = db.session.query(Tag).filter(Tag.name == "example_tag_1").one()
        system_tag = Tag(name="type:put_example", type=TagType.type)
        db.session.add(system_tag)
        db.session.commit()
        tag_id, system_tag_id = tag.id, system_tag.id

        try:
            # a non-admin, non-creator user may not change the tag
            self.login(GAMMA_USERNAME)
            rv = self.client.put(
                f"api/v1/tag/{tag_id}",
                json={"name": "renamed_by_gamma", "description": "x"},
            )
            assert rv.status_code == 422
            assert rv.json == {
                "message": {"tags": ["Access denied to tag example_tag_1"]}
            }
            assert db.session.query(Tag).filter(Tag.name == "example_tag_1").count()
            assert (
                not db.session.query(Tag).filter(Tag.name == "renamed_by_gamma").count()
            )

            # system-generated tags are refused outright, even for an admin
            self.logout()
            self.login(ADMIN_USERNAME)
            rv = self.client.put(
                f"api/v1/tag/{system_tag_id}",
                json={"name": "renamed_system", "description": "x"},
            )
            assert rv.status_code == 422
            assert rv.json == {
                "message": {
                    "tags": [
                        "Tag type:put_example is a system tag and cannot be updated"
                    ]
                }
            }
            assert db.session.query(Tag).filter(Tag.name == "type:put_example").count()

            # an admin may change a custom tag
            payload = {"name": "renamed_by_admin", "description": "x"}
            rv = self.client.put(f"api/v1/tag/{tag_id}", json=payload)
            assert rv.status_code == 200
            assert rv.json == {"id": tag_id, "result": payload}
            db.session.expire_all()
            assert db.session.query(Tag).filter(Tag.id == tag_id).one().name == (
                "renamed_by_admin"
            )
        finally:
            db.session.query(Tag).filter(Tag.id == system_tag_id).delete()
            db.session.commit()

    def test_put_tag_created_by_another_user(self):
        """
        Tag API: a Gamma user may not change a tag another user created, and
        may change one they created themselves.
        """
        admin_tag = Tag(
            name="put_admin_owned",
            description="admin description",
            type=TagType.custom,
            created_by_fk=self.get_user(ADMIN_USERNAME).id,
        )
        gamma_tag = Tag(
            name="put_gamma_owned",
            type=TagType.custom,
            created_by_fk=self.get_user(GAMMA_USERNAME).id,
        )
        db.session.add_all([admin_tag, gamma_tag])
        db.session.commit()
        admin_tag_id, gamma_tag_id = admin_tag.id, gamma_tag.id

        try:
            self.login(GAMMA_USERNAME)
            rv = self.client.put(
                f"api/v1/tag/{admin_tag_id}",
                json={"name": "put_renamed_by_gamma", "description": "x"},
            )
            assert rv.status_code == 422
            assert rv.json == {
                "message": {"tags": ["Access denied to tag put_admin_owned"]}
            }
            db.session.expire_all()
            unchanged = db.session.query(Tag).filter(Tag.id == admin_tag_id).one()
            assert unchanged.name == "put_admin_owned"
            assert unchanged.description == "admin description"

            payload = {"name": "put_gamma_renamed", "description": "mine"}
            rv = self.client.put(f"api/v1/tag/{gamma_tag_id}", json=payload)
            assert rv.status_code == 200
            assert rv.json == {"id": gamma_tag_id, "result": payload}
            db.session.expire_all()
            changed = db.session.query(Tag).filter(Tag.id == gamma_tag_id).one()
            assert changed.name == "put_gamma_renamed"
            assert changed.description == "mine"
        finally:
            db.session.query(Tag).filter(
                Tag.id.in_([admin_tag_id, gamma_tag_id])
            ).delete(synchronize_session=False)
            db.session.commit()

    def test_put_tag_unchanged_details_by_another_user(self):
        """
        Tag API: a user who did not create a tag may resubmit its name and
        description unchanged (as the Edit Tag modal does) to edit their own
        associations, but may not change either field.
        """
        tag = Tag(
            name="put_details_kept",
            description="admin description",
            type=TagType.custom,
            created_by_fk=self.get_user(ADMIN_USERNAME).id,
        )
        db.session.add(tag)
        db.session.commit()
        tag_id = tag.id

        try:
            self.login(GAMMA_USERNAME)
            payload = {
                "name": "put_details_kept",
                "description": "admin description",
                "objects_to_tag": [],
            }
            rv = self.client.put(f"api/v1/tag/{tag_id}", json=payload)
            assert rv.status_code == 200
            assert rv.json == {"id": tag_id, "result": payload}

            rv = self.client.put(
                f"api/v1/tag/{tag_id}",
                json={**payload, "description": "gamma description"},
            )
            assert rv.status_code == 422
            assert rv.json == {
                "message": {"tags": ["Access denied to tag put_details_kept"]}
            }

            db.session.expire_all()
            unchanged = db.session.query(Tag).filter(Tag.id == tag_id).one()
            assert unchanged.name == "put_details_kept"
            assert unchanged.description == "admin description"
        finally:
            db.session.query(Tag).filter(Tag.id == tag_id).delete()
            db.session.commit()

    def test_put_tag_duplicate_name(self):
        """
        Tag API: renaming a tag to a name that is taken returns a 422.
        """
        self.login(ADMIN_USERNAME)
        first = Tag(name="put_duplicate_first", type=TagType.custom)
        second = Tag(name="put_duplicate_second", type=TagType.custom)
        db.session.add_all([first, second])
        db.session.commit()
        first_id, second_id = first.id, second.id

        try:
            rv = self.client.put(
                f"api/v1/tag/{second_id}", json={"name": "put_duplicate_first"}
            )
            assert rv.status_code == 422
            assert rv.json == {"message": "Tag could not be updated."}
            db.session.expire_all()
            assert (
                db.session.query(Tag).filter(Tag.id == second_id).one().name
                == "put_duplicate_second"
            )
        finally:
            db.session.query(Tag).filter(Tag.id.in_([first_id, second_id])).delete(
                synchronize_session=False
            )
            db.session.commit()

    def test_post_tag_existing_name_keeps_description(self):
        """
        Tag API: posting a name that already exists reuses the tag. Its
        description changes only for an admin or the tag's creator, on both
        ``POST /api/v1/tag/`` and ``POST /api/v1/tag/bulk_create``.
        """
        tag = Tag(
            name="post_details_kept",
            description="admin description",
            type=TagType.custom,
            created_by_fk=self.get_user(ADMIN_USERNAME).id,
        )
        db.session.add(tag)
        db.session.commit()
        tag_id = tag.id

        def description() -> str:
            db.session.expire_all()
            return db.session.query(Tag).filter(Tag.id == tag_id).one().description

        try:
            self.login(GAMMA_USERNAME)
            rv = self.client.post(
                "api/v1/tag/",
                json={"name": "post_details_kept", "description": "gamma description"},
            )
            assert rv.status_code == 201
            assert description() == "admin description"

            rv = self.client.post(
                "api/v1/tag/bulk_create",
                json={"tags": [{"name": "post_details_kept"}]},
            )
            assert rv.status_code == 200
            assert description() == "admin description"

            self.logout()
            self.login(ADMIN_USERNAME)
            rv = self.client.post(
                "api/v1/tag/",
                json={"name": "post_details_kept", "description": "new description"},
            )
            assert rv.status_code == 201
            assert description() == "new description"

            # Without a description in the request, the admin (who is also
            # the creator here) keeps the existing one on all three routes.
            rv = self.client.post(
                "api/v1/tag/bulk_create",
                json={"tags": [{"name": "post_details_kept"}]},
            )
            assert rv.status_code == 200
            assert description() == "new description"

            rv = self.client.post("api/v1/tag/", json={"name": "post_details_kept"})
            assert rv.status_code == 201
            assert description() == "new description"

            rv = self.client.put(
                f"api/v1/tag/{tag_id}", json={"name": "post_details_kept"}
            )
            assert rv.status_code == 200
            assert description() == "new description"
        finally:
            db.session.query(Tag).filter(Tag.id == tag_id).delete()
            db.session.commit()

    def test_put_tag_unknown_object_type(self):
        """
        Tag API: an unknown object type in ``objects_to_tag`` returns a 422
        that names the value.
        """
        self.login(ADMIN_USERNAME)
        tag = Tag(name="put_bad_object_type", type=TagType.custom)
        db.session.add(tag)
        db.session.commit()
        tag_id = tag.id

        try:
            rv = self.client.put(
                f"api/v1/tag/{tag_id}",
                json={
                    "name": "put_bad_object_type",
                    "objects_to_tag": [["not_a_type", 1]],
                },
            )
            assert rv.status_code == 422
            assert rv.json == {
                "message": {"objects_to_tag": ["invalid object type not_a_type"]}
            }
        finally:
            db.session.query(Tag).filter(Tag.id == tag_id).delete()
            db.session.commit()

    def test_put_tag_not_found(self):
        self.login(ADMIN_USERNAME)
        existing_ids = [tag_id for (tag_id,) in db.session.query(Tag.id).all()]
        non_existent_id = max(existing_ids, default=0) + 1
        rv = self.client.put(
            f"api/v1/tag/{non_existent_id}",
            json={"name": "missing", "description": "x"},
        )
        assert rv.status_code == 404
        assert rv.json == {"message": "Not found"}

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_post_bulk_tag(self):
        self.login(ADMIN_USERNAME)
        uri = "api/v1/tag/bulk_create"
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "World Bank's Data")
            .first()
        )
        chart = db.session.query(Slice).first()
        tags = ["tag1", "tag2", "tag3"]
        rv = self.client.post(
            uri,
            json={
                "tags": [
                    {
                        "name": "tag1",
                        "objects_to_tag": [
                            ["dashboard", dashboard.id],
                            ["chart", chart.id],
                        ],
                    },
                    {
                        "name": "tag2",
                        "objects_to_tag": [["dashboard", dashboard.id]],
                    },
                    {
                        "name": "tag3",
                        "objects_to_tag": [["chart", chart.id]],
                    },
                ]
            },
        )

        assert rv.status_code == 200

        result = TagDAO.get_tagged_objects_by_tag_names(tags, ["dashboard"])
        assert len(result) == 1

        result = TagDAO.get_tagged_objects_by_tag_names(tags, ["chart"])
        assert len(result) == 1

        tagged_objects = (
            db.session.query(TaggedObject)
            .join(Tag)
            .filter(
                TaggedObject.object_id == dashboard.id,
                TaggedObject.object_type == ObjectType.dashboard,
                Tag.type == TagType.custom,
                Tag.name.in_(tags),
            )
        )
        assert tagged_objects.count() == 2

        tagged_objects = (
            db.session.query(TaggedObject)
            .join(Tag)
            .filter(
                TaggedObject.object_id == chart.id,
                TaggedObject.object_type == ObjectType.chart,
                Tag.type == TagType.custom,
                Tag.name.in_(tags),
            )
        )
        assert tagged_objects.count() == 2

    def test_post_bulk_tag_missing_name_400(self):
        self.login(ADMIN_USERNAME)
        uri = "api/v1/tag/bulk_create"
        rv = self.client.post(uri, json={"tags": [{"description": "no name"}]})

        assert rv.status_code == 400

    def test_post_bulk_tag_name_only(self):
        self.login(ADMIN_USERNAME)
        uri = "api/v1/tag/bulk_create"
        rv = self.client.post(uri, json={"tags": [{"name": "bulk_name_only"}]})

        assert rv.status_code == 200
        tag = (
            db.session.query(Tag)
            .filter(Tag.name == "bulk_name_only", Tag.type == TagType.custom)
            .one_or_none()
        )
        assert tag is not None

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_post_bulk_tag_skipped_tags_perm(self):
        alpha = self.get_user("alpha")
        self.insert_dashboard("titletag", "slugtag", [alpha.id])
        self.login(ALPHA_USERNAME)
        uri = "api/v1/tag/bulk_create"
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "World Bank's Data")
            .first()
        )
        alpha_dash = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "titletag")
            .first()
        )
        chart = db.session.query(Slice).first()
        rv = self.client.post(
            uri,
            json={
                "tags": [
                    {
                        "name": "tag1",
                        "objects_to_tag": [
                            ["dashboard", alpha_dash.id],
                        ],
                    },
                    {
                        "name": "tag2",
                        "objects_to_tag": [["dashboard", dashboard.id]],
                    },
                    {
                        "name": "tag3",
                        "objects_to_tag": [["chart", chart.id]],
                    },
                ]
            },
        )

        assert rv.status_code == 200
        result = rv.json["result"]
        # Alpha owns only alpha_dash, so only that is tagged; the World Bank
        # dashboard and chart it does not own are skipped (objects the caller
        # cannot modify are not tagged, including via the bulk-create path).
        assert len(result["objects_tagged"]) == 1
        assert len(result["objects_skipped"]) == 2

    def test_create_tag_mysql_compatibility(self) -> None:
        """
        Test creating a tag via API to ensure MySQL compatibility.

        This test verifies the fix for issue #32484 where tag creation
        failed with MySQL due to Markup objects being used instead of strings.
        """

        self.login(ADMIN_USERNAME)

        tag_name = "mysql-fix-verification-20251111"
        uri = "api/v1/tag/"

        # Create a tag via the API (tags can only be created with objects_to_tag)
        # So we'll create a simple tag and verify it in the database
        data = {
            "name": tag_name,
            "description": "Test tag for MySQL compatibility verification",
            "objects_to_tag": [],  # Empty list is acceptable
        }

        rv = self.client.post(uri, json=data)

        # Should succeed without SQL errors (201 for created or 200 for success)
        assert rv.status_code in [
            200,
            201,
        ], f"Tag creation should succeed, got {rv.status_code}"

        # Query the database to verify the tag was created correctly
        created_tag = db.session.query(Tag).filter_by(name=tag_name).first()
        assert created_tag is not None, "Tag should exist in database"

        # Critical check: ensure the tag name is a plain string, not Markup
        assert isinstance(created_tag.name, str), "Tag name should be a plain string"
        assert not isinstance(created_tag.name, Markup), (
            "Tag name should NOT be a Markup object"
        )
        assert created_tag.name.__class__ is str, "Tag name should be exactly str type"
        assert created_tag.name == tag_name, "Tag name should match the input"

        # Cleanup
        db.session.delete(created_tag)
        db.session.commit()

    def test_bulk_create_and_update_skip_inaccessible_objects(self):
        """A non-editor with the Tag write permission must not create tag
        relationships on a dashboard they cannot access, via either bulk_create
        or PUT /tag/<id>. The single-object path already enforced this; these two
        paths must too (object is looked up bypassing the access base filter, so
        an inaccessible object is checked instead of silently passing through)."""
        admin = self.get_user(ADMIN_USERNAME)
        victim = Dashboard(
            dashboard_title="tag_access_victim_dashboard",
            slug="tag-access-victim",
            published=False,
            editors=subjects_from_users([admin]),
        )
        db.session.add(victim)
        db.session.commit()
        vid = victim.id

        self.login(GAMMA_USERNAME)

        # bulk_create must skip the inaccessible dashboard.
        self.client.post(
            "api/v1/tag/bulk_create",
            json={
                "tags": [
                    {"name": "tag_access_bulk", "objects_to_tag": [["dashboard", vid]]}
                ]
            },
        )
        bulk_rows = (
            db.session.query(TaggedObject)
            .join(Tag)
            .filter(TaggedObject.object_id == vid, Tag.name == "tag_access_bulk")
            .count()
        )
        assert bulk_rows == 0, "bulk_create tagged a dashboard the user cannot access"

        # PUT /tag/<id> must skip the inaccessible dashboard too. Create the tag
        # without a (denied) relationship first, then attempt to attach the victim.
        # The Gamma user is the tag's creator, so the update itself is allowed
        # and only the object is skipped.
        put_tag = Tag(
            name="tag_access_put",
            type=TagType.custom,
            created_by_fk=self.get_user(GAMMA_USERNAME).id,
        )
        db.session.add(put_tag)
        db.session.commit()
        put_tag_id = put_tag.id
        rv = self.client.put(
            f"api/v1/tag/{put_tag_id}",
            json={"name": "tag_access_put", "objects_to_tag": [["dashboard", vid]]},
        )
        assert rv.status_code == 200
        put_rows = (
            db.session.query(TaggedObject)
            .filter(TaggedObject.object_id == vid, TaggedObject.tag_id == put_tag_id)
            .count()
        )
        assert put_rows == 0, "tag update tagged a dashboard the user cannot access"

        # Cleanup
        db.session.query(TaggedObject).filter(
            TaggedObject.tag_id.in_(
                db.session.query(Tag.id).filter(
                    Tag.name.in_(["tag_access_bulk", "tag_access_put"])
                )
            )
        ).delete(synchronize_session=False)
        db.session.query(Tag).filter(
            Tag.name.in_(["tag_access_bulk", "tag_access_put"])
        ).delete(synchronize_session=False)
        db.session.query(Dashboard).filter(Dashboard.id == vid).delete()
        db.session.commit()
