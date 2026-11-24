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


def test_pov_prompt_has_no_trigger_traits_earrings_or_expression():
    c = load_character()
    s = Scene(setting="sunny kitchen", outfit="her hands in an oversized cream knit sleeve",
              lighting="soft window light", framing="close-up of a coffee mug",
              expression="EXPR", earrings="EARR", keira_visible=False)
    p = build_prompt(c, s, use_trigger=True)
    assert p.startswith("first-person POV smartphone photo, no face visible, close-up of a coffee mug")
    assert c.trigger_word not in p
    for t in c.fixed_traits:
        assert t not in p
    assert "EXPR" not in p and "EARR" not in p
    assert "oversized cream knit sleeve" in p and "sunny kitchen" in p
    assert p.endswith(c.safety_suffix) and c.style_suffix in p


def test_expression_comes_right_after_trigger():
    c = load_character()
    s = Scene(setting="s", outfit="o", lighting="l", framing="f", expression="bored, no smile")
    p = build_prompt(c, s, use_trigger=True)
    assert p.startswith("photo of k3ira woman, facial expression: bored, no smile")


def test_makeup_in_prompt():
    c = load_character()
    s = Scene(setting="s", outfit="o", lighting="l", framing="f", expression="e", makeup="black winged eyeliner, plum lips")
    assert "black winged eyeliner, plum lips" in build_prompt(c, s, use_trigger=True)
    assert Scene(setting="s", outfit="o", lighting="l", framing="f", expression="e").makeup == "natural minimal makeup"


def test_amateur_capture_adds_snapshot_hint_but_no_blur_words():
    c = load_character()
    s = Scene(setting="s", outfit="o", lighting="l", framing="f", expression="e", capture="motion_blur")
    p = build_prompt(c, s, use_trigger=True)
    assert "amateur" in p
    assert "blur" not in p  # blur is added after QA, the render itself stays sharp
    clean = build_prompt(c, Scene(setting="s", outfit="o", lighting="l", framing="f", expression="e"), use_trigger=True)
    assert "amateur" not in clean


def test_selfie_framing_puts_camera_hint_first():
    c = load_character()
    s = Scene(setting="grocery aisle", outfit="hoodie", lighting="fluorescent",
              framing="selfie at arm's length in the aisle", expression="smirk")
    p = build_prompt(c, s, use_trigger=True)
    assert p.startswith("photo of k3ira woman, close-up selfie she takes herself")


def test_mirror_selfie_hint_and_no_hint_for_friend_shot():
    c = load_character()
    mirror = Scene(setting="gym", outfit="set", lighting="bright", framing="mirror selfie", expression="calm")
    assert "phone clearly visible in the reflection" in build_prompt(c, mirror, use_trigger=False)
    friend = mirror.model_copy(update={"framing": "candid photo taken by her friend"})
    assert "selfie" not in build_prompt(c, friend, use_trigger=False)


def test_gesture_hint_for_pov_and_selfie():
    c = load_character()
    pov = Scene(setting="taco table", outfit="", lighting="night", keira_visible=False,
                framing="POV top-down of the plate, one hand making a peace sign at the edge", expression="")
    assert "index and middle fingers raised in a V" in build_prompt(c, pov, use_trigger=False)
    selfie = Scene(setting="cafe", outfit="tee", lighting="day", framing='selfie with an "OK" sign', expression="grin")
    assert "thumb and index finger touching in a circle" in build_prompt(c, selfie, use_trigger=False)


def test_mirror_selfie_shows_the_mirror_frame():
    c = load_character()
    s = Scene(setting="entryway", outfit="coat", lighting="day", framing="full-body mirror selfie", expression="calm")
    assert "mirror's frame and edge clearly visible" in build_prompt(c, s, use_trigger=False)


def test_selfie_hint_never_names_the_phone():
    from keira.character import SELFIE_HINT

    assert "phone" not in SELFIE_HINT.replace("no phone visible", "")
    assert "cut off by the frame" in SELFIE_HINT and "no phone visible" in SELFIE_HINT
