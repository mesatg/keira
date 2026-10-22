from keira.character import Scene, build_prompt, load_character


def test_load_character_reads_keira():
    c = load_character()
    assert c.name == "Keira" and c.full_name == "Keira Han" and c.trigger_word == "k3ira"


def test_prompt_contains_fixed_traits_and_scene():
    c = load_character()
    s = Scene(setting="Santa Monica pier", outfit="white linen shirt", lighting="golden hour",
              framing="medium shot", expression="laughing")
    p = build_prompt(c, s, use_trigger=False)
    for t in c.fixed_traits:
        assert t in p
    assert "Santa Monica pier" in p and "white linen shirt" in p
    assert p.endswith(c.safety_suffix)
    assert "k3ira" not in p


def test_prompt_with_trigger_starts_with_trigger():
    c = load_character()
    s = Scene(setting="a", outfit="b", lighting="c", framing="d", expression="e")
    assert build_prompt(c, s, use_trigger=True).startswith("photo of k3ira woman")
