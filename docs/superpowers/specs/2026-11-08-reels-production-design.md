# Reels — Video Üretimi Tasarım Dokümanı

Tarih: 2026-11-08 · Durum: Kullanıcı incelemesi bekliyor

## 1. Amaç ve kapsam

Reels hattının ikinci alt sistemi. Sohbette seçilen bir fikri, Kei'nin yüzüyle tutarlı, paylaşıma hazır dikey bir videoya dönüştürür. İlk iki video 2026-11-15 haftasında üretilip paylaşılacak.

**Temel ilke: sabit video türü yok.** Sistem "dans videosu" ya da "kıyafet videosu" gibi kalıplar bilmez. Daha önce hiç görülmemiş bir trend de aynı yoldan üretilebilmelidir. Sahne teknikleri kapalı bir liste değil, genişletilebilir bir araç kutusudur.

**Başarı ölçütleri:**
- Seçilen fikir, sahne sahne onay istemeden bitmiş videoya dönüşüyor.
- Kei'nin yüzü sahneler boyunca tutarlı; ekran yazıları bozuk değil.
- Video başına harcama, kullanıcı aksini söylemedikçe 5 $'ı geçmiyor.
- Sunucu yeniden başlasa bile biten adım için ikinci kez ödeme yapılmıyor.

**Kapsam dışı:**
- Instagram ve TikTok'a otomatik yayın (alt sistem 3). İlk videoları kullanıcı elle paylaşır.
- Higgsfield. Yalnızca konuşmalı videolarda fal'ın dudak senkronu yetmezse karşılaştırma için değerlendirilir.
- Üretim sırasında WhatsApp mesajı. Şükrü bu hatta hiçbir şey göndermez. Yayın geldiğinde yalnızca "🎬 Video paylaşıldı." yazacak.

## 2. İş akışı

1. Trend raporundan fikirler sohbette birlikte seçilir. Kullanıcı rapor dışı kendi fikrini de getirebilir.
2. Claude Code, seçilen fikir için `POST /admin/reels/produce` çağrısıyla üretimi başlatır. Aynı anda tek video üretilir.
3. Sunucu sırayla planı yazar; kareleri, sahneleri ve sesi üretir; kalite kontrolünden geçirir; montajı yapar.
4. Claude Code bitmiş videoyu indirir, kendisi de izler ve sohbette kullanıcıya sunar.
5. Son kontrolü kullanıcı yapar. Beğenmezse notuyla yeniden üretim, 5 $ sınırı içinde kalıyorsa sormadan yapılır.
6. Kullanıcı videoyu Instagram ve TikTok'ta elle paylaşır; Claude hangi trend sesinin seçileceğini ve nasıl hizalanacağını yazar.

## 3. Planlama

Planı Claude yazar. Girdiler: trend analizi (`TrendAnalysis`) ve örnek video kareleri, Kei'nin karakter dosyası, LA hava durumu kuralları, araç kataloğu ve varsa kullanıcı notu.

Claude önce trendi neyin çalıştırdığını yazar: espri, geçiş, ses, kurgu ya da kamera hareketi. Sonra sahneleri serbestçe tarif eder ve her sahne için kullanılacak araçları sırayla seçer.

Plan şeması:

```
ReelPlan
  concept, trend_mechanic
  sound: none | speech | trend_sound (ad, başlangıç saniyesi, hizalama notu)
  scenes[]:
    id, goal, duration_s
    keyframes[]: prompt, framing         # 0, 1 veya 2 başlangıç karesi
    steps[]: tool, inputs                # katalogdaki araçlar, sırayla
    line                                 # varsa Kei'nin repliği
  edits[]: montaj işlemleri              # §6
  overlays[]: metin, sahne, zamanlama
  est_usd
```

Sınırlar: format 9:16. Hedef süre 6–20 saniye ve 2–5 sahne, ancak bu yalnızca varsayılandır; trend gerektiriyorsa plan aşabilir. Kesin üst sınır 60 saniye. Plan tahmini en fazla 3,5 $ olabilir; kalan pay yeniden denemeler içindir. Tahmin bunu aşarsa Claude bir kez kısaltarak yeniden planlar, yine aşıyorsa iş durur ve kullanıcıya sorulur.

`ProductionNote.technique` (rapordaki `t2v / i2v / motion_transfer`) yalnızca bilgi amaçlıdır; üretim buna bağlı değildir.

## 4. Araç kataloğu

Her araç bir katalog kaydıdır:

```
ToolEntry: name, endpoint, provider (fal | elevenlabs),
           unit (per_call | per_second | per_1k_chars), usd, verified_on, input_schema_note
```

İlk katalog:

| Araç | Sağladığı |
|---|---|
| Kei yüz modeliyle görsel (mevcut flux LoRA) | Her türlü başlangıç karesi |
| Kling 2.6 Pro görselden video (~0,07 $/sn) | Serbest hareket, kamera, ilk kare → son kare geçişi |
| Hareket aktarımı (Wan Animate veya Kling motion control) | Referans videodaki hareketi Kei'ye geçirme |
| ElevenLabs TTS | Kei'nin sesi |
| fal dudak senkronu | Konuşma veya bir sese dudak oynatma |
| ffmpeg montajı (§6) | Kurgu ve efektler |

**Yeni araç:** `produce` isteği ek katalog kayıtları taşıyabilir. Böylece fal'daki yeni bir model kod değişikliği ve deploy olmadan denenebilir. Araç, `FalGateway`'in yeni `run_priced(kind, endpoint, arguments, usd)` metoduyla adıyla çağrılır.

**Fiyat kuralı:** `verified_on` alanı boş olan araç çalıştırılmaz. Hareket aktarımı ve dudak senkronu fiyatları uygulamadan önce fal sayfalarından doğrulanır.

**Bugünkü modellerle inandırıcı çıkmayan trend:** Sistem ya da Claude bunu açıkça söyler, en yakın versiyonu önerir, karar kullanıcınındır. Karmaşık el-nesne etkileşimleri ve birden fazla kişinin temas ettiği sahneler bilinen zayıf noktalardır.

## 5. Sabit kurallar

- **Ekran yazıları** yalnızca montajda, bizim fontumuzla eklenir. Modelin videoya yazı yazmasına izin verilmez.
- **Kei'nin sesi** bir kez seçilip sabitlenir: 24 yaşında, hafif Kore aksanlı İngilizce konuşan genç kadın. İlk konuşmalı videodan önce kullanıcıya 2–3 örnek dinletilir; ses kimliği ayarlara yazılır.
- **Dans ve hareket referansı** stok video ya da kullanıcının çektiği videodur. Başkasının videosu girdi olarak kullanılmaz.
- **Trend sesi dosyaya gömülmez.** Kurgu sesin ritmine göre yapılır; dudak oynatma gerekiyorsa ses yalnızca senkron girdisi olarak kullanılır. Son dosyada Kei'nin kendi konuşması dışında ses yoktur.
- **Kei içerik kuralları** (LA havasına göre kıyafet, özgüvenli pozlar) başlangıç karelerinde de geçerlidir.

## 6. Montaj

ffmpeg ile çıktı: 1080×1920, H.264 + AAC, 30 fps, `+faststart`.

Plan, ffmpeg komutu yazamaz; yalnızca tanımlı işlemleri kullanır: kırpma, hızlandırma, yavaşlatma, ters oynatma, donma, bölünmüş ekran, sert kesme, geçiş, fotoğraf dizisi, ekran yazısı. Yeni bir kurgu efekti gerekirse küçük bir kod eklemesiyle listeye girer. Bu kısıt, modelden gelen metnin komut satırına ulaşmasını engeller.

Montaj para harcamaz; sonucu beğenilmezse sahneler yeniden üretilmeden tekrar çalıştırılabilir.

## 7. Kalite kontrol

1. **Başlangıç kareleri:** mevcut foto kontrolünden geçer. Kötü kareler video üretimine para harcanmadan elenir.
2. **Her sahne:** Claude videodan kareler alıp yüzün Kei'ye benzerliğine, el ve parmak bozulmalarına ve sahnenin plandaki amaca uyup uymadığına bakar. Yalnızca kötü sahne yeniden üretilir; sahne başına en fazla 3 deneme.
3. **Bitmiş video:** çözünürlük, süre, siyah kare ve (konuşma varsa) ses izinin varlığı otomatik kontrol edilir, Claude bütünü bir kez daha değerlendirir. Dudak-ses uyumu karelerden anlaşılamadığı için burada denetlenmez; kullanıcının son kontrolünde yakalanır.

Claude videoyu tek tek karelerden gördüğü için hareketin doğallığını tam ölçemez. Bu tür kusurlar kullanıcının son kontrolünde yakalanır.

## 8. Bütçe

- Deftere yeni türler yazılır: `reels_plan`, `reels_keyframe`, `reels_video`, `reels_voice`, `reels_qa`. Her kayıtta `reel_id` bulunur.
- Bu türler `REELS_KINDS` kümesindedir ve `HARD_STOP_KINDS`'a eklenir, yani aylık 100 $'a dahildir.
- **Günlük 5 $ üretim sınırının dışındadır.** Aksi hâlde tek bir video o günün story üretimini durdururdu.
- **Video sınırı:** her ücretli çağrıdan önce `harcanan + sıradaki adım + montaj sonrası kontrol payı > sınır` ise iş durur. Sınır varsayılan olarak 5 $'dır.
- Durunca o ana kadar çıkan parçalar saklanır, kullanıcıya gösterilip sorulur. "Devam" derse o video için yeni sınır `resume` isteğiyle verilir.
- **Başlangıç kapısı:** aylık limitte video sınırından az kaldıysa üretim hiç başlamaz.
- **Sonucu okunamayan çağrı:** ücret kesilmiş olabileceği için katalog fiyatı üzerinden deftere yazılır.

**Tahmini maliyet:** üç sahneli, 5'er saniyelik bir video ilk denemede yaklaşık 1,5–2 $ tutar. Kling ≈ 1,05 $, kareler ≈ 0,10 $, plan ve kalite kontrol ≈ 0,30–0,50 $.

**Aylık tablo (en kötü durum):**

| Kalem | Ay başına |
|---|---|
| Haftada 2 video, hepsi 5 $'a kadar | ≈ 40 $ |
| Trend taraması (21 Kasım sonrası) | ≈ 25 $ |
| Günlük story üretimi (tahmin, ~1 $/gün) | ≈ 30 $ |
| **Toplam** | **≈ 95 $** |

Sınıra yakın ama sığıyor; videolar genelde 5 $'ın altında kalacağı için gerçek toplam daha düşük beklenir. Story kalemi ölçüm değil tahmindir: canlı defter şu an buradan okunamıyor. Bu yüzden salt okunur `GET /admin/spend/{yyyy-mm}` eklenir (tür bazında toplam, monthly_limit ve kalan).

## 9. Durum saklama ve hata yönetimi

Her video `data/reels/<reel_id>/` altında tutulur: `state.json`, `plan.json`, kareler, sahneler, ses, `final.mp4`.

Her adımın durumu `state.json`'a atomik yazılır: `pending`, `submitted` (fal request id ile), `done`, `failed`. Sunucu açılışta yarım kalan işleri devam ettirir. `submitted` durumundaki adım için yeni istek atılmaz, mevcut sonuç fal'dan alınır.

Model hatası veya zaman aşımında adım en fazla 2 kez tekrar denenir, katalogda yedek model varsa ona geçilir. Yine başarısız olursa iş `failed` olur, hangi adımda takıldığı durumda yazar. Claude Code bunu sohbette bildirir.

**Uç noktalar** (hepsi admin korumalı):

| Uç nokta | İş |
|---|---|
| `POST /admin/reels/produce` | `week` + `idea_id` veya serbest `brief`, `note`, `extra_tools`, `reference_video` |
| `GET /admin/reels/{id}` | Durum, adımlar, harcama, kalite notları |
| `GET /admin/reels/{id}/video` | Bitmiş dosya |
| `POST /admin/reels/{id}/resume` | Yeni sınırla devam |
| `POST /admin/reels/{id}/redo` | Notla belirli sahneleri yeniden üretme |
| `GET /admin/spend/{yyyy-mm}` | Aylık harcama özeti |

## 10. Kod yapısı

Yeni paket `src/keira/reels/`:

| Modül | Sorumluluk |
|---|---|
| `models.py` | `ReelPlan`, `Scene`, `Step`, `ToolEntry`, `ReelState` |
| `catalog.py` | Araç kataloğu, fiyat hesabı, doğrulama kuralı |
| `planner.py` | Claude ile plan yazımı ve doğrulaması |
| `voice.py` | ElevenLabs erişimi (tek geçit, deftere yazar) |
| `montage.py` | Tanımlı işlemlerden ffmpeg komutu kurma |
| `quality.py` | Sahne ve bitmiş video kontrolü |
| `produce.py` | Adım yürütücü: durum, bütçe, tekrar deneme, devam |

Değişen dosyalar: `fal_gateway.py` (`run_priced`), `budget.py` (`REELS_KINDS`), `config.py`, `jobs.py` ve `app.py` (uç noktalar, açılışta devam).

## 11. Test

- Otomatik testlerin hiçbiri gerçek ve ücretli servisleri çağırmaz; fal, ElevenLabs ve Claude sahte geçitlerle değiştirilir.
- Kapsam: plan doğrulaması, fiyatı doğrulanmamış aracın reddi, bütçe durdurması, günlük sınırın story'leri etkilememesi, yeniden başlamada çift ödeme olmaması, kötü sahnenin tek başına yeniden üretilmesi, montaj komutlarının güvenliği.
- `montage.py` ortamda gerçek ffmpeg varsa sahte kliplerle uçtan uca denenir; yoksa test atlanır.
- **Gerçek deneme:** kod bitince 15 Kasım'dan önce kısa bir deneme önerilir (tahminen 1–2 $). Kullanıcıya ayrıca sorulur, onaysız çalıştırılmaz.

## 12. Kullanıcıdan gerekenler

- ElevenLabs hesabı ve anahtarın `.env` dosyasına eklenmesi (anahtar sohbete yazılmaz). Şu an `.env` içinde yok.
- TikTok hesabının AI etiketli olarak açılması.
- İlk konuşmalı videodan önce Kei'nin sesini seçmek.
- Dans trendi seçilirse stok referans onayı ya da kısa bir referans videosu.
