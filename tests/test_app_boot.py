import io
import tarfile

from fakes import FakeInstagram, FakeWhatsApp
from fastapi.testclient import TestClient

from keira.app import create_app
from keira.config import Settings

AUTH = {"Authorization": "Bearer adm"}


def make_client(tmp_path, admin_token="adm"):
    settings = Settings(data_dir=tmp_path, admin_token=admin_token, _env_file=None)
    app = create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None, ig=FakeInstagram(), run_day=lambda d: None)
    return TestClient(app)


def make_tar(members: list[tuple[str, bytes | None, bytes | None]]) -> bytes:
    """members: (name, content, type) with type None=file, b'sym' symlink, b'dir' directory."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content, kind in members:
            info = tarfile.TarInfo(name)
            if kind == b"sym":
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tar.addfile(info)
            elif kind == b"dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            else:
                info.size = len(content or b"")
                tar.addfile(info, io.BytesIO(content or b""))
    return buf.getvalue()


def test_health_returns_ok(tmp_path):
    resp = make_client(tmp_path).get("/health")
    assert resp.status_code == 200 and resp.json() == {"ok": True}


def test_privacy_page_is_public(tmp_path):
    resp = make_client(tmp_path).get("/privacy")
    assert resp.status_code == 200 and "Privacy Policy" in resp.text


def test_import_rejects_wrong_token(tmp_path):
    client = make_client(tmp_path)
    body = make_tar([("ledger.jsonl", b"x", None)])
    assert client.post("/admin/import", content=body).status_code == 403
    assert client.post("/admin/import", content=body, headers={"Authorization": "Bearer no"}).status_code == 403
    assert not (tmp_path / "ledger.jsonl").exists()


def test_import_disabled_without_admin_token(tmp_path):
    client = make_client(tmp_path, admin_token="")
    body = make_tar([("ledger.jsonl", b"x", None)])
    assert client.post("/admin/import", content=body, headers={"Authorization": "Bearer "}).status_code == 403


def test_import_extracts_allowed_members(tmp_path):
    client = make_client(tmp_path)
    body = make_tar([
        ("arcs", None, b"dir"),
        ("arcs/2026-10-26.json", b"{}", None),
        ("days/2026-10-26/plan.json", b"{}", None),
        ("./ledger.jsonl", b"L", None),
        ("life_log.jsonl", b"LL", None),
        ("pinned/2026-11-08/post.json", b"[]", None),
    ])
    resp = client.post("/admin/import", content=body, headers=AUTH)
    assert resp.status_code == 200
    assert (tmp_path / "arcs" / "2026-10-26.json").read_bytes() == b"{}"
    assert (tmp_path / "days" / "2026-10-26" / "plan.json").exists()
    assert (tmp_path / "ledger.jsonl").read_bytes() == b"L"
    assert (tmp_path / "life_log.jsonl").read_bytes() == b"LL"
    assert (tmp_path / "pinned" / "2026-11-08" / "post.json").read_bytes() == b"[]"


def test_import_rejects_unsafe_members_and_extracts_nothing(tmp_path):
    client = make_client(tmp_path)
    for bad in [
        ("../x", b"x", None),
        ("arcs/../../x", b"x", None),
        ("/abs/ledger.jsonl", b"x", None),
        ("C:/x/ledger.jsonl", b"x", None),
        ("arcs/link", None, b"sym"),
        (".env", b"SECRET", None),
        ("secrets/ig_token.json", b"x", None),
    ]:
        body = make_tar([("ledger.jsonl", b"ok", None), bad])
        resp = client.post("/admin/import", content=body, headers=AUTH)
        assert resp.status_code == 400, bad
    assert not (tmp_path / "ledger.jsonl").exists()
    assert not (tmp_path.parent / "x").exists()
    assert not (tmp_path / ".env").exists()


def test_import_rejects_non_tar(tmp_path):
    assert make_client(tmp_path).post("/admin/import", content=b"nope", headers=AUTH).status_code == 400


def test_default_app_builds_from_env_without_scheduler(tmp_path, monkeypatch):
    for name, value in {
        "KEIRA_DISABLE_SCHEDULER": "1",
        "DATA_DIR": str(tmp_path),
        "IG_ACCESS_TOKEN": "t",
        "IG_USER_ID": "1",
        "WA_TOKEN": "t",
        "WA_PHONE_NUMBER_ID": "1",
        "WA_TO": "1",
        "ADMIN_TOKEN": "adm",
    }.items():
        monkeypatch.setenv(name, value)
    import keira.app as app_module

    app = app_module.build_default_app()
    with TestClient(app) as client:  # lifespan runs; the scheduler must stay off
        assert client.get("/health").json() == {"ok": True}
    assert app.state.scheduler is None
    assert app_module.__getattr__("app") is app_module.__getattr__("app")


def test_import_rejects_oversized_body_and_header(tmp_path, monkeypatch):
    import keira.app as app_module

    monkeypatch.setattr(app_module, "MAX_BODY", 100)
    client = make_client(tmp_path)
    assert client.post("/admin/import", content=b"x" * 101, headers=AUTH).status_code == 413
    resp = client.post("/admin/import", content=b"x", headers={**AUTH, "Content-Length": "5000"})
    assert resp.status_code in (413, 400)  # server may refuse the mismatched length itself


def test_import_rejects_big_member_and_total(tmp_path, monkeypatch):
    import keira.app as app_module

    client = make_client(tmp_path)
    monkeypatch.setattr(app_module, "MAX_MEMBER", 10)
    body = make_tar([("arcs/a.json", b"x" * 11, None)])
    assert client.post("/admin/import", content=body, headers=AUTH).status_code == 400
    monkeypatch.setattr(app_module, "MAX_MEMBER", 10)
    monkeypatch.setattr(app_module, "MAX_TOTAL", 15)
    body = make_tar([("arcs/a.json", b"x" * 8, None), ("arcs/b.json", b"x" * 8, None)])
    assert client.post("/admin/import", content=body, headers=AUTH).status_code == 400
    assert not (tmp_path / "arcs").exists()


def test_import_file_named_like_top_dir_is_400(tmp_path):
    client = make_client(tmp_path)
    for name in ("arcs", "days"):
        body = make_tar([(name, b"x", None)])
        assert client.post("/admin/import", content=body, headers=AUTH).status_code == 400


def test_import_write_error_is_400_not_500(tmp_path):
    (tmp_path / "arcs").write_text("i am a file", encoding="utf-8")
    client = make_client(tmp_path)
    body = make_tar([("arcs/a.json", b"{}", None)])
    assert client.post("/admin/import", content=body, headers=AUTH).status_code == 400


def test_import_overwrites_ledger_atomically(tmp_path):
    (tmp_path / "ledger.jsonl").write_bytes(b"old")
    client = make_client(tmp_path)
    body = make_tar([("ledger.jsonl", b"new", None)])
    assert client.post("/admin/import", content=body, headers=AUTH).status_code == 200
    assert (tmp_path / "ledger.jsonl").read_bytes() == b"new"
    assert not list(tmp_path.glob("*.tmp"))


def test_default_app_logs_missing_env_names_only(tmp_path, monkeypatch, caplog):
    import pytest

    import keira.app as app_module

    for name in ("IG_ACCESS_TOKEN", "IG_USER_ID", "WA_TOKEN", "WA_PHONE_NUMBER_ID", "WA_TO"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KEIRA_DISABLE_SCHEDULER", "1")
    monkeypatch.setitem(app_module.Settings.model_config, "env_file", None)
    with caplog.at_level("ERROR"), pytest.raises(Exception):
        app_module.build_default_app()
    assert "WA_TOKEN" in caplog.text and "IG_ACCESS_TOKEN" in caplog.text
