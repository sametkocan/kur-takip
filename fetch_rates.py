"""Kur ve altın fiyatlarını çekip veriler.json dosyasına ekler.

Birincil kaynak: Trunçgil Finans (https://finans.truncgil.com)
Yedek kaynak:    TCMB gösterge kurları (https://www.tcmb.gov.tr) - sadece döviz
"""
# Hepsi Python'la gelen kütüphaneler, ayrıca bir şey kurmak gerekmez
import json
import sys
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

DOSYA = Path(__file__).with_name("veriler.json")
# Kayıt seyreltme: son 7 gün her kayıt (15 dk), 7-35 gün arası saatte bir,
# daha eskisi günde bir kayıt tutulur. Böylece 7G ve 1A grafikleri dolu kalır,
# dosya da büyümez (en fazla ~2000 kayıt).
TAM_GUN = 7
SAATLIK_GUN = 35
MAKS_KAYIT = 2000
TR_SAATI = timezone(timedelta(hours=3))

# Verilerin çekildiği adresler
TRUNCGIL_URL = "https://finans.truncgil.com/v4/today.json"
TCMB_URL = "https://www.tcmb.gov.tr/kurlar/today.xml"
# Geçmiş gün arşivi: kurlar/YYYYAA/GGAAYYYY.xml (hafta sonu ve tatillerde dosya yoktur)
TCMB_ARSIV_URL = "https://www.tcmb.gov.tr/kurlar/{yil}{ay:02d}/{gun:02d}{ay:02d}{yil}.xml"
GECMIS_DOSYA = Path(__file__).with_name("gecmis.json")
GECMIS_GUN = 365          # tek seferlik doldurulacak gün sayısı
GECMIS_MAKS = 800         # gecmis.json en fazla bu kadar iş günü tutar (~3 yıl)
GECMIS_ISCI = 4           # aynı anda en fazla bu kadar istek (TCMB'yi yormamak için)
GECMIS_TIMEOUT = 6        # her istek için en fazla bekleme (saniye)
GECMIS_SURE = 240         # bir çalışmada geçmişe en fazla bu kadar saniye ayrılır

# veriler.json içindeki anahtar -> Trunçgil anahtarı
VARLIKLAR = {
    "gram_altin": "GRA",
    "ceyrek_altin": "CEYREKALTIN",
    "gumus": "GUMUS",
    "USD": "USD",
    "EUR": "EUR",
    "GBP": "GBP",
    "CHF": "CHF",
    "JPY": "JPY",
    "SAR": "SAR",
    "RUB": "RUB",
    "CAD": "CAD",
    "AUD": "AUD",
    "AED": "AED",
}
# TCMB'den alınan dövizler (altın ve gümüş orada yok)
DOVIZLER = ["USD", "EUR", "GBP", "CHF", "JPY", "SAR", "RUB", "CAD", "AUD", "AED"]


# Adresi açıp içeriğini indirir. User-Agent: karşı tarafa kim olduğumuzu söyler
def indir(url, timeout=20):
    istek = urllib.request.Request(url, headers={"User-Agent": "kur-takip/1.0"})
    with urllib.request.urlopen(istek, timeout=timeout) as yanit:
        return yanit.read()


# Metni sayıya çevirir; boş ya da bozuksa None döner
def sayi(deger):
    if deger is None:
        return None
    if isinstance(deger, str):
        deger = deger.replace("%", "").strip()
        if not deger:
            return None
        # "1.234,56" gibi Türkçe yazımları da kabul et
        if "," in deger:
            deger = deger.replace(".", "").replace(",", ".")
    try:
        sayi_ = float(deger)
        return round(sayi_, 6 if abs(sayi_) < 1 else 4)
    except (TypeError, ValueError):
        return None


# Ana kaynak: JSON indirir, her varlığın alış ve satışını alır
def truncgil_cek():
    veri = json.loads(indir(TRUNCGIL_URL))
    fiyatlar = {}
    for anahtar, kaynak_anahtar in VARLIKLAR.items():
        kalem = veri.get(kaynak_anahtar) or {}
        alis, satis = sayi(kalem.get("Buying")), sayi(kalem.get("Selling"))
        if alis is None and satis is None:
            continue
        if anahtar == "JPY" and satis is not None and satis < 0.05:
            # Trunçgil JPY'yi 100 kat küçük veriyor; 1 JPY = ~0,3 TL olacak şekilde düzelt
            alis = sayi(alis * 100) if alis is not None else None
            satis = sayi(satis * 100)
        fiyatlar[anahtar] = {"alis": alis, "satis": satis}
    if not fiyatlar:
        raise ValueError("Trunçgil yanıtında beklenen alanlar yok")
    return fiyatlar


# Yedek kaynak: Merkez Bankası'nın XML dosyasından döviz kurlarını okur
def tcmb_cek(url=TCMB_URL, timeout=20):
    kok = ET.fromstring(indir(url, timeout))
    fiyatlar = {}
    for kur in kok.findall("Currency"):
        kod = kur.get("Kod") or kur.get("CurrencyCode")
        if kod not in DOVIZLER:
            continue
        alis = sayi(kur.findtext("ForexBuying"))
        satis = sayi(kur.findtext("ForexSelling"))
        if alis is None and satis is None:
            continue
        # TCMB bazı kurları birden fazla birim için verir (ör. 100 JPY); 1 birime çevir
        birim = sayi(kur.findtext("Unit")) or 1
        if birim != 1:
            alis = sayi(alis / birim) if alis is not None else None
            satis = sayi(satis / birim) if satis is not None else None
        fiyatlar[kod] = {"alis": alis, "satis": satis}
    if not fiyatlar:
        raise ValueError("TCMB yanıtında döviz kuru bulunamadı")
    return fiyatlar


# gecmis.json'ı okur; dosya yoksa veya bozuksa boş bir başlangıç döner
def gecmis_oku():
    try:
        veri = json.loads(GECMIS_DOSYA.read_text(encoding="utf-8"))
        if isinstance(veri, dict) and isinstance(veri.get("kayitlar"), list):
            return veri
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return {"doldurma_tamam": False, "kayitlar": []}


# Ekrana hemen yazar, GitHub Actions kayıtlarında canlı görünür
def log(mesaj):
    print(mesaj, flush=True)


def gun_cek(gun, bugun):
    """Bir günün TCMB kurlarını çeker. Dönüş: (gun, fiyatlar | None, durum)."""
    if gun == bugun:
        url = TCMB_URL
    else:
        url = TCMB_ARSIV_URL.format(yil=gun.year, ay=gun.month, gun=gun.day)
    for deneme in range(2):
        try:
            return gun, tcmb_cek(url, GECMIS_TIMEOUT), "tamam"
        except urllib.error.HTTPError as hata:
            if hata.code == 404:
                return gun, None, "yok"  # tatil, o gün kur açıklanmamış
            sebep = hata
        except Exception as hata:
            sebep = hata
        if deneme == 0:
            time.sleep(2)
    return gun, None, f"hata: {sebep}"


def gecmis_guncelle(simdi):
    """gecmis.json: TCMB'nin günlük gösterge kurları (sadece döviz).

    İlk seferde son GECMIS_GUN günü arşivden çeker: en fazla GECMIS_ISCI istek
    aynı anda, her istekte GECMIS_TIMEOUT saniye sınır. Süre (GECMIS_SURE)
    dolarsa alınanları kaydeder, kalanlara bir sonraki çalışmada devam eder.
    Sonrasında her iş günü 15:45'ten sonra o günün kurunu bir kez ekler.
    """
    gecmis = gecmis_oku()
    kayitlar = {k["tarih"]: k for k in gecmis["kayitlar"] if "tarih" in k}
    tatiller = set(gecmis.get("tatiller", []))
    bugun = simdi.date()
    istenen = []

    # Döviz listesi değiştiyse (yeni kur eklendiyse) geçmişi bir kez yeniden doldur
    yenile = set(gecmis.get("dovizler", ["USD", "EUR", "GBP"])) != set(DOVIZLER)
    if yenile:
        gecmis["doldurma_tamam"] = False

    # Bu günün verisi yok mu, ya da yeni eklenen bir döviz eksik mi?
    def eksik_mi(g):
        if g not in kayitlar:
            return True
        return yenile and any(d not in kayitlar[g]["fiyatlar"] for d in DOVIZLER)

    # Geçmiş daha tamamlanmadıysa eksik hafta içi günleri listeye ekle
    if not gecmis.get("doldurma_tamam"):
        for once in range(GECMIS_GUN, 0, -1):
            gun = bugun - timedelta(days=once)
            g = gun.isoformat()
            if gun.weekday() < 5 and g not in tatiller and eksik_mi(g):
                istenen.append(gun)
    if (bugun.weekday() < 5 and eksik_mi(bugun.isoformat())
            and (simdi.hour, simdi.minute) >= (15, 45)):
        istenen.append(bugun)
    if not istenen:
        if not gecmis.get("doldurma_tamam"):
            gecmis["doldurma_tamam"] = True
            gecmis["dovizler"] = DOVIZLER
            gecmis_yaz(gecmis, kayitlar, tatiller)
        return

    log(f"TCMB geçmişi: {len(istenen)} gün çekilecek ({GECMIS_ISCI} paralel, {GECMIS_TIMEOUT} sn sınır)...")
    baslangic = time.monotonic()
    alinan = yok = hatali = 0
    bitti = True
    # Günleri aynı anda birkaç istekle indir, biten geldikçe işle
    with ThreadPoolExecutor(max_workers=GECMIS_ISCI) as havuz:
        isler = [havuz.submit(gun_cek, gun, bugun) for gun in istenen]
        for i, is_ in enumerate(as_completed(isler), 1):
            gun, fiyatlar, durum = is_.result()
            if fiyatlar:
                kayitlar[gun.isoformat()] = {"tarih": gun.isoformat(), "fiyatlar": fiyatlar}
                alinan += 1
            elif durum == "yok":
                if gun != bugun:
                    tatiller.add(gun.isoformat())
                yok += 1
            else:
                hatali += 1
                log(f"  {gun}: {durum}")
            if i % 25 == 0 or i == len(isler):
                log(f"  {i}/{len(isler)} gün işlendi ({alinan} alındı, {yok} tatil, {hatali} hata)")
            if time.monotonic() - baslangic > GECMIS_SURE:
                log("  Süre doldu, kalan günler bir sonraki çalışmada çekilecek.")
                for kalan in isler:
                    kalan.cancel()
                bitti = False
                break

    # Hata yüzünden alınamayan günler; varsa sonraki çalışmada yeniden denenir
    eksik = [g for g in istenen if g != bugun and g.isoformat() not in kayitlar and g.isoformat() not in tatiller]
    gecmis["doldurma_tamam"] = not eksik and bitti
    if gecmis["doldurma_tamam"]:
        gecmis["dovizler"] = DOVIZLER
    gecmis_yaz(gecmis, kayitlar, tatiller)
    log(f"TCMB geçmişi kaydedildi: toplam {len(kayitlar)} gün" + (f", {len(eksik)} gün sonra denenecek." if eksik else "."))


# Geçmişi tarihe göre sıralayıp gecmis.json'a yazar
def gecmis_yaz(gecmis, kayitlar, tatiller):
    gecmis["tatiller"] = sorted(tatiller)[-60:]
    gecmis["kayitlar"] = sorted(kayitlar.values(), key=lambda k: k["tarih"])[-GECMIS_MAKS:]
    GECMIS_DOSYA.write_text(
        json.dumps(gecmis, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


# veriler.json'daki kayıtları okur; dosya yoksa boş liste döner
def oku():
    try:
        veriler = json.loads(DOSYA.read_text(encoding="utf-8"))
        return veriler if isinstance(veriler, list) else []
    except (FileNotFoundError, json.JSONDecodeError):
        return []


# Programın akışı: fiyatı çek, değiştiyse kaydet, günlük geçmişi güncelle
def main():
    kaynak = "truncgil"
    try:
        try:
            fiyatlar = truncgil_cek()
        except Exception as ilk_hata:
            # Ara sıra yarım yanıt gelebiliyor; TCMB'ye geçmeden önce bir kez daha dene
            log(f"Trunçgil ilk denemede hata verdi ({ilk_hata}), 5 sn sonra tekrar deneniyor...")
            time.sleep(5)
            fiyatlar = truncgil_cek()
    except Exception as hata:
        log(f"Trunçgil'e ulaşılamadı ({hata}), TCMB deneniyor...")
        kaynak = "tcmb"
        try:
            fiyatlar = tcmb_cek()
        except Exception as hata2:
            log(f"TCMB'ye de ulaşılamadı ({hata2}). Bu sefer veri eklenmedi.")
            return 0

    simdi = datetime.now(TR_SAATI)
    veriler = oku()
    # Fiyat son kayıtla aynıysa dosyayı boşuna büyütme
    if veriler and veriler[-1].get("fiyatlar") == fiyatlar:
        log("Fiyatlar son kayıtla aynı, yeni kayıt eklenmedi.")
    else:
        kaydet(veriler, simdi, kaynak, fiyatlar)

    try:
        gecmis_guncelle(simdi)
    except Exception as hata:
        log(f"TCMB geçmişi güncellenemedi ({hata}).")
    return 0


def seyrelt(veriler, simdi):
    """Eski kayıtları seyreltir: her saat / her gün için ilk kaydı tutar."""
    sonuc, gorulen = [], set()
    for kayit in veriler:
        try:
            zaman = datetime.fromisoformat(kayit["zaman"])
        except (KeyError, ValueError):
            continue
        yas = simdi - zaman
        if yas <= timedelta(days=TAM_GUN):
            sonuc.append(kayit)
            continue
        anahtar = kayit["zaman"][:13] if yas <= timedelta(days=SAATLIK_GUN) else kayit["zaman"][:10]
        if anahtar not in gorulen:
            gorulen.add(anahtar)
            sonuc.append(kayit)
    return sonuc


# Yeni kaydı sona ekler, eskileri seyreltir ve veriler.json'a yazar
def kaydet(veriler, simdi, kaynak, fiyatlar):
    zaman = simdi.strftime("%Y-%m-%dT%H:%M:%S+03:00")
    veriler.append({"zaman": zaman, "kaynak": kaynak, "fiyatlar": fiyatlar})
    veriler = seyrelt(veriler, simdi)[-MAKS_KAYIT:]

    DOSYA.write_text(
        json.dumps(veriler, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    log(f"Kaydedildi ({kaynak}, {len(fiyatlar)} varlık). Toplam {len(veriler)} kayıt.")


# Dosya doğrudan çalıştırılınca main() başlar
if __name__ == "__main__":
    sys.exit(main())
