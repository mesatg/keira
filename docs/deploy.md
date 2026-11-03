# Railway'e kurulum

Keira tek bir Docker servisi olarak çalışır: webhook, medya servisi, zamanlanmış işler (üretim 07:00, sabah mesajı 10:00, hatırlatma 16:00 İstanbul saati; yayın her dakika) ve admin uçları aynı süreçte.

## 1. Proje ve servis

Seçeneklerden biri:

- **CLI ile (yerel klasörden):**
  ```
  npm i -g @railway/cli
  railway login
  railway init          # yeni proje oluştur
  railway up            # Dockerfile ile build edip yükler
  ```
- **GitHub ile:** Railway panelinde New Project, Deploy from GitHub repo, bu repoyu seç. `railway.json` Dockerfile build'ini, `/health` healthcheck'ini ve "hata olursa yeniden başlat" politikasını zaten tanımlar.

## 2. Volume (kalıcı veri)

Servis, Settings, Volumes, **Add Volume**; mount path: `/data`. Planlar, görseller, harcama defteri, medya tokenları ve yenilenen Instagram tokenı burada durur. Volume olmadan her deploy'da veri silinir.

## 3. Ortam değişkenleri

Servis, Variables bölümüne ekle (değerleri `.env` dosyandan kopyala; hiçbirini repoya yazma):

| Değişken | Not |
| --- | --- |
| `DATA_DIR` | `/data` |
| `PUBLISH_POSTS` | `false` (post'lar ilk günlerde yayınlanmaz; hazır olunca `true`) |
| `PUBLIC_BASE_URL` | Servisin genel adresi, örn. `https://keira-production.up.railway.app` (sonunda `/` yok) |
| `FAL_KEY` | fal.ai anahtarı |
| `ANTHROPIC_API_KEY` | Anthropic anahtarı |
| `IG_ACCESS_TOKEN` | Instagram uzun ömürlü token (haftalık yenileme sonrası volume'daki dosya bunun önüne geçer) |
| `IG_USER_ID` | Instagram kullanıcı ID'si |
| `WA_TOKEN` | WhatsApp Cloud API kalıcı token (system user) |
| `WA_PHONE_NUMBER_ID` | WhatsApp telefon numarası ID'si |
| `WA_TO` | Onay mesajlarının gideceği numara (ülke kodlu, `+` olmadan) |
| `WA_VERIFY_TOKEN` | Webhook doğrulaması için kendi seçtiğin rastgele metin |
| `META_APP_SECRET` | keira-wa uygulamasının App Secret'ı |
| `ADMIN_TOKEN` | Uzun rastgele metin; boş bırakılırsa admin uçları kapalı olur |

Railway `PORT` değişkenini kendisi verir; ekleme.

**Zorunlu:** `WA_TOKEN`, `WA_PHONE_NUMBER_ID`, `WA_TO`, `IG_USER_ID` ve `IG_ACCESS_TOKEN` (volume'da yenilenmiş token dosyası varsa o yeter). Bunlardan biri eksikse uygulama açılışta hata verip çöker ve Railway'in yeniden başlatma politikası yüzünden sürekli yeniden başlar (restart döngüsü); loglarda "missing required environment variables" satırını ara. `FAL_KEY`, `ANTHROPIC_API_KEY`, `PUBLIC_BASE_URL`, `META_APP_SECRET`, `WA_VERIFY_TOKEN` de üretim, medya, webhook doğrulaması ve imza kontrolü için gereklidir.

## 4. Mevcut veriyi bir kez aktar

Yerel `data/` klasöründeki planlar, haftalık hikâye yayları, defter ve yaşam günlüğü tek seferde taşınır. Sadece `arcs/`, `days/`, `ledger.jsonl`, `life_log.jsonl` kabul edilir; başka her şey (mutlak yol, `..`, symlink) reddedilir.

```
cd data
tar -czf ../keira-data.tar.gz arcs days ledger.jsonl life_log.jsonl
cd ..
curl -X POST "$PUBLIC_BASE_URL/admin/import" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  --data-binary @keira-data.tar.gz
```

Beklenen yanıt: `{"ok":true,"files":N}`. Not: arşiv ham gövde olarak (`--data-binary`) gönderilir, form olarak değil.

## 5. Meta webhook

keira-wa uygulaması, WhatsApp, Configuration:

1. Callback URL: `{PUBLIC_BASE_URL}/webhook` (örn. `https://keira-production.up.railway.app/webhook`)
2. Verify token: `WA_VERIFY_TOKEN` ile aynı değer
3. **Verify and save**'e bas
4. Webhook fields listesinde **messages** alanına Subscribe ol

## 6. Kontrol

- `curl $PUBLIC_BASE_URL/health` yanıtı `{"ok":true}` olmalı.
- Bir işi elle tetiklemek için (ücretli olabilir: `produce` gerçek üretim yapar):
  ```
  curl -X POST "$PUBLIC_BASE_URL/admin/run/morning" -H "Authorization: Bearer $ADMIN_TOKEN"
  ```
  Geçerli işler: `produce`, `morning`, `reminder`, `publish`, `refresh_ig_token`.
- Zamanlayıcıyı kapatmak (bakım/test) için `KEIRA_DISABLE_SCHEDULER=1` ekle.
