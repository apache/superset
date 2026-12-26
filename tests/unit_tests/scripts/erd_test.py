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
"""Tests for the ERD generator and its PlantUML template."""

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import jinja2
import pytest
from sqlalchemy import Column, ForeignKey, Integer, String, Table
from sqlalchemy.orm import DeclarativeBase, relationship

from scripts.erd.erd import introspect_models, introspect_sqla_model


def test_keys_and_relationship_columns_in_plantuml() -> None:
    class Base(DeclarativeBase):
        pass

    class Author(Base):
        __tablename__ = "author"
        id = Column(Integer, primary_key=True)
        name = Column(String)

    class Article(Base):
        __tablename__ = "article"
        id = Column(Integer, primary_key=True)
        author_id = Column(Integer, ForeignKey("author.id"))
        editor_id = Column(Integer, ForeignKey("author.id"))
        author = relationship(Author, foreign_keys=[author_id])
        editor = relationship(Author, foreign_keys=[editor_id])

    Base.registry.configure()
    seen: set[str] = set()
    models = [introspect_sqla_model(cls.__mapper__, seen) for cls in (Article, Author)]
    template_dir = Path(__file__).resolve().parents[3] / "scripts" / "erd"
    template = jinja2.Environment(
        loader=jinja2.FileSystemLoader(template_dir), autoescape=True
    ).get_template("erd.template.puml")
    rendered = template.render(data={"Test": models})

    assert "id: INTEGER <<PK>>" in rendered
    assert "name: VARCHAR" in rendered
    assert "name: VARCHAR <<PK>>" not in rendered
    assert "article.author_id = author.id" in rendered
    assert "article.editor_id = author.id" in rendered


def test_relationship_without_column_metadata_still_renders() -> None:
    related = SimpleNamespace(
        persist_selectable=SimpleNamespace(name="other"),
        class_=SimpleNamespace(__name__="Other"),
    )
    rel = SimpleNamespace(
        mapper=related,
        direction=SimpleNamespace(name="MANYTOONE"),
        secondary=None,
    )
    mapper = SimpleNamespace(
        persist_selectable=SimpleNamespace(name="example"),
        class_=SimpleNamespace(__name__="Example"),
        columns=[],
        relationships={"other": rel},
    )
    model = introspect_sqla_model(mapper, set())
    template_dir = Path(__file__).resolve().parents[3] / "scripts" / "erd"
    template = jinja2.Environment(
        loader=jinja2.FileSystemLoader(template_dir), autoescape=True
    ).get_template("erd.template.puml")
    rendered = template.render(data={"Test": [model]})
    assert "example }|--|| other" in rendered


def test_many_to_many_labels_include_the_association_table() -> None:
    class Base(DeclarativeBase):
        pass

    association = Table(
        "membership",
        Base.metadata,
        Column("person_id", Integer, ForeignKey("person.id"), primary_key=True),
        Column("group_id", Integer, ForeignKey("team.id"), primary_key=True),
    )

    class Person(Base):
        __tablename__ = "person"
        id = Column(Integer, primary_key=True)
        teams = relationship("Team", secondary=association, back_populates="people")

    class Team(Base):
        __tablename__ = "team"
        id = Column(Integer, primary_key=True)
        people = relationship(Person, secondary=association, back_populates="teams")

    Base.registry.configure()
    seen: set[str] = set()
    person = introspect_sqla_model(Person.__mapper__, seen)
    team = introspect_sqla_model(Team.__mapper__, seen)
    assert len(person["relationships"]) == 1
    assert not team["relationships"]
    label = person["relationships"][0]["column_label"]
    assert "person.id = membership.person_id" in label
    assert "team.id = membership.group_id" in label
    assert all(field["primary_key"] for field in person["fields"])


def test_introspect_models_uses_fab_model_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Base(DeclarativeBase):
        pass

    class Example(Base):
        __tablename__ = "example"
        id = Column(Integer, primary_key=True)

    Base.registry.configure()
    fab = ModuleType("flask_appbuilder")
    fab.Model = Base  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "flask_appbuilder", fab)

    data = introspect_models()
    assert data["Uncategorized Models"][0]["table_name"] == "example"
    assert data["Uncategorized Models"][0]["fields"][0]["primary_key"]
