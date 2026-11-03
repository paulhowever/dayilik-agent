"""Database: nested transactions on two databases stay two transactions."""

import pytest

from planner.db import Database


@pytest.fixture
async def two_dbs():
    a, b = Database(":memory:"), Database(":memory:")
    await a.connect()
    await b.connect()
    yield a, b
    await a.close()
    await b.close()


async def test_a_transaction_inside_another_database_begins_and_locks(two_dbs):
    a, b = two_dbs
    async with a.transaction():
        assert a.conn.in_transaction and a._lock.locked()
        async with b.transaction():
            assert b.conn.in_transaction
            assert b._lock.locked()
        assert not b.conn.in_transaction and not b._lock.locked()
        assert a.conn.in_transaction


async def test_rolling_back_the_inner_database_leaves_the_outer_alone(two_dbs):
    a, b = two_dbs
    await a.execute("CREATE TABLE t (x INTEGER)")
    await b.execute("CREATE TABLE t (x INTEGER)")
    async with a.transaction():
        await a.execute("INSERT INTO t VALUES (1)")
        with pytest.raises(RuntimeError):
            async with b.transaction():
                await b.execute("INSERT INTO t VALUES (2)")
                raise RuntimeError("boom")
    assert await a.fetchval("SELECT COUNT(*) FROM t") == 1
    assert await b.fetchval("SELECT COUNT(*) FROM t") == 0


async def test_nested_transaction_on_the_same_database_joins(db):
    async with db.transaction():
        async with db.transaction():
            assert db.conn.in_transaction
        assert db.conn.in_transaction
    assert not db.conn.in_transaction


async def test_a_failed_commit_rolls_back_and_the_next_transaction_works(tmp_path):
    db = Database(str(tmp_path / "x.db"), core=False)
    await db.connect()
    try:
        await db.execute("CREATE TABLE p (id INTEGER PRIMARY KEY)")
        await db.execute("CREATE TABLE c (pid INTEGER REFERENCES p(id) DEFERRABLE INITIALLY DEFERRED)")
        with pytest.raises(Exception, match="FOREIGN KEY"):
            async with db.transaction():
                await db.execute("INSERT INTO c VALUES (42)")  # the deferred check fails at COMMIT
        assert not db.conn.in_transaction
        async with db.transaction():
            await db.execute("INSERT INTO p VALUES (1)")
        assert await db.fetchval("SELECT count(*) FROM c") == 0
        assert await db.fetchval("SELECT count(*) FROM p") == 1
    finally:
        await db.close()


async def test_a_rollback_that_fails_does_not_hide_the_error(db):
    with pytest.raises(ValueError, match="boom"):
        async with db.transaction():
            await db.conn.execute("ROLLBACK")  # the transaction is already gone when the error comes
            raise ValueError("boom")
    async with db.transaction():
        pass
