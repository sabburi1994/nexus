from __future__ import annotations

from typing import Any

import pytest

from nexus.api.app import InMemoryDbSession, NexusApp


class Record:
    def __init__(self, **values: Any) -> None:
        self.__dict__.update(values)


class User(Record):
    pass


class Admin(User):
    pass


class Invoice(Record):
    pass


@pytest.fixture
def data() -> Any:
    db = InMemoryDbSession()
    objects = {
        "ann": User(name="ann", team="x", age=30),
        "bill": Invoice(name="ann", team="x"),
        "bob": User(name="bob", team="x", age=40),
        "root": Admin(name="root", team="y", age=30),
        "bare": User(name="bare"),
    }
    for o in objects.values():
        db.add(o)
    db.commit()
    return db, objects


def test_query_respects_the_class(data: Any) -> None:
    db, o = data
    assert db.query(User).all() == [o["ann"], o["bob"], o["root"], o["bare"]]
    assert db.query(Admin).all() == [o["root"]] and db.query(Invoice).first() is o["bill"]
    assert db.query(None).all() == list(o.values())
    assert db.query(int).all() == [] and db.query(int).first() is None


def test_filters_must_all_match(data: Any) -> None:
    db, o = data
    assert db.query(User).filter_by(name="bob").first() is o["bob"]
    assert db.query(User).filter_by(team="x").all() == [o["ann"], o["bob"]]
    assert db.query(User).filter_by(team="x", age=30).all() == [o["ann"]]
    assert db.query(User).filter_by(name="ann", age=40).first() is None
    assert db.query(None).filter_by(name="ann").all() == [o["ann"], o["bill"]]


def test_missing_attribute_does_not_match(data: Any) -> None:
    db, o = data
    assert db.query(User).filter_by(email="a").all() == []
    assert db.query(User).filter_by(age=None).all() == [] and db.query(User).filter_by(email=None).first() is None
    db.add(User(name="nil", age=None))
    assert [u.name for u in db.query(User).filter_by(age=None).all()] == ["nil"]


def test_filters_chain_without_changing_the_earlier_query(data: Any) -> None:
    db, o = data
    base = db.query(User)
    team = base.filter_by(team="x")
    assert team.filter_by(age=40).all() == [o["bob"]]
    assert team.filter_by(age=30).all() == [o["ann"]]
    assert team.all() == [o["ann"], o["bob"]] and len(base.all()) == 4


def test_empty_store_and_app_session() -> None:
    app, db = NexusApp()
    assert isinstance(db, InMemoryDbSession) and app.db is db
    assert db.query(User).first() is None and db.query(None).all() == []
    u = User(name="u")
    db.add(u)
    db.rollback()
    assert type(db.query(User).all()) is list and db.query(User).all() == [u]
