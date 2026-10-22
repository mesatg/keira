# Phase 1 — Foundation & Face Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keira can be rendered consistently in any requested scene: a character file, a fal.ai gateway with a cost ledger, a 36-image candidate dataset built from the reference photo, a user-picked training set, a trained Flux LoRA, and a `keira render` command.

**Architecture:** A small Python package `keira` driven by an argparse CLI. All fal.ai traffic goes through one `FalGateway` class (upload / run / download / ledger), so every other module is tested against a `FakeGateway`. The character file `character/keira.yaml` is the single source of Keira's fixed traits; every prompt is built from it.

**Tech Stack:** Python 3.11, uv, `fal-client`, `pydantic` v2, `pydantic-settings`, `PyYAML`, `httpx`, `pytest`.

**Spec:** `docs/superpowers/specs/2026-10-22-keira-ai-influencer-design.md` (sections 2, 7, 8, 9.1)

## Global Constraints

- Secrets only in `.env` (`FAL_KEY=...`); `.env` is git-ignored; a committed `.env.example` lists the keys with empty values.
- Fixed traits never change: all natural features of `references/keira-reference.webp` — face, skin, beauty mark exactly where it is in the photo, long messy dark hair with bangs. Variable: earrings/jewelry, clothing, makeup, location, lighting.
- Every generated image is AI-generated content of a virtual creator; nothing in prompts depicts a real, named person.
- No sexualized content: every prompt ends with the character's `safety_suffix`; any fal result flagged `has_nsfw_concepts` is discarded and counted as a failure.
- Phase 1 spend target: ≤ 10 USD on fal.ai, tracked in `data/ledger.jsonl`.
- Dataset: generate 36 candidates; training set must be 15–30 images (user target 20–25).
- LoRA trigger word: `k3ira`.
- Endpoint IDs and prices live only in `src/keira/config.py` (`ENDPOINTS`, `PRICES_USD`) and must be checked against fal.ai docs before Task 3 runs for real (spec §7: "Model adları ve fiyatlar uygulamaya başlarken güncel hâliyle doğrulanacak").
- Paths contain non-ASCII (`Masaüstü`); always use `pathlib.Path` and UTF-8 when reading/writing text.

## Review Focus

- A batch run dies halfway (network, fal error, Ctrl+C) → re-running skips already-saved candidates and does not pay twice. Test: `test_generate_candidates_skips_existing` (Task 3).
- `FAL_KEY` missing → the CLI stops with a clear message before any upload or paid call. Test: `test_gateway_requires_key` (Task 2).
- User types a bad selection (`3,3,99,abc`) → a clear error naming the bad entries; nothing is copied. Test: `test_select_rejects_bad_numbers` (Task 4).
- Training started with too few/too many images → refused before upload. Test: `test_train_refuses_wrong_count` (Task 5).
- fal flags an image as NSFW → it is not saved and the run reports it. Test: `test_generate_candidates_drops_nsfw` (Task 3).

---

## File Structure

```
pyproject.toml                      package + deps + pytest config
.env.example                        FAL_KEY=
character/keira.yaml                character bible (persona + visual rules)
src/keira/__init__.py
src/keira/config.py                 Settings, ENDPOINTS, PRICES_USD, paths
src/keira/character.py              Character model, Scene, load_character, build_prompt
src/keira/fal_gateway.py            FalGateway (+ ledger), GatewayError
src/keira/dataset/__init__.py
src/keira/dataset/scenes.py         dataset_scenes() -> 36 Scenes
src/keira/dataset/generate.py       generate_candidates()
src/keira/dataset/contact_sheet.py  build_contact_sheet()
src/keira/dataset/select.py         parse_selection(), apply_selection()
src/keira/lora.py                   train_lora(), load_lora()
src/keira/render.py                 render()
src/keira/cli.py                    `keira` entry point
tests/fakes.py                      FakeGateway
tests/test_*.py
data/                               runtime output (git-ignored): candidates/, training/, renders/, ledger.jsonl
models/keira_lora.json              trained LoRA record (committed)
```

---

### Task 1: Project skeleton, config and character file

**Files:**
- Create: `pyproject.toml`, `.env.example`, `src/keira/__init__.py`, `src/keira/config.py`, `src/keira/character.py`, `character/keira.yaml`
- Modify: `.gitignore` (add `data/`)
- Test: `tests/test_character.py`

**Interfaces:**
- Produces:
  - `config.Settings(BaseSettings)`: `fal_key: str = ""`, `data_dir: Path = ROOT/"data"`; reads `.env`.
  - `config.ROOT: Path`, `config.REFERENCE_IMAGE = ROOT/"references/keira-reference.webp"`, `config.CHARACTER_FILE = ROOT/"character/keira.yaml"`, `config.LORA_FILE = ROOT/"models/keira_lora.json"`.
  - `config.ENDPOINTS = {"reference_edit": "fal-ai/flux-pro/kontext", "lora_train": "fal-ai/flux-lora-fast-training", "lora_render": "fal-ai/flux-lora"}`
  - `config.PRICES_USD = {"reference_edit": 0.04, "lora_train": 2.00, "lora_render": 0.035}` (per call; estimates)
  - `character.Scene` (pydantic): `setting: str`, `outfit: str`, `lighting: str`, `framing: str`, `expression: str`, `earrings: str = "thin silver hoop earrings"`
  - `character.Character` (pydantic): `name`, `full_name`, `korean_name`, `age: int`, `trigger_word: str`, `fixed_traits: list[str]`, `style_suffix: str`, `safety_suffix: str`, `persona: dict[str, str]`
  - `character.load_character(path: Path = CHARACTER_FILE) -> Character`
  - `character.build_prompt(c: Character, scene: Scene, *, use_trigger: bool) -> str`

- [ ] **Step 1: Create `pyproject.toml`** — name `keira`, `requires-python = ">=3.11"`, src layout, deps `fal-client`, `pydantic>=2`, `pydantic-settings`, `PyYAML`, `httpx`; dev group `pytest`; script `keira = "keira.cli:main"`; `[tool.pytest.ini_options] pythonpath = ["src"]`. Run `uv sync` → exits 0.

- [ ] **Step 2: Write `character/keira.yaml`** with the spec §2 persona (name Keira, full_name Keira Han, korean_name "Seorin (한서린)", age 24, story, personality, niche, transparency line `virtual creator · AI-generated ✨`), `trigger_word: k3ira`, and:
  - `fixed_traits`: `"24-year-old Korean woman"`, `"long messy dark brown-black hair with long wispy bangs"`, `"small beauty mark on the cheek exactly as in the reference photo"`, `"natural skin texture"`, `"warm half-smile with a hint of dry humor"`
  - `style_suffix`: `"candid Instagram photo, shot on 35mm film, natural light, realistic"`
  - `safety_suffix`: `"fully clothed, tasteful, non-suggestive, no text, no logos"`

- [ ] **Step 3: Write failing tests in `tests/test_character.py`**

```python
def test_load_character_reads_keira():
    c = load_character()
    assert c.name == "Keira" and c.full_name == "Keira Han" and c.trigger_word == "k3ira"

def test_prompt_contains_fixed_traits_and_scene():
    c = load_character()
    s = Scene(setting="Santa Monica pier", outfit="white linen shirt", lighting="golden hour",
              framing="medium shot", expression="laughing")
    p = build_prompt(c, s, use_trigger=False)
    for t in c.fixed_traits: assert t in p
    assert "Santa Monica pier" in p and "white linen shirt" in p
    assert p.endswith(c.safety_suffix)
    assert "k3ira" not in p

def test_prompt_with_trigger_starts_with_trigger():
    c = load_character()
    s = Scene(setting="a", outfit="b", lighting="c", framing="d", expression="e")
    assert build_prompt(c, s, use_trigger=True).startswith("photo of k3ira woman")
```

- [ ] **Step 4: Run** `uv run pytest tests/test_character.py -v` → FAIL (import error).

- [ ] **Step 5: Implement `config.py` and `character.py`** per Interfaces. Prompt order: `[trigger prefix "photo of k3ira woman, " if use_trigger] + fixed_traits + framing, expression, outfit, earrings, setting, lighting + style_suffix + safety_suffix`, comma-joined. Load YAML with `encoding="utf-8"`.

- [ ] **Step 6: Run** `uv run pytest -v` → PASS. Write `.env.example` (`FAL_KEY=`), add `data/` to `.gitignore`.

- [ ] **Step 7: Commit** `git add -A && git commit -m "feat: project skeleton and Keira character file"`

---

### Task 2: fal.ai gateway with cost ledger

**Files:**
- Create: `src/keira/fal_gateway.py`, `tests/fakes.py`
- Test: `tests/test_fal_gateway.py`

**Interfaces:**
- Consumes: `Settings`, `PRICES_USD`, `ENDPOINTS` (Task 1).
- Produces:
  - `class GatewayError(Exception)`
  - `class FalGateway:` `__init__(self, settings: Settings, ledger_path: Path | None = None)`; `upload(self, path: Path) -> str`; `run(self, kind: str, arguments: dict) -> dict` (kind is a key of `ENDPOINTS`); `download(self, url: str, dest: Path) -> Path`; `spent_usd(self) -> float`.
  - `tests/fakes.FakeGateway` with the same four methods; constructor `FakeGateway(results: list[dict] | None = None, fail_on_call: int | None = None)` — `run` pops results in order; the call whose 0-based index equals `fail_on_call` raises `GatewayError("fake failure")` without consuming a result; `upload` returns `"https://fake/" + path.name`; records `calls: list[tuple[str, dict]]`; `download` writes `b"img"` to dest.

- [ ] **Step 1: Write failing tests**

```python
def test_gateway_requires_key(tmp_path):
    with pytest.raises(GatewayError, match="FAL_KEY"):
        FalGateway(Settings(fal_key="", data_dir=tmp_path))

def test_run_appends_ledger_and_sums(tmp_path, monkeypatch):
    monkeypatch.setattr("fal_client.subscribe", lambda ep, arguments, **kw: {"images": []})
    g = FalGateway(Settings(fal_key="x", data_dir=tmp_path))
    g.run("reference_edit", {"prompt": "p"}); g.run("reference_edit", {"prompt": "p"})
    lines = (tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["endpoint"] == "fal-ai/flux-pro/kontext"
    assert g.spent_usd() == pytest.approx(0.08)

def test_run_wraps_fal_errors(tmp_path, monkeypatch):
    def boom(*a, **k): raise RuntimeError("503")
    monkeypatch.setattr("fal_client.subscribe", boom)
    g = FalGateway(Settings(fal_key="x", data_dir=tmp_path))
    with pytest.raises(GatewayError, match="503"): g.run("reference_edit", {})
    assert not (tmp_path / "ledger.jsonl").exists()

def test_upload_handles_non_ascii_path(tmp_path, monkeypatch):
    f = tmp_path / "Masaüstü" / "a.webp"; f.parent.mkdir(); f.write_bytes(b"x")
    monkeypatch.setattr("fal_client.upload_file", lambda p: "https://fal/a.webp")
    assert FalGateway(Settings(fal_key="x", data_dir=tmp_path)).upload(f) == "https://fal/a.webp"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_fal_gateway.py -v` → FAIL.

- [ ] **Step 3: Implement `FalGateway`.** Set `os.environ["FAL_KEY"]` from settings in `__init__`; `run` calls `fal_client.subscribe(ENDPOINTS[kind], arguments=arguments, with_logs=False)`, only on success appends `{"ts", "kind", "endpoint", "usd": PRICES_USD[kind]}` to `data_dir/ledger.jsonl` (default ledger path) and returns the result; any exception → `GatewayError(str(e))`. `download` via `httpx.get(url, timeout=120, follow_redirects=True)`, creates parent dirs. Write `tests/fakes.py`.

- [ ] **Step 4: Run** `uv run pytest -v` → PASS.

- [ ] **Step 5: Commit** `git commit -am "feat: fal.ai gateway with cost ledger"` (add new files first).

---

### Task 3: Candidate dataset generation

**Files:**
- Create: `src/keira/dataset/__init__.py`, `src/keira/dataset/scenes.py`, `src/keira/dataset/generate.py`
- Test: `tests/test_dataset_generate.py`

**Interfaces:**
- Consumes: `Character`, `Scene`, `build_prompt(use_trigger=False)`, `FalGateway`/`FakeGateway`, `REFERENCE_IMAGE`.
- Produces:
  - `scenes.dataset_scenes() -> list[Scene]` — exactly 36, deterministic, all `(framing, lighting)` pairs distinct across a 6×6 grid of framings (`close-up portrait`, `head and shoulders`, `waist-up`, `three-quarter body`, `full body`, `over-the-shoulder glance`) × lightings (`golden hour`, `soft overcast daylight`, `bright midday sun`, `warm indoor lamp light`, `neon evening city light`, `window light`); settings, outfits, expressions and earrings rotate through lists of ≥ 6 LA/fashion options each.
  - `generate.generate_candidates(gateway, character, out_dir: Path, scenes: list[Scene], reference_url: str) -> GenerationReport`
  - `GenerationReport` (dataclass): `saved: list[Path]`, `skipped: list[Path]`, `failed: list[tuple[int, str]]`
  - Files: `out_dir/candidate_{i:02d}.png` (i from 1) and `out_dir/manifest.json` = `{"candidate_01.png": {"prompt": ..., "scene": {...}}, ...}`

- [ ] **Step 1: Write failing tests**

```python
def test_dataset_scenes_shape():
    s = dataset_scenes()
    assert len(s) == 36 and len({(x.framing, x.lighting) for x in s}) == 36

def test_generate_candidates_saves_and_manifests(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": f"u{i}"}], "has_nsfw_concepts": [False]} for i in range(3)])
    r = generate_candidates(gw, load_character(), tmp_path, dataset_scenes()[:3], "https://ref")
    assert [p.name for p in r.saved] == ["candidate_01.png", "candidate_02.png", "candidate_03.png"]
    assert gw.calls[0][0] == "reference_edit" and gw.calls[0][1]["image_url"] == "https://ref"
    assert set(json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))) == {p.name for p in r.saved}

def test_generate_candidates_skips_existing(tmp_path):
    (tmp_path / "candidate_01.png").write_bytes(b"old")
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [False]}])
    r = generate_candidates(gw, load_character(), tmp_path, dataset_scenes()[:2], "https://ref")
    assert len(gw.calls) == 1 and [p.name for p in r.skipped] == ["candidate_01.png"]

def test_generate_candidates_drops_nsfw(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [True]}])
    r = generate_candidates(gw, load_character(), tmp_path, dataset_scenes()[:1], "https://ref")
    assert r.saved == [] and r.failed[0][0] == 1 and not (tmp_path / "candidate_01.png").exists()

def test_generate_candidates_continues_after_error(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [False]}] * 2, fail_on_call=1)
    r = generate_candidates(gw, load_character(), tmp_path, dataset_scenes()[:2], "https://ref")
    assert len(r.failed) == 1 and len(r.saved) == 1
```

- [ ] **Step 2: Run** `uv run pytest tests/test_dataset_generate.py -v` → FAIL.

- [ ] **Step 3: Implement `dataset_scenes()` and `generate_candidates()`.** Kontext arguments: `{"prompt": "Same woman as in the image, keep her face, skin, beauty mark and hair exactly the same. " + build_prompt(..., use_trigger=False), "image_url": reference_url, "aspect_ratio": "3:4", "output_format": "png", "safety_tolerance": "2"}`. Catch `GatewayError` per scene → `failed`; manifest is rewritten after every save so a crash keeps prior entries.

- [ ] **Step 4: Run** `uv run pytest -v` → PASS.

- [ ] **Step 5: Commit** `git commit -m "feat: candidate dataset generation from reference photo"`

---

### Task 4: Contact sheet and selection

**Files:**
- Create: `src/keira/dataset/contact_sheet.py`, `src/keira/dataset/select.py`
- Test: `tests/test_dataset_select.py`, `tests/conftest.py` (fixture `candidates_fixture`: tmp dir with `candidate_01..03.png` and a matching `manifest.json` built from `dataset_scenes()[:3]`)

**Interfaces:**
- Consumes: `manifest.json` and `candidate_XX.png` from Task 3; `Character`.
- Produces:
  - `contact_sheet.build_contact_sheet(candidates_dir: Path) -> Path` — writes `candidates_dir/contact_sheet.html`: a responsive grid of `<img src="candidate_XX.png">` with a large visible number under each (relative paths, works offline).
  - `select.parse_selection(text: str, available: set[int]) -> list[int]` — accepts `"1,4, 7-9"`; returns sorted unique list; raises `ValueError` listing every bad token (non-numeric, out of `available`, duplicates).
  - `select.apply_selection(candidates_dir: Path, numbers: list[int], train_dir: Path, character: Character) -> list[Path]` — clears `train_dir`, copies each chosen PNG as `keira_{n:02d}.png` and writes `keira_{n:02d}.txt` caption = `build_prompt(character, scene, use_trigger=True)` using the scene stored in the manifest.

- [ ] **Step 1: Write failing tests**

```python
def test_parse_selection_ranges():
    assert parse_selection("1,4, 7-9", set(range(1, 37))) == [1, 4, 7, 8, 9]

def test_select_rejects_bad_numbers():
    with pytest.raises(ValueError) as e: parse_selection("3,3,99,abc", set(range(1, 37)))
    msg = str(e.value); assert "99" in msg and "abc" in msg and "3" in msg

def test_apply_selection_writes_captions(tmp_path, candidates_fixture):  # fixture: 3 pngs + manifest
    out = apply_selection(candidates_fixture, [1, 3], tmp_path / "train", load_character())
    names = sorted(p.name for p in (tmp_path / "train").iterdir())
    assert names == ["keira_01.png", "keira_01.txt", "keira_03.png", "keira_03.txt"]
    assert (tmp_path / "train/keira_01.txt").read_text(encoding="utf-8").startswith("photo of k3ira woman")

def test_contact_sheet_lists_all_candidates(candidates_fixture):
    html = build_contact_sheet(candidates_fixture).read_text(encoding="utf-8")
    assert html.count("<img") == 3 and "candidate_02.png" in html
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -v` → PASS.

- [ ] **Step 5: Commit** `git commit -m "feat: contact sheet and training-set selection"`

---

### Task 5: LoRA training

**Files:**
- Create: `src/keira/lora.py`
- Test: `tests/test_lora.py`

**Interfaces:**
- Consumes: `FalGateway.upload/run`, `train_dir` from Task 4, `LORA_FILE`.
- Produces:
  - `train_lora(gateway, train_dir: Path, trigger_word: str, lora_file: Path = LORA_FILE) -> LoraInfo`
  - `load_lora(lora_file: Path = LORA_FILE) -> LoraInfo` (raises `FileNotFoundError` with message "run `keira lora train` first")
  - `LoraInfo` (pydantic): `url: str`, `trigger_word: str`, `trained_at: datetime`, `image_count: int`

- [ ] **Step 1: Write failing tests**

```python
def test_train_refuses_wrong_count(tmp_path):
    make_pairs(tmp_path, 14)  # helper writes keira_XX.png + .txt
    with pytest.raises(ValueError, match="15"): train_lora(FakeGateway(), tmp_path, "k3ira", tmp_path / "l.json")
    make_pairs(tmp_path, 31)
    with pytest.raises(ValueError, match="30"): train_lora(FakeGateway(), tmp_path, "k3ira", tmp_path / "l.json")

def test_train_zips_uploads_and_records(tmp_path):
    make_pairs(tmp_path / "t", 20)
    gw = FakeGateway(results=[{"diffusers_lora_file": {"url": "https://fal/lora.safetensors"}}])
    info = train_lora(gw, tmp_path / "t", "k3ira", tmp_path / "l.json")
    kind, args = gw.calls[-1]
    assert kind == "lora_train" and args["trigger_word"] == "k3ira" and "images_data_url" in args
    assert info.url.endswith("lora.safetensors") and info.image_count == 20
    assert load_lora(tmp_path / "l.json") == info
```

- [ ] **Step 2: Run** → FAIL.

- [ ] **Step 3: Implement.** Count PNGs (15–30 inclusive) before anything else; zip PNG+TXT pairs into a temp zip, `gateway.upload(zip)`, run `lora_train` with `{"images_data_url": url, "trigger_word": trigger_word, "steps": 1000, "create_masks": True}`; save `LoraInfo` JSON (UTF-8).

- [ ] **Step 4: Run** `uv run pytest -v` → PASS. **Step 5: Commit** `git commit -m "feat: Flux LoRA training"`

---

### Task 6: Render command and CLI

**Files:**
- Create: `src/keira/render.py`, `src/keira/cli.py`
- Test: `tests/test_render.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `render(gateway, character, lora: LoraInfo, scene: Scene, out_path: Path) -> Path` — runs `lora_render` with `{"prompt": build_prompt(..., use_trigger=True), "loras": [{"path": lora.url, "scale": 1.0}], "image_size": "portrait_4_3", "num_images": 1, "output_format": "png", "enable_safety_checker": True}`; raises `GatewayError("nsfw")` when flagged; downloads to `out_path`.
  - CLI `keira` subcommands (all print spent-so-far from the ledger at the end):
    - `keira dataset generate [--count 36]` → uploads reference once, runs Task 3 into `data/candidates`, then builds the contact sheet and prints its path.
    - `keira dataset select "1,4,7-9"` → Task 4 into `data/training`.
    - `keira lora train` → Task 5.
    - `keira render --setting ... --outfit ... [--lighting "golden hour"] [--framing "waist-up"] [--expression "soft smile"] [--earrings ...]` → `data/renders/<YYYYmmdd-HHMMSS>.png`.
  - `main(argv: list[str] | None = None) -> int`; exits 2 with the `GatewayError`/`ValueError` message (no traceback) on user-facing errors.

- [ ] **Step 1: Write failing tests**

```python
def test_render_uses_lora_and_trigger(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [False]}])
    lora = LoraInfo(url="https://l", trigger_word="k3ira", trained_at=datetime.now(), image_count=20)
    p = render(gw, load_character(), lora, Scene(setting="s", outfit="o", lighting="l", framing="f", expression="e"), tmp_path / "x.png")
    args = gw.calls[0][1]
    assert args["loras"][0]["path"] == "https://l" and args["prompt"].startswith("photo of k3ira woman") and p.exists()

def test_cli_select_bad_input_exits_2(capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("FAL_KEY", "x"); monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert main(["dataset", "select", "abc"]) == 2
    assert "abc" in capsys.readouterr().err

def test_cli_without_key_exits_2(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("FAL_KEY", ""); monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert main(["dataset", "generate"]) == 2
    assert "FAL_KEY" in capsys.readouterr().err
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -v` → all PASS.

- [ ] **Step 5: Commit** `git commit -m "feat: render command and keira CLI"`

---

### Task 7: Real run with the user (paid, ≤ 10 USD)

Needs the user's `FAL_KEY` in `.env` and ~10 USD fal.ai credit. Each paid command is announced to the user with its estimated cost before running.

- [ ] **Step 1: Verify endpoints.** Check fal.ai docs for the three `ENDPOINTS` (argument names, response shape, price). Update `config.py` and any argument names if they changed; rerun `uv run pytest -v` → PASS; commit `fix: align fal endpoints with current API` if anything changed.
- [ ] **Step 2: Smoke test (≈0.12 USD):** `uv run keira dataset generate --count 3`; open the 3 images; check face matches the reference. If the face drifts, tune the Kontext preface sentence and repeat (max 3 rounds).
- [ ] **Step 3: Full set (≈1.50 USD):** `uv run keira dataset generate` → send `data/candidates/contact_sheet.html` to the user.
- [ ] **Step 4: User picks 20–25 numbers** → `uv run keira dataset select "<numbers>"`.
- [ ] **Step 5: Train (≈2–5 USD):** `uv run keira lora train` → `models/keira_lora.json` written; commit it: `git add models/keira_lora.json && git commit -m "chore: record trained Keira LoRA"`.
- [ ] **Step 6: Acceptance renders (≈0.20 USD):** five renders across spec §2 pillars — (1) Silver Lake vintage shop, oversized blazer; (2) Koreatown apartment morning, iced americano; (3) Santa Monica beach sunset, linen set; (4) farmers market Sunday, film camera; (5) Griffith Observatory evening, leather jacket. Send all five with the reference to the user. **Phase 1 is done when the user confirms Keira is recognizable in all five.**
- [ ] **Step 7:** Report total spend from the ledger.
