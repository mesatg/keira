from fakes import FakeGateway

from keira.character import Scene
from keira.render import needs_reference_render, render_reference


def scene(**kw):
    base = dict(setting="party", outfit="black coat", lighting="night", framing="selfie", expression="serious gaze")
    base.update(kw)
    return Scene(**base)


def test_needs_reference_render_only_for_special_makeup_on_visible_shots():
    assert not needs_reference_render(scene())
    assert needs_reference_render(scene(makeup="black winged eyeliner, plum lips"))
    assert not needs_reference_render(scene(makeup="black winged eyeliner", keira_visible=False))


def test_render_reference_sends_makeup_and_reference(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [False]}])
    out = render_reference(gw, scene(makeup="black winged eyeliner"), "https://ref", tmp_path / "r.png", aspect_ratio="9:16")
    kind, args = gw.calls[0]
    assert kind == "reference_edit" and args["image_url"] == "https://ref" and args["aspect_ratio"] == "9:16"
    assert "black winged eyeliner" in args["prompt"] and "no face paint" in args["prompt"]
    assert out.exists()


def test_render_reference_keeps_body_build(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [False]}])
    render_reference(gw, scene(makeup="plum lips"), "https://ref", tmp_path / "r.png", aspect_ratio="9:16")
    assert "slim build" in gw.calls[0][1]["prompt"]
