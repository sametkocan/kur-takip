# Kur Takip

Gram altın, çeyrek altın, gümüş, dolar, euro , sterlin ve 7 döviz daha (CHF, JPY, SAR, RUB, CAD, AUD, AED) fiyatlarını 15 dakikada bir kaydeden, tamamen ücretsiz çalışan basit bir site.

- `fetch_rates.py`: Fiyatları çeker, `veriler.json` dosyasına ekler (son 7 gün tam, 35 güne kadar saatlik, daha eskisi günlük tutulur).
- `.github/workflows/guncelle.yml`: GitHub Actions ile 15 dakikada bir betiği çalıştırır, değişiklik varsa kaydeder.
- `index.html`: GitHub Pages'te yayınlanan sayfa. Ana sayfada liste, bir kura tıklayınca ayrıntı ve grafik.

## Kurulum (bir kerelik)

1. **Settings → Actions → General → Workflow permissions** bölümünde **Read and write permissions** seçip kaydedin.
2. **Settings → Pages** bölümünde *Source* olarak **Deploy from a branch**, dal olarak **main** ve **/(root)** seçip kaydedin.
3. **Actions** sekmesinde **Kurları güncelle** iş akışını açıp **Run workflow** ile ilk veriyi hemen çekin.

## Veri kaynakları

- [Trunçgil Finans](https://finans.truncgil.com) (ücretsiz, anahtarsız API)
- [T.C. Merkez Bankası](https://www.tcmb.gov.tr) gösterge kurları: döviz için yedek kaynak, ayrıca ilk çalışmada son 1 yılın günlük kurları arşivden tek seferlik ve yavaşça çekilip gecmis.json dosyasına yazılır, sonra her iş günü bir kez eklenir. Altın/gümüş için geçmiş uydurulmaz, grafikleri gerçek veriyle dolar. TCMB kullanım şartlarına göre bilgiler kaynak gösterilerek yayımlanabilir, ticari kullanım yazılı izne tabidir.

Kâr amacı gütmeyen kişisel bir projedir. Veriler bilgilendirme amaçlıdır, yatırım tavsiyesi değildir.

## Canlı veri (Cloudflare Worker)

- `worker/`: Cloudflare Workers ücretsiz planında çalışan küçük servis. 2 dakikada bir Trunçgil'den fiyatları çeker, geçmişi Cloudflare D1 veritabanında tutar (son 1 gün her kayıt, 1-7 gün 15 dakikada bir, 7-35 gün saatte bir, daha eskisi günde bir). Hafta içi TCMB kapanışlarını da günde bir kez kaydeder.
- Site `/veri` (tüm geçmiş) ve `/son` (en son fiyat) adreslerinden okur; servise ulaşılamazsa GitHub'daki `veriler.json` ve `gecmis.json` ile çalışır.
- `.github/workflows/worker.yml`: `worker/` değişince Cloudflare'e yükler. Repo secret'ları: `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`.
