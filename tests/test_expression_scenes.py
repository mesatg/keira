from keira.dataset.expression_scenes import expression_scenes
from keira.dataset.scenes import all_scenes


def test_expression_batch_numbers_49_to_78():
    assert len(expression_scenes()) == 30
    assert all_scenes()[48:] == expression_scenes()
    assert len({s.expression for s in expression_scenes()}) == 30


def test_expression_batch_has_no_signage_or_prints():
    risky = ("sign", "logo", "print", "tee with")
    for s in expression_scenes():
        assert not any(w in f"{s.setting} {s.outfit}".lower() for w in risky)
