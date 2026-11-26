from datetime import datetime

import pytest
from fakes import FakeGateway

from keira import fal_gateway
from keira.character import Scene, load_character
from keira.fal_gateway import GatewayError
from keira.lora import LoraInfo
from keira.render import render

SCENE = Scene(setting="s", outfit="o", lighting="l", framing="f", expression="e")


def _lora():
    return LoraInfo(url="https://l", trigger_word="k3ira", trained_at=datetime.now(), image_count=20)


def test_render_uses_lora_and_trigger(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [False]}])
    p = render(gw, load_character(), _lora(), SCENE, tmp_path / "x.png")
    kind, args = gw.calls[0]
    assert kind == "lora_render"
    assert args["loras"] == [{"path": "https://l", "scale": 1.0}]
    assert args["prompt"].startswith("photo of k3ira woman")
    assert args["enable_safety_checker"] is True
    assert p.exists() and not list(tmp_path.glob("*.part"))


def test_render_nsfw_raises_and_downloads_nothing(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [True]}])
    with pytest.raises(GatewayError, match="nsfw"):
        render(gw, load_character(), _lora(), SCENE, tmp_path / "x.png")
    assert list(tmp_path.iterdir()) == []


def test_render_malformed_result(tmp_path):
    gw = FakeGateway(results=[{}])
    with pytest.raises(GatewayError, match="malformed"):
        render(gw, load_character(), _lora(), SCENE, tmp_path / "x.png")


def test_render_passes_image_size(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [False]}])
    render(gw, load_character(), _lora(), SCENE, tmp_path / "x.png", image_size="portrait_16_9")
    assert gw.calls[0][1]["image_size"] == "portrait_16_9"


def test_render_nsfw_is_a_dedicated_refusal(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [True]}])
    with pytest.raises(fal_gateway.NsfwRefused) as caught:
        render(gw, load_character(), _lora(), SCENE, tmp_path / "x.png")
    assert isinstance(caught.value, GatewayError) and str(caught.value) == "nsfw"


def test_render_lora_scale_can_be_lowered(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [False]}])
    render(gw, load_character(), _lora(), SCENE, tmp_path / "x.png", lora_scale=0.75)
    assert gw.calls[0][1]["loras"] == [{"path": "https://l", "scale": 0.75}]
