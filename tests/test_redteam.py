"""The red-team catalogue as a test: every attack stopped, every testable defence proven."""
from research import redteam


def test_every_attack_is_stopped_and_each_defence_is_load_bearing():
    rows = redteam.run_all()
    assert all(r["stopped"] for r in rows), [r for r in rows if not r["stopped"]]
    assert all(r["mutation_proves_defence"] for r in rows if r["mutation_proves_defence"] is not None), \
        [r for r in rows if r["mutation_proves_defence"] is False]
