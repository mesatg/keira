from keira.dataset.generate import PROMPT_PREFIX
from keira.dataset.scenes import all_scenes, dataset_scenes, extra_scenes


def test_extra_batch_numbers_follow_first_batch():
    assert len(extra_scenes()) == 12
    assert all_scenes()[:36] == dataset_scenes()
    assert all_scenes()[36:48] == extra_scenes()


def test_extra_batch_avoids_signage_and_prints():
    risky = ("sidewalk", "mural", "store", "boutique", "shop", "boulevard", "tee", "print", "logo")
    for s in extra_scenes():
        text = f"{s.setting} {s.outfit}".lower()
        assert not any(word in text for word in risky), text


def test_prompt_prefix_forbids_copying_text():
    assert "do not copy any text" in PROMPT_PREFIX
