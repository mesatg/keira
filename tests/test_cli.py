from datetime import datetime

from fakes import FakeGateway

import keira.cli as cli
from keira.cli import main
from keira.lora import LoraInfo


def _lora():
    return LoraInfo(url="https://l", trigger_word="k3ira", trained_at=datetime.now(), image_count=20)


def _env(monkeypatch, tmp_path, key="x"):
    monkeypatch.setenv("FAL_KEY", key)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


def test_cli_select_bad_input_exits_2(capsys, tmp_path, monkeypatch):
    _env(monkeypatch, tmp_path)
    assert main(["dataset", "select", "abc"]) == 2
    assert "abc" in capsys.readouterr().err


def test_cli_select_needs_no_key(capsys, tmp_path, monkeypatch):
    _env(monkeypatch, tmp_path, key="")
    assert main(["dataset", "select", "1"]) == 2
    err = capsys.readouterr().err
    assert "FAL_KEY" not in err and "not available" in err


def test_cli_without_key_exits_2(capsys, monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, key="")
    assert main(["dataset", "generate"]) == 2
    assert "FAL_KEY" in capsys.readouterr().err


def test_cli_render_without_lora_exits_2(capsys, monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "LORA_FILE", tmp_path / "missing.json")
    assert main(["render", "--setting", "s", "--outfit", "o"]) == 2
    assert "keira lora train" in capsys.readouterr().err


def test_cli_render_end_to_end_with_fake_gateway(capsys, monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [False]}])
    monkeypatch.setattr(cli, "_make_gateway", lambda settings: gw)
    monkeypatch.setattr(cli, "load_lora", lambda path: _lora())
    code = main(["render", "--setting", "cafe", "--outfit", "coat", "--earrings", "pearls"])
    assert code == 0
    assert "spent so far: $0.04" in capsys.readouterr().out
    assert len(list((tmp_path / "renders").glob("*.png"))) == 1
    assert "pearls" in gw.calls[0][1]["prompt"]


def test_cli_nsfw_render_exits_2_and_reports_spend(capsys, monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [True]}])
    monkeypatch.setattr(cli, "_make_gateway", lambda settings: gw)
    monkeypatch.setattr(cli, "load_lora", lambda path: _lora())
    assert main(["render", "--setting", "s", "--outfit", "o"]) == 2
    cap = capsys.readouterr()
    assert "nsfw" in cap.err and "spent so far" in cap.out
    assert not (tmp_path / "renders").exists() or not list((tmp_path / "renders").iterdir())


def test_cli_oserror_is_user_facing(capsys, monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "_make_gateway", lambda settings: FakeGateway())

    def boom(*a, **k):
        raise PermissionError("cannot write lora.json")

    monkeypatch.setattr(cli, "train_lora", boom)
    assert main(["lora", "train"]) == 2
    captured = capsys.readouterr()
    assert "cannot write lora.json" in captured.err
    assert "training" in captured.out and "spent so far" in captured.out


def test_cli_day_run_without_anthropic_key_exits_2(capsys, monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert main(["day", "run", "--date", "2026-10-26"]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_cli_day_run_bad_date_exits_2(capsys, monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(cli, "_make_claude", lambda settings: object())
    monkeypatch.setattr(cli, "load_lora", lambda path: _lora())
    assert main(["day", "run", "--date", "26/10/2026"]) == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err


def test_cli_budget_needs_no_keys(capsys, monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, key="")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert main(["budget"]) == 0
    out = capsys.readouterr().out
    assert "today: $0.00" in out and "this month: $0.00" in out


def test_cli_week_plan_blocked_by_cap(capsys, monkeypatch, tmp_path):
    import json
    from datetime import timezone

    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    ts = datetime(2026, 10, 26, 18, 0, tzinfo=timezone.utc).isoformat()
    (tmp_path / "ledger.jsonl").write_text(json.dumps({"ts": ts, "usd": 4.99}) + "\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_make_claude", lambda settings: object())
    assert main(["week", "plan", "--date", "2026-10-26"]) == 2
    assert "budget cap" in capsys.readouterr().err
