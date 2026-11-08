# Reels Video Üretimi Uygulama Planı

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Seçilen trend fikrini veya serbest bir brief'i, video başına 5 $ sınırı içinde, paylaşıma hazır 1080×1920 bir videoya dönüştüren sunucu hattı.

**Architecture:** Yeni `src/keira/reels/` paketi. Claude her video için serbest bir plan yazar; plan, katalogdaki araçları çağıran adımlardan oluşur. `produce.py` adımları yürütür, her adımı `state.json`'a yazar, her ücretli çağrıdan önce bütçeyi kontrol eder ve sunucu yeniden başlayınca kaldığı yerden devam eder.

**Tech Stack:** Python 3, FastAPI, pydantic, fal_client, httpx (ElevenLabs), ffmpeg/ffprobe (Dockerfile'da kurulu), mevcut `ClaudeGateway`, `FalGateway`, `BudgetGuard`.

**Spec:** `docs/superpowers/specs/2026-11-08-reels-production-design.md`

Testler: `.venv/Scripts/python -m pytest <yol> -v` (tüm suite: `.venv/Scripts/python -m pytest -q`).

## Global Constraints

- Testler ve subagent'lar gerçek ve ücretli servis çağırmaz; `tests/fakes.py` kullanılır.
- `.env` değerleri ve token'lar hiçbir çıktıya, loga, deftere yazılmaz.
- Video sınırı varsayılan `REEL_CAP_USD = 5.0`; plan tahmini en fazla `REEL_PLAN_MAX_USD = 3.5`; kesin süre üst sınırı `REEL_MAX_SECONDS = 60`; sahne başına en fazla `REEL_SCENE_ATTEMPTS = 3` kalite denemesi; teknik hata için adım başına en fazla 2 tekrar.
- Defter türleri: `reels_plan`, `reels_keyframe`, `reels_video`, `reels_voice`, `reels_qa`; her satırda `reel_id` bulunur.
- `verified_on` boş olan araç çalıştırılmaz.
- Üretim hattı WhatsApp'a hiçbir şey göndermez; `wa` bu pakete girmez.
- Modelden gelen metin hiçbir zaman komut satırına argüman olarak ulaşmaz; ekran yazıları `textfile=` ile verilir.
- Çıktı: 1080×1920, H.264 + AAC, 30 fps, `+faststart`. Font: `assets/fonts/Poppins-SemiBold.ttf`.
- Trend sesi son dosyaya gömülmez.
- Paket kapalı video türü bilmez: "dans", "kıyafet" gibi dallanmalar yazılmaz.

## Review Focus

1. Ekran yazısında tırnak, iki nokta, `%`, Türkçe karakter veya emoji varsa: yazı bozulmadan çıkar, emoji kutu olarak görünmez, ffmpeg hata vermez.
2. Bir klipte ses izi yok, diğerinde konuşma var: montaj sessiz iz ekleyerek birleştirir, hata vermez.
3. Kling çağrısı sürerken sunucu yeniden başlar: yeni istek atılmaz, aynı `request_id`'nin sonucu alınır.
4. Model 9:16 olmayan ya da farklı fps'li klip döndürür: montaj 1080×1920 ve 30 fps'e getirir, görüntüyü uzatmaz.
5. Plan `$reference` istiyor ama referans video verilmemiş ya da fikrin analizi yok: para harcanmadan anlaşılır hatayla durur.

---

### Task 1: Canlı harcama sayfası ve bütçe türleri

Tek başına deploy edilebilir olmalı; canlı defter bu sayede okunur.

**Files:**
- Modify: `src/keira/budget.py`, `src/keira/app.py`
- Test: `tests/test_budget.py`, `tests/test_reels_spend.py`

**Interfaces:**
- Produces: `REELS_KINDS: set[str]`; `BudgetGuard.month_summary(month: str) -> dict` (`{"month", "total_usd", "by_kind", "monthly_limit", "remaining_usd"}`); `GET /admin/spend/{month}`.

- [ ] **Step 1: Failing testler**

```python
def test_reels_kinds_skip_daily_cap_but_count_monthly(tmp_path):
    g = guard_with([("reels_video", 4.9)], tmp_path)   # bugünün satırı
    assert g.day_spend(TODAY) == 0
    assert g.can_spend(TODAY, 4.9, "lora_render")
    assert g.month_spend(TODAY) == 4.9

def test_reels_kinds_hard_stop_monthly(tmp_path):
    g = guard_with([("lora_render", 99.0)], tmp_path)
    assert not g.can_spend(TODAY, 2.0, "reels_video")

def test_month_summary_groups_by_kind(tmp_path):
    s = guard_with([("qa", 1.0), ("qa", 0.5), ("reels_video", 2.0)], tmp_path).month_summary(TODAY.strftime("%Y-%m"))
    assert s["by_kind"] == {"qa": 1.5, "reels_video": 2.0}
    assert s["total_usd"] == 3.5 and s["remaining_usd"] == 96.5

def test_spend_route_requires_admin_and_validates_month(client):
    assert client.get("/admin/spend/2026-11").status_code == 403
    assert client.get("/admin/spend/nope", headers=ADMIN).status_code == 400
    assert client.get("/admin/spend/2026-11", headers=ADMIN).json()["month"] == "2026-11"
```

- [ ] **Step 2: Çalıştır, FAIL gör.** `.venv/Scripts/python -m pytest tests/test_budget.py tests/test_reels_spend.py -v`
- [ ] **Step 3: Uygula.** `TREND_KINDS` ile aynı desende `REELS_KINDS`; `_spends(production_only=True)` ikisini de dışlar; `can_spend` günlük sınırı ikisi için atlar; `HARD_STOP_KINDS` genişler. Ay, mevcut `month_spend` gibi LA saatine göre gruplanır. `enqueued` satırları sayılmaz. Değerler 2 ondalığa yuvarlanır.
- [ ] **Step 4: PASS gör**, tüm suite yeşil.
- [ ] **Step 5: Commit** `feat: live monthly spend view; reels budget kinds`

### Task 2: Plan modelleri ve araç kataloğu

**Files:**
- Create: `src/keira/reels/__init__.py`, `models.py`, `catalog.py`
- Modify: `src/keira/config.py` (Global Constraints sabitleri)
- Test: `tests/test_reels_catalog.py`

**Interfaces:**
- Produces, `models.py`:
  - `ToolEntry(name, endpoint, provider: Literal["fal","elevenlabs"], unit: Literal["per_call","per_second","per_1k_chars"], usd: float, verified_on: str = "", input_note: str = "", fallback: str | None = None)`
  - `Step(tool: str, inputs: dict[str, str | int | float | bool])`. Değerlerde yer tutucular: `$keyframe:<i>`, `$prev`, `$voice`, `$reference`, `$sound_guide`.
  - `PlannedScene(id, goal, duration_s: float, keyframes: list[keira.character.Scene], steps: list[Step], line: str | None = None)`
  - `Sound(mode: Literal["none","speech","trend_sound"], name: str = "", start_s: float = 0, align_note: str = "")`
  - `Edit(op: Literal["trim","speed","reverse","freeze","split","cut","crossfade","photo_sequence"], scenes: list[str], start_s: float | None = None, end_s: float | None = None, factor: float | None = None)`
  - `Overlay(text: str, scene: str, start_s: float, end_s: float, position: Literal["top","center","bottom"] = "bottom")`
  - `ReelPlan(concept, trend_mechanic, sound: Sound, scenes: list[PlannedScene], edits: list[Edit] = [], overlays: list[Overlay] = [])`
  - `StepRecord(key, status: Literal["pending","submitted","done","failed"], request_id: str | None, output: str | None, attempts: int = 0)`
  - `ReelRequest(week: str | None, idea_id: str | None, brief: str | None, note: str | None, reference_video: str | None, sound_guide: str | None, extra_tools: list[ToolEntry] = [])`
  - `ReelState(id, status: Literal["queued","planning","producing","montage","checking","done","needs_budget","failed"], cap_usd: float, request: ReelRequest, steps: dict[str, StepRecord] = {}, scene_attempts: dict[str, int] = {}, quality_notes: list[str] = [], error: str | None = None)`
- Produces, `catalog.py`: `BASE_TOOLS: list[ToolEntry]`; `class Catalog(extra: list[ToolEntry] = [])` ile `.get(name) -> ToolEntry` (yoksa veya `verified_on` boşsa `ToolRefused`), `.cost(tool, *, seconds=0.0, chars=0) -> float`, `.prompt_text() -> str`, `validate_plan(plan, catalog, *, has_reference: bool, has_sound_guide: bool) -> None` (`PlanInvalid` fırlatır).

- [ ] **Step 1: Failing testler**

```python
def test_unverified_tool_is_refused():
    c = Catalog([ToolEntry(name="x", endpoint="fal-ai/x", provider="fal", unit="per_call", usd=1.0)])
    with pytest.raises(ToolRefused): c.get("x")

def test_extra_verified_tool_is_callable_without_code():
    c = Catalog([ToolEntry(name="x", endpoint="fal-ai/x", provider="fal", unit="per_call", usd=1.0, verified_on="2026-11-08")])
    assert c.get("x").endpoint == "fal-ai/x"

def test_cost_by_unit():
    assert catalog.cost(per_second_tool(0.07), seconds=5) == pytest.approx(0.35)
    assert catalog.cost(per_1k_tool(0.3), chars=500) == pytest.approx(0.15)

def test_plan_over_60_seconds_rejected(): ...      # PlanInvalid, mesajda "60"
def test_longer_than_default_plan_is_allowed(): ... # 30 sn, 6 sahne geçer
def test_reference_placeholder_needs_reference(): ...  # has_reference=False -> PlanInvalid "reference"
def test_sound_guide_placeholder_needs_sound_guide(): ...  # has_sound_guide=False -> PlanInvalid "sound"
def test_unknown_tool_in_plan_rejected(): ...
def test_duplicate_scene_ids_rejected(): ...
def test_overlay_pointing_to_unknown_scene_rejected(): ...
def test_keyframe_placeholder_out_of_range_rejected(): ...
```

- [ ] **Step 2: FAIL gör.** `.venv/Scripts/python -m pytest tests/test_reels_catalog.py -v`
- [ ] **Step 3: Uygula.** `BASE_TOOLS`: `flux_keyframe` (`ENDPOINTS["lora_render"]`, per_call, `PRICES_USD["lora_render"]`, doğrulanmış), `kling_i2v`, `motion_transfer`, `lipsync`, `elevenlabs_tts` (bu dördü `verified_on=""`; Task 10'da doldurulur).
- [ ] **Step 4: PASS gör.**
- [ ] **Step 5: Commit** `feat: reels plan models and tool catalog`

### Task 3: Fiyatlı fal çağrısı, Claude ek alanı

**Files:**
- Modify: `src/keira/fal_gateway.py`, `src/keira/claude_gateway.py`, `tests/fakes.py`
- Test: `tests/test_fal_gateway.py`, `tests/test_claude_gateway.py`

**Interfaces:**
- Produces:
  - `FalGateway.run_priced(kind, endpoint, arguments, usd, *, extra: dict | None = None, on_submit: Callable[[str], None] | None = None) -> dict`. Başarıda `{ts, kind, endpoint, usd, **extra}` deftere yazılır.
  - `FalGateway.resume_priced(kind, endpoint, request_id, usd, *, extra=None) -> dict`: yeni istek açmaz; `fal_client.status` ile tamamlanana dek bekler, `fal_client.result` ile alır, aynı şekilde deftere yazar.
  - `GatewayUnknownOutcome(GatewayError)`: istek gönderilmiş ama sonuç okunamamış; katalog fiyatı deftere yazılır, sonra fırlatılır.
  - `ClaudeGateway.parse(..., extra: dict | None = None)`: defter satırına eklenir.
  - `FakeGateway.run_priced/resume_priced`, `FakeClaude.parse(extra=)`: `calls`'a kaydeder.
  - `spent_for(ledger_path: Path, reel_id: str) -> float`, `keira/budget.py` içinde.

- [ ] **Step 1: Failing testler**

```python
def test_run_priced_ledgers_given_price_and_reel_id(monkeypatch, tmp_path): ...
def test_run_priced_reports_request_id_before_waiting(monkeypatch, tmp_path): ...
def test_resume_priced_sends_no_new_request(monkeypatch, tmp_path):
    # fal_client.subscribe çağrılırsa test başarısız olur
    ...
def test_failed_submit_is_not_charged(monkeypatch, tmp_path): ...
def test_lost_result_after_submit_is_charged(monkeypatch, tmp_path):
    # GatewayUnknownOutcome, defterde usd var
    ...
def test_spent_for_sums_only_that_reel(tmp_path): ...
def test_claude_extra_lands_in_ledger(...): ...
def test_existing_run_unchanged(...): ...
```

- [ ] **Step 2: FAIL gör.**
- [ ] **Step 3: Uygula.** `fal_client`'ın kurulu sürümündeki `status`/`result` imzalarını kontrol et. Mevcut `run` değişmez.
- [ ] **Step 4: PASS gör.**
- [ ] **Step 5: Commit** `feat: priced fal calls that can resume by request id`

### Task 4: ElevenLabs sesi

**Files:**
- Create: `src/keira/reels/voice.py`
- Modify: `src/keira/config.py` (`Settings.elevenlabs_api_key: str = ""`, `Settings.kei_voice_id: str = ""`), `tests/fakes.py` (`FakeVoice`)
- Test: `tests/test_reels_voice.py`

**Interfaces:**
- Produces: `VoiceError`; `class VoiceGateway(settings, ledger_path)`; `.speak(text, dest: Path, *, usd: float, extra: dict) -> Path`.

- [ ] **Step 1: Failing testler** (`httpx.MockTransport` veya monkeypatch)

```python
def test_speak_posts_to_voice_and_ledgers(...):
    # URL .../v1/text-to-speech/<voice>; header xi-api-key; defterde kind == "reels_voice"
def test_missing_key_or_voice_raises_before_any_request(...): ...
def test_http_error_is_voice_error_without_key_in_message(...): ...
def test_file_written_atomically(...): ...
```

- [ ] **Step 2: FAIL gör.**
- [ ] **Step 3: Uygula.** `POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id}`, `model_id="eleven_multilingual_v2"`, timeout 120 sn. Başarıda `.part` üzerinden yaz.
- [ ] **Step 4: PASS gör.**
- [ ] **Step 5: Commit** `feat: ElevenLabs voice gateway`

### Task 5: Claude ile plan yazımı

**Files:**
- Create: `src/keira/reels/planner.py`
- Test: `tests/test_reels_planner.py`

**Interfaces:**
- Consumes: `Catalog`, `validate_plan`, `analyze.persona_text()`, `weather`.
- Produces: `estimate_plan(plan, catalog) -> float`; `write_plan(request, *, idea: TrendIdea | None, frames: list[Path], catalog, claude, reel_id, weather_text) -> ReelPlan`; `PlanOverBudget(Exception)`.

- [ ] **Step 1: Failing testler**

```python
def test_system_prompt_has_open_format_and_fixed_rules(fake):
    s = call_system(fake)
    for needle in ["what makes this trend work", "any technique", "never ask a video model to write text", "dressed for"]:
        assert needle in s
    for banned in ["dance video type", "outfit video type"]:
        assert banned not in s

def test_catalog_is_in_prompt(...): ...
def test_brief_only_works_without_idea(...): ...
def test_idea_without_analysis_and_no_brief_fails_before_paying(...):
    # FakeClaude hiç çağrılmaz
def test_expensive_plan_gets_one_shorter_retry_then_stops(...):
    # 3,5 $ üstü iki plan -> PlanOverBudget, tam 2 Claude çağrısı; ikincide "shorter"
def test_invalid_plan_gets_one_retry_with_the_reason(...): ...
def test_ledger_tag(...):  # kind == "reels_plan", extra == {"reel_id": ...}
```

- [ ] **Step 2: FAIL gör.**
- [ ] **Step 3: Uygula.** Sistem metni İngilizce, spec §3 ve §5'i taşır: önce trend mekaniği, sonra serbest sahneler ve araç seçimi; varsayılan 6–20 sn ve 2–5 sahne ama trend gerektirirse aşılabilir; özgüvenli poz ve hava kuralları. `estimate_plan`: kareler, adımlar, ses, kontrol ve plan payı (`REEL_QA_EST_USD = 0.05` çağrı başı).
- [ ] **Step 4: PASS gör.**
- [ ] **Step 5: Commit** `feat: open-format reel planner`

### Task 6: Montaj

**Files:**
- Create: `src/keira/reels/montage.py`
- Test: `tests/test_reels_montage.py`

**Interfaces:**
- Produces: `MontageError`; `build_commands(plan, clips: dict[str, Path], voice: dict[str, Path], workdir: Path, out: Path) -> list[list[str]]`; `run_montage(plan, clips, voice, workdir, out, *, run=subprocess.run) -> Path` (komut başına timeout 300 sn); `probe(path, *, run=subprocess.run) -> dict` (`width,height,fps,duration,has_audio`).

- [ ] **Step 1: Failing testler**

```python
def test_overlay_text_never_reaches_argv(tmp_path):
    evil = "a'; rm -rf / : 100% \"x\""
    argv = " ".join(flatten(build_commands(plan_with_overlay(evil), CLIPS, {}, tmp_path, OUT)))
    assert evil not in argv
    assert textfile_contents(tmp_path) == [evil]

def test_emoji_is_stripped_turkish_kept(tmp_path): ...       # "şık ✨" -> "şık"
def test_every_clip_normalised_to_1080x1920_30fps(tmp_path): ...  # scale+pad, fps=30; stretch yok
def test_clip_without_audio_gets_silent_track(tmp_path): ...  # anullsrc
def test_output_flags(tmp_path): ...  # libx264, aac, yuv420p, +faststart
def test_each_edit_op_is_built(tmp_path): ...  # parametrize: tüm Edit.op değerleri
def test_ffmpeg_failure_raises_montage_error(tmp_path): ...

@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_real_ffmpeg_end_to_end(tmp_path): ...  # lavfi ile sahte klipler; probe 1080x1920
```

- [ ] **Step 2: FAIL gör.**
- [ ] **Step 3: Uygula.** Glif temizliği `compose.py:53`'teki yardımcı ile (gerekirse public yap). Argümanlar liste, `shell=False`.
- [ ] **Step 4: PASS gör.**
- [ ] **Step 5: Commit** `feat: reel montage from declared edit operations`

### Task 7: Kalite kontrol

**Files:**
- Create: `src/keira/reels/quality.py`
- Test: `tests/test_reels_quality.py`

**Interfaces:**
- Consumes: `trends.media.extract_frames`, `qa.check_image`, `montage.probe`.
- Produces: `SceneVerdict(passed: bool, issues: list[str])`; `check_keyframe(claude, reference, image, scene: Scene, *, reel_id) -> QAResult`; `check_scene(claude, reference, clip, planned: PlannedScene, workdir, *, reel_id) -> SceneVerdict`; `check_final(claude, reference, video, plan, workdir, *, reel_id, run=subprocess.run) -> SceneVerdict`.

- [ ] **Step 1: Failing testler**

```python
def test_scene_check_sends_reference_and_frames(...): ...
def test_scene_prompt_covers_face_hands_and_goal(...): ...
def test_final_wrong_resolution_fails_without_paying(...):   # FakeClaude çağrılmaz
def test_final_black_video_fails(...): ...                   # blackdetect çıktısı
def test_final_too_long_fails(...): ...
def test_claude_unavailable_is_not_a_pass(...): ...          # ClaudeError yukarı çıkar
def test_ledger_kind_and_reel_id(...): ...                   # reels_qa
```

- [ ] **Step 2: FAIL gör.**
- [ ] **Step 3: Uygula.** `check_keyframe`, `qa.check_image`'ı `PlannedItem(id="reel", kind="story", la_time=time(12), scene=scene)` ile kullanır; reel_id etiketi için `claude`'a `parse` çağrısını sarmalayan küçük bir bağlayıcı geçirir ve türü `reels_qa` yapar.
- [ ] **Step 4: PASS gör.**
- [ ] **Step 5: Commit** `feat: reel scene and final quality checks`

### Task 8: Yürütücü: akış ve bütçe

**Files:**
- Create: `src/keira/reels/produce.py`
- Test: `tests/test_reels_produce.py`

**Interfaces:**
- Consumes: Task 2–7.
- Produces: `class ReelRunner(data_dir, fal, claude, voice, guard, lora, character, reference, load_idea)`; `.start(request, *, cap_usd=REEL_CAP_USD) -> ReelState` (yalnızca durum yazar); `.run(reel_id) -> ReelState`; `load_state(data_dir, reel_id) -> ReelState | None`; `save_state(data_dir, state)` (atomik); `BudgetStop`.

- [ ] **Step 1: Failing testler**

```python
def test_happy_path_ends_done_with_final_mp4(...): ...
def test_keyframes_go_through_lora_with_reel_kind(...):
    # kind == "reels_keyframe"; image_size == "portrait_16_9"; günlük sınırı etkilemez
def test_placeholders_resolve_to_uploaded_urls(...): ...
def test_bad_keyframe_is_rerendered_before_any_video_spend(...): ...
def test_stops_before_call_that_would_pass_cap(...):
    # status == "needs_budget"; o çağrı yapılmadı; parçalar duruyor
def test_cap_counts_claude_and_voice_too(...): ...
def test_monthly_limit_refuses_start(...): ...      # kalan < cap -> RefusedByBudget, çağrı yok
def test_missing_reference_fails_before_spending(...): ...
def test_refused_unverified_tool_fails_before_spending(...): ...
def test_no_whatsapp_dependency(): ...              # kaynakta "wa" parametresi/import yok
```

- [ ] **Step 2: FAIL gör.**
- [ ] **Step 3: Uygula.** Adım anahtarları: `plan`, `<scene>/keyframe/<i>`, `<scene>/voice`, `<scene>/step/<i>`, `<scene>/qa`, `montage`, `final_qa`. `render()` değiştirilmez: `gateway.run("lora_render", args)` çağrısını `run_priced("reels_keyframe", ENDPOINTS[...], args, PRICES_USD[...], extra=...)`'e çeviren küçük bağdaştırıcı verilir. Bütçe: `spent_for + sıradaki + REEL_RESERVE_USD (0.20) > cap` veya `guard.can_spend(...)` false ise `BudgetStop`. Çıktı: `video.url`, `images[0].url` veya `audio.url`.
- [ ] **Step 4: PASS gör.**
- [ ] **Step 5: Commit** `feat: reel step runner with per-video budget`

### Task 9: Yürütücü: yeniden deneme, devam, redo

**Files:**
- Modify: `src/keira/reels/produce.py`
- Test: `tests/test_reels_resume.py`

**Interfaces:**
- Produces: `ReelRunner.resume_unfinished() -> list[str]`; `.resume(reel_id, *, cap_usd: float) -> ReelState`; `.redo(reel_id, scenes: list[str], note: str | None) -> ReelState`.

- [ ] **Step 1: Failing testler**

```python
def test_restart_mid_kling_uses_resume_not_new_request(...):
    # submitted + request_id -> resume_priced 1, run_priced 0
def test_done_steps_are_not_paid_again(...): ...
def test_only_bad_scene_is_regenerated(...): ...
def test_scene_attempts_stop_at_three(...): ...          # failed, hangi sahne yazıyor
def test_technical_error_retries_twice_then_fallback(...): ...
def test_failure_names_the_step(...): ...
def test_unknown_outcome_is_counted_and_not_blindly_retried(...): ...
def test_resume_with_higher_cap_continues(...): ...
def test_resume_with_lower_cap_than_spent_refused(...): ...
def test_redo_resets_only_named_scenes_and_keeps_cap(...): ...
def test_needs_budget_jobs_are_not_auto_resumed(...): ...
def test_corrupt_state_is_skipped_on_startup(...): ...
```

- [ ] **Step 2: FAIL gör.**
- [ ] **Step 3: Uygula.** `on_submit`, `request_id`'yi `submitted` olarak sonuç beklenmeden yazar.
- [ ] **Step 4: PASS gör.**
- [ ] **Step 5: Commit** `feat: reel resume, scene retries and redo`

### Task 10: Uç noktalar, açılış ve katalog fiyatları

**Files:**
- Modify: `src/keira/app.py`, `src/keira/jobs.py` (`_LOCKS["reels"]`, `make_reel_runner(settings)`), `src/keira/reels/catalog.py`, `.env.example`
- Test: `tests/test_reels_routes.py`

**Interfaces:**
- Consumes: `ReelRunner`, `jobs.with_lock`.
- Produces: spec §9'daki uç noktalar; `create_app(..., reels: ReelRunner | None = None)`.

- [ ] **Step 1: Failing testler**

```python
def test_all_reel_routes_require_admin(client): ...         # parametrize
def test_produce_needs_idea_or_brief(client): ...           # 400
def test_produce_unknown_idea_404(client): ...
def test_produce_while_busy_409(client): ...
def test_produce_over_monthly_budget_reports_reason(client): ...  # {"ok": False, "reason": "budget"}
def test_status_shows_steps_and_leaks_no_tokens(client): ...
def test_video_404_until_done(client): ...
def test_reel_id_path_traversal_rejected(client): ...
def test_startup_resumes_unfinished_in_background(...): ...
def test_not_configured_503(client): ...
```

- [ ] **Step 2: FAIL gör.**
- [ ] **Step 3: Uygula.** `reel_id` regex: `^r\d{8}-[0-9a-f]{6}$`. `reference_video` yalnızca `data/reels/references/` altındaki bir dosya adı veya https URL olabilir.
- [ ] **Step 4: Katalog fiyatlarını doğrula.** fal model sayfalarından `kling_i2v`, `motion_transfer`, `lipsync`, ElevenLabs fiyat sayfasından `elevenlabs_tts` için uç nokta, birim ve fiyatı al; `input_note`'u yaz; `verified_on` doldur. Ücretli çağrı yapma. Bulunamayan fiyat boş kalır ve raporda belirtilir.
- [ ] **Step 5: PASS gör**, tüm suite yeşil.
- [ ] **Step 6: Commit** `feat: reels admin routes, startup resume, verified prices`
