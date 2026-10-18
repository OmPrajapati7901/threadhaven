from threadhaven_db.ids import new_id

CALLS = 1_000


def test_new_ids_are_unique_and_sort_in_creation_order() -> None:
    ids = [new_id() for _ in range(CALLS)]
    assert len(set(ids)) == CALLS
    assert sorted(ids) == ids
    assert all(value.version == 7 for value in ids)
