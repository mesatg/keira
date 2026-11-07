# Reels — Trend Araştırması Tasarım Dokümanı

Tarih: 2026-11-06 · Durum: Kullanıcı incelemesi bekliyor

## 1. Amaç ve kapsam

Reels, günlük story ve post hattından bağımsız ayrı bir hat. Kei, TikTok ve Instagram'da şu an trend olan videoları kendi tarzında taklit edecek ya da benzerlerini üretecek. Her reels hem Instagram'da hem de kullanıcının açacağı TikTok hesabında eş zamanlı paylaşılacak.

İş üç alt sisteme bölündü. Her biri ayrı spec → plan → uygulama döngüsünden geçecek:

1. **Trend araştırması ve analizi:** bu doküman.
2. **Reels üretimi:** sonraki aşama. Seçilen fikir videoya dönüştürülür; dans gibi trendler için hareket aktarımı (motion transfer) da kullanılabilir.
3. **Yayın:** Instagram Reels ve TikTok. TikTok'a taslak olarak gönderilir, trend sesi kullanıcı uygulamada ekler.

**Bu aşamanın çıktısı:** Haftalık, **elenmemiş** tam bir trend raporu. Sistem bu aşamada hiçbir video üretmez ve hiçbir şey paylaşmaz.

**Başarı ölçütleri:**
- Her hafta zamanında bir rapor çıkıyor.
- Rapordaki sayılar gerçek ve kaynakları linkli.
- En iyi trendlerin analizi, üretim aşamasına doğrudan girdi olacak kadar somut.
- Tarama başına maliyet haftalık 20 $ limitinin altında ve aylık 100 $ sınırı hiç aşılmıyor.

## 2. İş akışı ve karar kuralları

1. Her hafta trend analizi otomatik çalışır.
2. Kullanıcıya **elenmemiş tam liste** sunulur. Hiçbir trend düşürülmez; puan ve notlar yalnızca bilgi içindir.
3. Eleme ve fikir seçimi kullanıcıyla birlikte, sohbette yapılır. Bu aşamada otomatik bir seçim adımı yok.
4. Seçilen fikirle ücretli üretim denemesi ancak kullanıcı onay verirse yapılır (alt sistem 2). Kalite tutmazsa kullanıcıya sorulur ve sıradaki fikre geçilir.
5. Video ve trend verisi tarafında kullanıcıya sormadan ücretli bir aksiyon alınmaz. Tek istisna, kullanıcının onayladığı haftalık otomatik taramadır ve o da bütçe limitine bağlıdır.

## 3. Bölgeler

| Bölge | Ülkeler |
|---|---|
| ABD | US |
| Avrupa ve kuzey | GB, DE, FR, IT, ES, NL, SE, NO, DK, TR |
| Asya | KR, JP |

Ülke bazında trend verisini yalnızca TikTok sağlıyor. Instagram'da ülke kırılımı yok; Instagram tarafı, sabit bir hashtag listesindeki en iyi reels'lar üzerinden "iki platformda da var mı?" sorusunu cevaplamak için kullanılır.

## 4. Mimari

Haftalık tarama her pazar 04:00 TR'de başlar (`trend_scan` işi, APScheduler). Rapor linki aynı gün 10:00 TR'deki sabah onay mesajlarıyla birlikte gönderilir. Aradaki 6 saat, taramanın bitmesi ve gerekirse bir kez yeniden denenmesi için ayrılmıştır. Akış:

```
toplama (Apify) → normalize → birleştirme + puanlama → derin inceleme (ilk 18) → rapor (JSON + HTML) → pazar 10:00 TR sabah mesajlarıyla link
```

### 4.1 Birimler

| Modül | Görevi | Bağımlılıkları |
|---|---|---|
| `trends/apify.py` | `ApifyGateway`: actor çalıştırır, sonucu bekler, dataset'i okur ve maliyeti ledger'a yazar. | httpx, Settings |
| `trends/sources.py` | TikTok ve Instagram actor çıktılarını ortak `TrendSignal` modeline çevirir: platform, ülke, tür (hashtag/ses/video), anahtar, sayılar, örnek video URL'leri, tarih. | yok (saf) |
| `trends/score.py` | Sinyalleri "trend fikri" (`TrendIdea`) altında birleştirir ve 0–100 puan hesaplar. | yok (saf) |
| `trends/media.py` | Örnek videoyu indirir; ffmpeg ile 4–6 kare çıkarır; altyazı varsa onu, yoksa ses dosyasını hazırlar. | httpx, ffmpeg |
| `trends/analyze.py` | Claude ile her trendin yapılandırılmış incelemesini (`TrendAnalysis`) üretir. | ClaudeGateway |
| `trends/report.py` | Haftanın raporunu `data/trends/<hafta>/report.json` olarak kaydeder ve HTML'e çevirir. | store |
| `trends/scan.py` | Uçtan uca akışı yürütür: bütçe kontrolü, kısmi hata toleransı, sonuç özeti. | yukarıdakiler |

Actor seçimi (hangi Apify TikTok ve Instagram actor'ları) uygulama planında, güncel fiyat ve güvenilirlik kontrol edildikten sonra yapılır. Actor ID'leri `config.py`'da sabit olarak tutulur, kodun geri kalanı yalnızca `TrendSignal`'ı görür. Bir actor bozulursa yalnızca `sources.py` ve config değişir.

### 4.2 Veri modeli (özet)

- **`TrendSignal`**: `platform`, `country | None`, `kind`, `key` (normalize edilmiş hashtag, ses ID'si veya video URL'si), `views`, `likes`, `comments`, `shares`, `posts_7d`, `growth_7d | None`, `sample_videos: list[SampleVideo]`, `seen_at`.
- **`TrendIdea`**: `id`, `title`, `signals`, `countries`, `regions`, `platforms`, `score`, `score_parts`, `lifecycle` (`rising` / `peak` / `declining`), `analysis: TrendAnalysis | None`.
- **`TrendAnalysis`**: `summary`, `hook`, `structure` (süre, sahne sayısı, kesim temposu, ekran yazısı kalıbı), `audio` (ses adı, sözlü/müzikli, dile bağlı mı), `why_it_works`, `kei_version` (somut senaryo), `production` (`easy` / `medium` / `hard`, teknik: `t2v` / `i2v` / `motion_transfer`, tahmini deneme maliyeti), `kei_fit` (`low` / `medium` / `high`).

### 4.3 Birleştirme

Aynı hashtag ya da aynı ses farklı ülkelerde ve platformlarda görünüyorsa sinyaller tek bir `TrendIdea` altında toplanır. Anahtar eşleştirmesi deterministiktir:
- Hashtag'ler küçük harfe çevrilir, `#` ve aksanlar kaldırılır.
- Seslerde platformun ses ID'si ve normalize edilmiş başlık kullanılır.

Belirsiz durumlarda trendler ayrı tutulur. Yanlışlıkla birleştirmek, ayrı bırakmaktan daha zararlıdır.

## 5. Puanlama (0–100, deterministik, ücretsiz)

| Bileşen | Ağırlık | Ölçüt |
|---|---|---|
| Yayılım | %30 | Görüldüğü ülke sayısı ve bölge sayısı. 1 ülke düşük puan alır; ≥5 ülke ve ≥2 bölge tam puan alır. |
| İki platform | %20 | Hem TikTok'ta hem Instagram'da varsa tam puan. |
| Büyüme | %25 | Son 7 gündeki kullanım artışı. Yükselişte olan trend tam puan alır, zirvede olan orta, düşüşte olan düşük puan alır ve "geç kalındı" etiketi taşır. |
| Etkileşim | %25 | (beğeni + yorum + 2×paylaşım) / izlenme. Örnek videoların medyanı alınır. |

Eksik veri o bileşenin puanını 0 yapmaz. Bileşen nötr kabul edilir (puanın yarısı) ve raporda "veri yok" diye işaretlenir.

Ek bir sinyal yalnızca yerel dilde sese dayanan trendler için var: Claude analizinde `audio.language_bound = true` çıkarsa raporda bayrak gösterilir. Bu, puanı otomatik düşürmez; seçim kararında kullanılır.

## 6. Derin inceleme

- Puanı en yüksek **18** trend incelenir (sabit, config'den değiştirilebilir).
- Her trend için 2–3 örnek video indirilir ve ffmpeg ile her videodan 4–6 kare çıkarılır.
- Konuşmanın metni şu sırayla bulunur:
  1. Actor çıktısındaki altyazı veya transkript.
  2. Altyazı yoksa fal Whisper ile ses yazıya dökülür (video başına birkaç sent, ledger'a yazılır).
  3. O da başarısız olursa "transkript yok" notu düşülür.
- Claude'a giden girdi: kareler, transkript, açıklama ve hashtag'ler, sayılar ve Kei persona özeti. Çıktı `TrendAnalysis` şemasına uymak zorunda.
- Kullanıcı istediği zaman "bunu da incele" diyebilir. Bu, admin uç noktası `POST /admin/trends/<hafta>/analyze/<idea_id>` ile tek bir trend için çalışır.

## 7. Rapor ve bildirim

**Depolama:**
- Rapor: `data/trends/<hafta>/report.json`
- Kareler: `data/trends/<hafta>/frames/<idea_id>/*.jpg`
- Ham actor çıktıları: `data/trends/<hafta>/raw/`, tekrar puanlama ve hata ayıklama için.

**Web sayfası:**
- `GET /trends/<hafta>?t=<token>`. Token her rapor için rastgele üretilir ve `report.json`'da saklanır. Token'ı bilmeyen sayfayı göremez.
- Sayfanın üstünde incelenen trendler kart olarak gösterilir. Her kartta: puan ve bileşenleri, ülke bayrakları, platformlar, yaşam döngüsü, örnek video linkleri, kareler ve analiz.
- Altında **kalan tüm trendler** bir tabloda listelenir: puan, ülkeler, platformlar, linkler. Hiçbir trend gizlenmez.
- `GET /trends?t=<token>` geçmiş haftaların arşivini gösterir.
- Kareler `/trends/<hafta>/frames/...` adresinden aynı token ile sunulur.

**WhatsApp:** Pazar günleri 10:00 TR'de `morning` işi, günün onay mesajlarının (şablon, özet, butonlar) hemen ardından trend raporunun link ve kısa özetini de gönderir. Böylece kullanıcıya hepsi tek seferde gelir:

> "📊 Haftanın trend raporu hazır: 87 trend, 18'i detaylı incelendi. İlk 3: …. Link: …"

Ek kurallar:
- Kullanıcı o sabah erken yazdıysa günün özeti zaten gitmiş olur ve `morning` özeti tekrar göndermez. Trend duyurusu yine 10:00'da tek başına gönderilir.
- Gönderim WhatsApp'ın 24 saat penceresi dışında kaldığı için reddedilirse duyuru bekletilir. Kullanıcı Şükrü'ye bir sonraki yazdığında hemen gönderilir.
- Duyuru bir kez yapılır (`announced_at`).

10:00'da rapor hazır değilse:
- Tarama sürüyorsa Şükrü "rapor hâlâ hazırlanıyor" yazar ve rapor bittiğinde linki gönderir.
- Tarama başarısız olduysa nedenini yazar.

## 8. Bütçe

- Ledger'a yeni kalemler eklenir: `kind: "trends"` (Apify), `"trends_analysis"` (Claude), `"trends_transcribe"` (fal).
- **Haftalık tarama limiti 20 $** (2026-11-07 kullanıcı kararı: aylık 100 $ aşılmadığı sürece maliyet düşürülmez; bugünkü fiyatlarla tam tarama ≈ 16 $, 21 Kasım'dan sonra ≈ 5–6 $). Tarama başlamadan, ayarlı actor limitleri (`maxItems`) ve sabit birim fiyatlarla bir maliyet tahmini hesaplanır. Tahmin limiti aşarsa tarama başlamaz ve Şükrü kullanıcıya haber verir.
- Tarama sırasında gerçek harcama izlenir. Limite yaklaşılırsa derin inceleme kalan trendlerde durdurulur ve rapor kısmi olarak çıkar.
- `trends*` kalemleri üretimin günlük 5 $ limitine sayılmaz ve ona takılmaz (story üretimini aç bırakmamak için). Aylık 100 $ limitine sayılır: `HARD_STOP_KINDS`'a eklenir, yani ay içindeki toplam harcama (üretim dahil) 100 $'a dayanınca trend harcaması durur.
- Apify'ın gerçek maliyeti, actor çalışmasının döndürdüğü kullanım verisinden (`usageTotalUsd`) ledger'a yazılır.

## 9. Hatalar

| Durum | Davranış |
|---|---|
| Bir ülkenin veya platformun actor'u başarısız oldu | Rapor yine çıkar, başlıkta "JP verisi alınamadı" gibi bir not olur. |
| Apify tamamen çöktü veya API anahtarı yok | Aynı gün 07:00 TR'de tek bir yeniden deneme yapılır. O da başarısız olursa 10:00 TR mesajında Şükrü nedenini bildirir. |
| Video indirilemedi veya ffmpeg hata verdi | Trend raporda kalır, analiz yalnızca sayılar ve açıklama ile yapılır ya da "inceleme yapılamadı" notu düşülür. |
| Claude çıktısı şemaya uymadı | Bir kez yeniden denenir, olmazsa "inceleme yapılamadı" notu düşülür. |
| Aynı hafta için tarama zaten var | Yeniden çalışmaz. Admin uç noktası `force` ile kullanıcı onayıyla tekrar çalıştırılabilir. |

## 10. Kurulum

Kullanıcı tarafında:
- Apify hesabı açılır. Ücretsiz plan ayda 5 $ kredi veriyor; gerekirse kredi eklenir.
- `APIFY_TOKEN` `.env` dosyasına ve Railway'e eklenir. Anahtar sohbete yapıştırılmaz.

Sistem tarafında:
- `Dockerfile`'a `ffmpeg` eklenir (apt).

TikTok hesabı bu aşamada gerekmiyor; alt sistem 3'te gerekecek.

## 11. Test

Testlerde hiçbir gerçek veya ücretli API çağrılmaz. `FakeApify`, `FakeClaude` ve sahte video ve ffmpeg girdileri kullanılır. Test edilenler:
- `sources`: örnek actor JSON'larından `TrendSignal` üretimi, eksik alanlar.
- `score`: birleştirme kuralları, ağırlıklar, eksik verinin nötr sayılması, yaşam döngüsü.
- `scan`: bütçe tahmini limiti aşınca taramanın başlamaması, kısmi hata, aynı haftanın tekrar çalışmaması.
- `report` ve app: HTML'de tüm trendlerin listelenmesi, token kontrolü, duyurunun pazar 10:00 TR'de onay mesajlarının ardından tek sefer gönderilmesi (özet daha önce görüldüyse tek başına), pencere dışında reddedilen duyurunun kullanıcı yazınca gönderilmesi, rapor hazır değilken "hâlâ hazırlanıyor" mesajı.

İlk gerçek tarama, uygulama bittikten sonra kullanıcının onayıyla elle tetiklenir. Tahmini maliyeti haftalık limitin altındadır ve kullanıcıya önceden söylenir.

## 12. Kapsam dışı

- Video üretimi (alt sistem 2).
- Yayın: Instagram Reels ve TikTok (alt sistem 3).
- Otomatik fikir seçimi ve WhatsApp üzerinden seçim butonları.
- Instagram'da ülke bazlı trend verisi; böyle bir kaynak yok.
