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
    ])
    resp = client.post("/admin/import", content=body, headers=AUTH)
    assert resp.status_code == 200
    assert (tmp_path / "arcs" / "2026-10-26.json").read_bytes() == b"{}"
    assert (tmp_path / "days" / "2026-10-26" / "plan.json").exists()
    assert (tmp_path / "ledger.jsonl").read_bytes() == b"L"
    assert (tmp_path / "life_log.jsonl").read_bytes() == b"LL"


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
