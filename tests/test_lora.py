import json
import zipfile
from datetime import timezone

import pytest
from fakes import FakeGateway

from keira.fal_gateway import GatewayError
from keira.lora import LoraInfo, load_lora, train_lora


def make_pairs(directory, count, captions=True):
    directory.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        (directory / f"keira_{i:02d}.png").write_bytes(b"png")
        if captions:
            (directory / f"keira_{i:02d}.txt").write_text(f"k3ira photo {i}", encoding="utf-8")


OK = {"diffusers_lora_file": {"url": "https://fal/lora.safetensors"}}


def test_train_refuses_wrong_count(tmp_path):
    make_pairs(tmp_path / "a", 14)
    make_pairs(tmp_path / "b", 31)
    gw = FakeGateway()
    with pytest.raises(ValueError, match="15"):
        train_lora(gw, tmp_path / "a", "k3ira", tmp_path / "l.json")
    with pytest.raises(ValueError, match="30"):
        train_lora(gw, tmp_path / "b", "k3ira", tmp_path / "l.json")
    assert gw.calls == []


def test_train_requires_captions(tmp_path):
    make_pairs(tmp_path / "t", 20)
    (tmp_path / "t" / "keira_03.txt").unlink()
    with pytest.raises(ValueError, match="keira_03"):
        train_lora(FakeGateway(), tmp_path / "t", "k3ira", tmp_path / "l.json")


def test_train_zips_uploads_and_records(tmp_path):
    make_pairs(tmp_path / "t", 20)
    gw = FakeGateway(results=[OK])
    uploaded = {}
    original = gw.upload

    def spy(path):
        uploaded["names"] = sorted(zipfile.ZipFile(path).namelist())
        uploaded["parent"] = path.parent
        return original(path)

    gw.upload = spy
    info = train_lora(gw, tmp_path / "t", "k3ira", tmp_path / "l.json")
    kind, args = gw.calls[-1]
    assert kind == "lora_train" and args["trigger_word"] == "k3ira" and "images_data_url" in args
    assert args["steps"] == 1000 and args["create_masks"] is True
    assert info.url.endswith("lora.safetensors") and info.image_count == 20
    assert info.trained_at.tzinfo is not None
    assert info.trained_at.utcoffset() == timezone.utc.utcoffset(None)
    assert load_lora(tmp_path / "l.json") == info
    assert len(uploaded["names"]) == 40
    assert uploaded["parent"] != tmp_path / "t"
    assert not uploaded["parent"].exists()
    assert not list((tmp_path / "t").glob("*.zip"))
    assert not list(tmp_path.glob("*.tmp"))


def test_train_unexpected_result_names_keys(tmp_path):
    make_pairs(tmp_path / "t", 20)
    gw = FakeGateway(results=[{"something_else": "req-abc123"}])
    with pytest.raises(GatewayError, match="unexpected training result.*something_else.*req-abc123"):
        train_lora(gw, tmp_path / "t", "k3ira", tmp_path / "l.json")
    assert not (tmp_path / "l.json").exists()


def test_load_lora_missing(tmp_path):
    with pytest.raises(FileNotFoundError, match="keira lora train"):
        load_lora(tmp_path / "nope.json")


def test_saved_file_is_utf8_json_in_new_dir(tmp_path):
    make_pairs(tmp_path / "t", 15)
    target = tmp_path / "models" / "l.json"
    train_lora(FakeGateway(results=[OK]), tmp_path / "t", "k3ira", target)
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["image_count"] == 15 and isinstance(LoraInfo(**data), LoraInfo)


def test_existing_lora_blocks_retrain_unless_forced(tmp_path):
    make_pairs(tmp_path / "t", 20)
    target = tmp_path / "l.json"
    train_lora(FakeGateway(results=[OK]), tmp_path / "t", "k3ira", target)
    gw = FakeGateway(results=[{"diffusers_lora_file": {"url": "https://fal/new.safetensors"}}])
    with pytest.raises(FileExistsError, match="--force"):
        train_lora(gw, tmp_path / "t", "k3ira", target)
    assert gw.calls == []
    info = train_lora(gw, tmp_path / "t", "k3ira", target, force=True)
    assert load_lora(target).url.endswith("new.safetensors") and info == load_lora(target)


def test_train_prints_lora_url_to_stderr(tmp_path, capsys):
    make_pairs(tmp_path / "t", 20)
    train_lora(FakeGateway(results=[OK]), tmp_path / "t", "k3ira", tmp_path / "l.json")
    assert "trained LoRA: https://fal/lora.safetensors" in capsys.readouterr().err
