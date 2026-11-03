# Keira — AI Influencer Tasarım Dokümanı

Tarih: 2026-10-22 · Durum: Onay bekliyor

## 1. Amaç ve başarı ölçütü

**Amaç:** Para kazanmak — marka iş birlikleri, sponsorluk, affiliate.

**Ne yapıyoruz:** Instagram'da, AI olduğu açıkça belirtilmiş bir sanal influencer. Her gün günlük hayatından story'ler, haftada 3 feed postu ve 2–3 reels paylaşıyor. İçeriği sistem üretir, kullanıcı WhatsApp'tan günlük toplu onay verir, sistem resmi API ile paylaşır ve istatistikleri analiz eder.

**Başarı:**
- Her gün kesintisiz paylaşım.
- Keira'nın yüzü her karede tutarlı.
- Kullanıcıya günde 2–3 dakikalık iş düşüyor.
- Aylık maliyet 100 $ civarında kalıyor.
- Takipçi ve etkileşim büyümesi haftalık raporla izleniyor ve plan buna göre ayarlanıyor.

**Kapsam dışı (şimdilik):** TikTok, yorum ve DM'lere cevap. İkisi de sonraki aşamalarda ele alınacak.

## 2. Persona

| | |
|---|---|
| Kullanılan isim | **Keira** (her yerde) |
| Tam adı | Keira Han (sadece marka iş birlikleri, sözleşme, basın) |
| Korece adı | Seorin (한서린) — nadiren, samimi bir hikâye anı olarak |
| Yaş | 24 |
| Hikâyesi | Seul'de büyüdü, 22 yaşında moda okumak için LA'e taşındı. Silver Lake'te bir vintage dükkânında stilist yardımcısı, Koreatown'da bir stüdyo dairede yaşıyor. |
| Kişilik | Sıcak, kuru mizahlı, kendiyle dalga geçebilen biri. Vintage ve ikinci el alışveriş tutkunu, buzlu americano içiyor, pazar günleri çiftçi pazarına gidiyor, film kamerası kullanıyor. İngilizce konuşuyor, arada tek tük Korece kelime ("aigoo", "daebak") kullanıyor. |
| Niş | Moda ve şehir hayatı (LA) |
| Hesap adı adayları | `@keira.inla`, `@keira.everyday`, `@itskeira.la`, `@keira.daily`. Profilde görünen ad: "Keira" |

**Görsel kimlik:** Referans fotoğraf `references/keira-reference.webp` (ChatGPT ile üretildi; OpenAI şartlarına göre ticari kullanıma uygun).

- **Sabit (asla değişmez):** Fotoğraftaki bütün doğal özellikler. Yüz hatları, ten, beninin yeri (fotoğraftaki konumu), uzun dağınık koyu saç ve kâkül.
- **Değişken:** Küpe ve takılar, kıyafet, makyaj, mekân, ışık.

**İçerik ayakları:**
1. Kombinler (OOTD, bir parça–üç kombin, ikinci el alışverişte bulduğu parçalar)
2. LA mekânları
3. Seoul vs LA karşılaştırmaları (reels'ın ana motoru)
4. Gündelik anlar

**Şeffaflık:** Bio'da "virtual creator · AI-generated ✨" yazar, her paylaşımda Instagram'ın AI etiketi kullanılır. Keira yeri geldiğinde sanal olduğuyla şakalaşabilir.

**Sınırlar:**
- Ürün sonucu iddiası yok. Ürünü gösterir, kombinler, ama "işe yaradı" demez (FTC).
- Siyaset ve hassas konular yok.
- Gerçek kişileri taklit etmek yok.
- İş birliği olmadan belirli bir işletmeyi "oradaydım" diye etiketlemek yok. Mahalleler ve halka açık yerler serbest.

## 3. İçerik akışı

| Tür | Sıklık | Not |
|---|---|---|
| Story | Her gün 3–6 kare, LA saatiyle 08–09 / 11–13 / 15–17 / 19–21 (sabah ve akşam şart) | Yaklaşık yarısı Keira'nın gözünden (POV); kısa, rahat yazılar, her story'de olmak zorunda değil, yeri görsele göre |
| Feed postu | Haftada 1 (günü haftalık plan seçer) | Photo dump: 3–7 fotoğraf (videolar 2b'de), kısa caption |
| Reels | Haftada 2 (günlerini haftalık plan seçer) | Video üretimi 2b'ye kadar sabah özetinde fikir olarak gelir |

- **Tarz (kullanıcı geri bildirimi, 24 Ekim):** Rahat ve cozy giyim; poz yok, doğal anlar; başlangıçta çoğunlukla selfie, arada bir arkadaşın çektiği kareler; 20–30 yaş, chill bir dil.
- **Fotoğraf kalitesi (kullanıcı geri bildirimi, 4 Kasım):** Her kare profesyonel kamera işi gibi durmasın. Yaklaşık yarısı temiz, kalanı gündelik telefon çekimi: hafif bulanık, hareketli, eli titremiş, düşük ışıkta grenli ya da soluk. Planner her kare için `capture` seçer; bulanıklık QA'dan sonra eklenir, yazı net kalır.
- **Post'larda story'lerden yararlanma (kullanıcı geri bildirimi, 4 Kasım):** Post dump'larındaki fotoğraf ve videolar, iyi etkileşim alan story'lerin yazısız hâli olabilir. Ham (yazısız) görseller her gün `items/*.raw.png` olarak saklanır; story istatistikleri kaybolmadan çekilip bu seçimde kullanılır (bkz. bölüm 6).
- **Haftalık hikâye çizgisi:** Her pazar o haftanın küçük bir hikâyesi kurulur, günlük story'ler bu hikâyeyi ilerletir.
- **Hayat günlüğü:** Ne giydiği, nerede olduğu, hikâyenin hangi aşamada kaldığı kaydedilir. Sabit mekânlar (dairesi, dükkân, favori kafesi) hep aynı görünür.
- **Gerçek dünya bağlamı:** LA'in hava durumu, bayramlar ve özel günler (Halloween, Thanksgiving vb.) içeriğe yansır.
- **API kısıtları:**
  - API ile atılan story'lere anket, soru ya da link çıkartması eklenemiyor.
  - API ile atılan reels'lara Instagram'ın trend müzikleri eklenemiyor.
  - Bunlardan biri gereken günlerde sabah mesajındaki **"✋ Bugün elle"** bölümünde, kullanıcının elle ne yapacağı tek tek yazar.

## 4. Mimari

Bir Python uygulaması ve bir veritabanı, Railway'de 7/24 çalışır. Medya dosyaları Cloudflare R2'de tutulur, çünkü Instagram medyayı herkese açık bir linkten çekiyor.

| Birim | Görevi | Bağımlılığı |
|---|---|---|
| **Planner** | Haftalık hikâye çizgisini ve günlük planı çıkarır: anlar, kombinler, caption'lar, promptlar, elle yapılacaklar. | Claude API, Hafıza |
| **Generator** | Görsel (Keira LoRA ve referans fotoğraf), video (Kling vb.) ve ses (ElevenLabs) üretir. | fal.ai, ElevenLabs |
| **QA Check** | Görseli kontrol eder: yüz Keira mı, ben yerinde mi, parmaklar, bozuk yazılar, uyumsuz takılar. Hatalıysa en fazla 3 kez yeniden ürettirir. | Claude API (görsel analiz) |
| **Approval Bot** | Sabah özetini ve önizlemeleri gönderir, butonları ve yeniden üretim notlarını işler. | WhatsApp Cloud API (Meta test numarası) |
| **Publisher** | Onaylı içeriği zamanında paylaşır, AI etiketini ekler, hata olursa yeniden dener. | Instagram Graph API, R2 |
| **Analytics** | Insights verilerini toplar, pazar raporunu ve öğrenimleri üretir. | Instagram Graph API |
| **Hafıza** | Hayat günlüğü, içerik kuyruğu, paylaşım geçmişi, metrikler, maliyetler ve öğrenimler. | Postgres |
| **Budget Guard** | Her üretim çağrısının maliyetini kaydeder ve aylık sınırı uygular. | Hafıza |

**Günlük akış (TR saati; LA ile fark yaz saatinde 10, kış saatinde 11 saat):**
1. Gece / sabah erken: Planner o LA gününün planını çıkarır → Generator içeriği üretir → QA kontrol eder.
2. **10:00:** WhatsApp özeti gelir: içerik sayısı, hikâye, elle yapılacaklar, maliyet. Butonlar: [Hepsini onayla] [Tek tek bakacağım].
3. Tek tek bakılırsa her içerik için [Onayla] [Reddet] [Yeniden üret + not].
4. **16:00:** Onay gelmediyse hatırlatma gönderilir.
5. **İlk paylaşım saatinde (LA 08:00) hâlâ onay yoksa:** QA'dan geçmiş story'ler paylaşılır. Reels ve feed postları onayı bekler.
6. Publisher içerikleri LA saatine göre gün boyunca paylaşır.

Saatler sistemde LA saati olarak tutulur, TR karşılıkları hesaplanır. Böylece yaz saati geçişleri otomatik doğru işler.

## 5. Hata durumları

- **Üretim başarısız olursa** (servis hatası ya da QA 3 denemede geçemezse): O içerik plandan düşer ya da yedek bir içerik konur. Sabah mesajında belirtilir.
- **Paylaşım başarısız olursa:** 3 kez yeniden dener, sonra WhatsApp'tan bildirir.
- **Instagram erişim anahtarı** (60 gün geçerli): Otomatik yenilenir. Yenileme başarısız olursa süresi dolmadan 7 gün önce uyarı gönderilir.
- **Bütçe:** Aylık sınır 100 $. 80 $'da uyarı gelir. 100 $'da video ve ses üretimi durur, story görselleri devam eder.
- **Story verileri:** Story'ler 24 saatte kaybolduğu için istatistikleri kaybolmadan önce çekilir.

## 6. İstatistik ve öğrenme

- **Post ve reels:** Erişim, izlenme, beğeni, yorum, kaydetme, paylaşım, profil ziyareti. Paylaşımdan sonraki 1., 3. ve 7. günlerde ölçülür.
- **Story:** Görüntülenme, ileri ve geri geçiş, çıkış oranı. En iyi story'ler, haftanın photo dump'ı için yazısız hâlleriyle aday olur.
- **Hesap:** Günlük takipçi sayısı. 100 takipçiden sonra kitle dağılımı.
- **Pazar raporu (TR 20:00, WhatsApp):** Takipçi değişimi, en iyi ve en zayıf içerik, öğrenimler, bu haftanın planındaki değişiklikler.
- **Öğrenme döngüsü:** Öğrenimler kaydedilir, Planner sonraki haftaları buna göre planlar.
- **Para kazanma eşikleri:** Affiliate ve marka eşikleri takip edilir. Eşiğe yaklaşınca otomatik bir medya kiti hazırlanır. Programların kesin şartları o aşamada doğrulanacak.
- **Aylık strateji görüşmesi:** Claude Code'da, kullanıcıyla birlikte.

## 7. Yüz tutarlılığı

1. Referans fotoğraftan, yüz koruyan bir referans görsel modeliyle (fal.ai) 30–40 aday görsel üretilir: farklı açılar, ışıklar, kıyafetler.
2. Kullanıcı en tutarlı 20–25 tanesini seçer.
3. Bu görsellerle Keira'ya özel bir Flux LoRA eğitilir (tek seferlik, yaklaşık 2–5 $).
4. Bundan sonraki bütün üretimde LoRA kullanılır, gerekirse referans fotoğrafla birlikte. QA her görseli referansla karşılaştırır.

Model adları ve fiyatlar uygulamaya başlarken güncel hâliyle doğrulanacak.

## 8. Maliyet (aylık tahmin)

| Kalem | Tutar |
|---|---|
| Görsel üretimi (fal.ai) | 15–25 $ |
| Video üretimi (haftada 2–3 reels) | 30–60 $ |
| Ses (ElevenLabs) | 5–22 $ |
| Claude API (plan ve QA) | 5–15 $ |
| Railway | ~5 $ |
| Cloudflare R2 | 0–1 $ |
| WhatsApp mesajları | 0–2 $ |
| **Toplam** | **~100 $** (Budget Guard ile sınırlı) |

## 9. Aşamalar

Her aşamanın kendi uygulama planı olacak.

1. **Temel ve yüz:** Proje iskeleti, ayarlar ve `.env`, karakter dosyası (persona + görsel kurallar), fal.ai entegrasyonu, veri seti üretimi ve seçimi, LoRA eğitimi. *Bitti sayılması için:* Keira istenen sahnede tutarlı üretilebiliyor.
2. **Üretim hattı:** Planner, Generator, QA, Hafıza ve Budget Guard yerelde çalışıyor. Bir günün içeriği bir klasöre üretiliyor. Bir hafta kuru prova yapılıyor.
3. **Onay ve paylaşım:** WhatsApp botu, Publisher, Railway ve R2 kurulumu, kuru prova modu. → **Yayına çıkış.**
4. **İstatistik:** Insights toplama, pazar raporu, öğrenme döngüsü.
5. *Sonra:* Yorum cevap taslakları, TikTok.

**Kullanıcının yapacakları** (hesap açmak ve şifre girmek yalnızca kullanıcıya ait):
- **1. aşama:** fal.ai hesabı ve API anahtarı (yaklaşık 10 $ bakiye), Anthropic API anahtarı.
- **3. aşama:** Instagram hesabı (Creator), ona bağlı bir Facebook sayfası, Meta geliştirici uygulaması (Instagram ve WhatsApp ürünleriyle), Railway ve Cloudflare hesapları.
- **Reels başlarken:** ElevenLabs hesabı.

## 10. Test

- **Otomatik testler:**
  - Saat dilimi hesapları: LA ile TR arası, yaz saati geçişleri (ABD 1 Kasım 2026'da kış saatine geçiyor, ilk paylaşım TR 18:00'den 19:00'a kayıyor; TR'de yaz saati yok).
  - Bütçe koruması.
  - Onay durumları ve "onay gelmezse" kuralı.
  - Plan çıktısının ayrıştırılması.
  - Publisher'ın yeniden deneme mantığı.
- **Kuru prova modu:** Her şey çalışır, ama paylaşım yerine ne paylaşılacağı kaydedilir.
- **Gizli bilgiler:** Bütün anahtarlar `.env`'de durur, `.env` git'e girmez.
