"""Unit and adversarial tests for SQLite MemoryStore persistence & safety."""

from src.core.memory_store import MemoryStore


def test_routines_persist_across_reopen_and_delete(tmp_path):
    db_file = str(tmp_path / "memory.db")
    store = MemoryStore(db_path=db_file)

    ok, msg = store.save_routine("Work Mode!", "open kitty and snap firefox right")
    assert ok is True
    assert "work mode" in msg

    # Lookup works with exact trigger or "run work mode"
    r1 = store.get_routine("work mode")
    r2 = store.get_routine("run my work mode")
    assert r1 is not None and r2 is not None
    assert r1.command_chain == "open kitty and snap firefox right"
    store.close()

    # Re-open from disk -> still present
    reopened = MemoryStore(db_path=db_file)
    listed = reopened.list_routines()
    assert len(listed) == 1
    assert listed[0].trigger == "work mode"

    ok_del, _ = reopened.delete_routine("work mode")
    assert ok_del is True
    assert reopened.get_routine("work mode") is None
    reopened.close()


def test_rejects_reserved_self_referential_and_sql_injection_inputs(tmp_path):
    store = MemoryStore(db_path=str(tmp_path / "memory.db"))

    # Reserved commands & short/self-referential triggers rejected
    for bad_trig, chain in (
        ("cancel", "open notepad"),
        ("yes", "close firefox"),
        ("ab", "open kitty"),
        ("study mode", "study mode"),
        ("empty", "   "),
    ):
        ok, _ = store.save_routine(bad_trig, chain)
        assert ok is False

    # SQL-injection-like trigger treated strictly as parameterized data
    inj = "mode'; DROP TABLE routines; --"
    ok_inj, _ = store.save_routine(inj, "what time is it")
    assert ok_inj is True
    assert len(store.list_routines()) == 1

    # Facts round-trip cleanly
    ok_f, _ = store.set_fact("favorite editor", "kwrite")
    assert ok_f is True
    assert store.get_fact("favorite editor") == "kwrite"
    store.close()
