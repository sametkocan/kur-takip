// Kur Takip Worker
// - 2 dakikada bir Trunçgil Finans'tan altın, gümüş ve döviz fiyatlarını çeker.
// - Hafta içi her gün TCMB gösterge kurlarını (günlük kapanış) bir kez kaydeder.
// - Siteye /veri (tüm geçmiş, seyreltilmiş) ve /son (en son kayıt) olarak sunar.

// Verilerin çekildiği adresler
const TRUNCGIL_URL = "https://finans.truncgil.com/v4/today.json";
const TCMB_URL = "https://www.tcmb.gov.tr/kurlar/today.xml";

// Sitedeki kod -> Trunçgil'deki ad
const VARLIKLAR = {
  gram_altin: "GRA", ceyrek_altin: "CEYREKALTIN", gumus: "GUMUS",
  USD: "USD", EUR: "EUR", GBP: "GBP", CHF: "CHF", JPY: "JPY",
  SAR: "SAR", RUB: "RUB", CAD: "CAD", AUD: "AUD", AED: "AED",
};
// TCMB'den alınan dövizler
const DOVIZLER = ["USD", "EUR", "GBP", "CHF", "JPY", "SAR", "RUB", "CAD", "AUD", "AED"];

const TR = 3 * 3600;            // Türkiye saati farkı (saniye)
const GUN = 86400;

// Seyreltme: son 1 gün her kayıt (2 dk), 1-7 gün 15 dakikada bir,
// 7-35 gün saatte bir, daha eskisi günde bir kayıt.
const KADEMELER = [
  { yas: 1 * GUN, aralik: 900 },
  { yas: 7 * GUN, aralik: 3600 },
  { yas: 35 * GUN, aralik: GUN },
];

// Metni sayıya çevirir; boş ya da bozuksa null döner
function sayi(d) {
  if (d === null || d === undefined) return null;
  if (typeof d === "string") {
    d = d.replace("%", "").trim();
    if (!d) return null;
    if (d.includes(",")) d = d.replace(/\./g, "").replace(",", ".");
  }
  const s = Number(d);
  if (!Number.isFinite(s)) return null;
  const basamak = Math.abs(s) < 1 ? 6 : 4;
  return Number(s.toFixed(basamak));
}

// Unix saniyesini Türkiye saatiyle yazar (trZaman: tarih ve saat, trTarih: sadece tarih)
function trZaman(ts) {
  return new Date((ts + TR) * 1000).toISOString().slice(0, 19) + "+03:00";
}

function trTarih(ts) {
  return new Date((ts + TR) * 1000).toISOString().slice(0, 10);
}

// Adresi indirir; 15 saniyede cevap gelmezse vazgeçer
async function indir(url) {
  const yanit = await fetch(url, {
    headers: { "User-Agent": "kur-takip/1.0 (+https://sametkocan.github.io/kur-takip/)" },
    signal: AbortSignal.timeout(15000),
  });
  if (!yanit.ok) throw new Error(url + " -> HTTP " + yanit.status);
  return yanit.text();
}

// Trunçgil'den tüm varlıkların alış ve satışını alır
async function truncgilCek(env) {
  const veri = JSON.parse(await indir(env.TRUNCGIL_URL || TRUNCGIL_URL));
  const fiyatlar = {};
  for (const [anahtar, kaynak] of Object.entries(VARLIKLAR)) {
    const kalem = veri[kaynak] || {};
    let alis = sayi(kalem.Buying), satis = sayi(kalem.Selling);
    if (alis === null && satis === null) continue;
    if (anahtar === "JPY" && satis !== null && satis < 0.05) {
      // Trunçgil JPY'yi 100 kat küçük veriyor
      alis = alis !== null ? sayi(alis * 100) : null;
      satis = sayi(satis * 100);
    }
    fiyatlar[anahtar] = { alis, satis };
  }
  if (!Object.keys(fiyatlar).length) throw new Error("Trunçgil yanıtında beklenen alanlar yok");
  return fiyatlar;
}

// TCMB'nin XML'inden döviz kurlarını ve tarihini düzenli ifadelerle (regex) okur
async function tcmbCek(env) {
  const xml = await indir(env.TCMB_URL || TCMB_URL);
  const tarih = xml.match(/Tarih_Date[^>]*\bTarih="(\d{2})\.(\d{2})\.(\d{4})"/) || [];
  const fiyatlar = {};
  for (const blok of xml.split("<Currency ").slice(1)) {
    const kod = (blok.match(/Kod="([A-Z]{3})"/) || [])[1];
    if (!DOVIZLER.includes(kod)) continue;
    const al = etiket => sayi((blok.match(new RegExp("<" + etiket + ">([^<]*)</" + etiket + ">")) || [])[1]);
    let alis = al("ForexBuying"), satis = al("ForexSelling");
    const birim = al("Unit") || 1;
    if (alis === null && satis === null) continue;
    if (birim !== 1) {
      alis = alis !== null ? sayi(alis / birim) : null;
      satis = satis !== null ? sayi(satis / birim) : null;
    }
    fiyatlar[kod] = { alis, satis };
  }
  if (!Object.keys(fiyatlar).length) throw new Error("TCMB yanıtında döviz kuru yok");
  return { tarih: tarih[3] ? `${tarih[3]}-${tarih[2]}-${tarih[1]}` : null, fiyatlar };
}

// Fiyatları çekip veritabanına bir satır ekler. Soru işaretlerinin yerine bind ile değer konur
async function fiyatKaydet(env, ts) {
  const fiyatlar = JSON.stringify(await truncgilCek(env));
  // Fiyat aynı kalsa da kaydedilir; böylece "son güncelleme" saati hep güncel olur
  // (eski kayıtlar saatlik seyreltmede zaten silinir).
  await env.DB.prepare("INSERT OR REPLACE INTO kayit (ts, zaman, kaynak, fiyatlar) VALUES (?, ?, 'truncgil', ?)")
    .bind(ts, trZaman(ts), fiyatlar).run();
  return "kaydedildi";
}

// Eski kayıtları siler: her zaman aralığından yalnızca son kaydı bırakır
async function seyrelt(env, ts) {
  const sorgular = KADEMELER.map(({ yas, aralik }) =>
    env.DB.prepare(
      `DELETE FROM kayit WHERE ts < ?1 AND ts NOT IN (
         SELECT MAX(ts) FROM kayit WHERE ts < ?1 GROUP BY (ts + ${TR}) / ${aralik})`
    ).bind(ts - yas));
  await env.DB.batch(sorgular);
}

// Hafta içi TCMB kapanışını günde bir kez kaydeder
async function gunlukKaydet(env, ts) {
  const gun = new Date((ts + TR) * 1000).getUTCDay();
  if (gun === 0 || gun === 6) return "hafta sonu";
  const bugun = trTarih(ts);
  const var_ = await env.DB.prepare("SELECT 1 FROM gunluk WHERE tarih = ?").bind(bugun).first();
  if (var_) return "zaten var";
  const { tarih, fiyatlar } = await tcmbCek(env);
  if (tarih !== bugun) return "TCMB bugünü henüz yayınlamadı";
  await env.DB.prepare("INSERT OR REPLACE INTO gunluk (tarih, fiyatlar) VALUES (?, ?)")
    .bind(tarih, JSON.stringify(fiyatlar)).run();
  return "kaydedildi";
}

// Cloudflare'in 2 dakikada bir çalıştırdığı fonksiyon
async function zamanli(olay, env) {
  const ts = Math.floor(olay.scheduledTime / 1000);
  const dk = Math.floor(ts / 60) % 60;
  const saat = Math.floor(((ts + TR) % GUN) / 3600);
  let sonuc;
  try {
    sonuc = await fiyatKaydet(env, ts);
  } catch (h) {
    sonuc = "hata: " + h.message;
  }
  console.log("fiyat:", sonuc);
  // Son çalışmanın durumu /durum adresinden görülebilir
  try {
    await env.DB.prepare("INSERT OR REPLACE INTO durum (anahtar, deger) VALUES ('son_calisma', ?)")
      .bind(trZaman(ts) + " " + sonuc).run();
  } catch (h) { console.log("durum hatası:", h.message); }
  // Saat başı eski kayıtları seyrelt
  if (dk === 0) {
    try { await seyrelt(env, ts); } catch (h) { console.log("seyreltme hatası:", h.message); }
  }
  // TCMB 15:30 civarı yayınlar; 15:40-18:00 arası yarım saatte bir dener, bulunca durur.
  if (saat >= 15 && saat < 18 && (dk === 10 || dk === 40)) {
    try { console.log("tcmb:", await gunlukKaydet(env, ts)); } catch (h) { console.log("tcmb hatası:", h.message); }
  }
}

// Cevap başlıkları. Allow-Origin: * sayesinde site bu adresten veri okuyabilir (CORS)
const BASLIK = {
  "Access-Control-Allow-Origin": "*",
  "Content-Type": "application/json; charset=utf-8",
};

// Veritabanı satırını JSON metnine çevirir
function kayitJson(r) {
  return `{"zaman":"${r.zaman}","kaynak":"${r.kaynak}","fiyatlar":${r.fiyatlar}}`;
}

// Adrese gelen istekleri karşılar: /durum, /son ve /veri
async function istek(req, env, ctx) {
  const url = new URL(req.url);
  if (req.method === "OPTIONS") return new Response(null, { headers: BASLIK });
  // Son çalışmanın sonucu ve kayıt sayısı (kontrol için)
  if (url.pathname === "/durum") {
    const r = await env.DB.prepare("SELECT deger FROM durum WHERE anahtar = 'son_calisma'").first();
    const n = await env.DB.prepare("SELECT COUNT(*) AS n FROM kayit").first();
    return new Response(JSON.stringify({ son_calisma: r ? r.deger : null, kayit_sayisi: n.n }),
      { headers: { ...BASLIK, "Cache-Control": "no-store" } });
  }
  // Sadece en son fiyat
  if (url.pathname === "/son") {
    const r = await env.DB.prepare("SELECT zaman, kaynak, fiyatlar FROM kayit ORDER BY ts DESC LIMIT 1").first();
    return new Response(r ? kayitJson(r) : "null", { headers: { ...BASLIK, "Cache-Control": "public, max-age=30" } });
  }
  // Tüm geçmiş. Cevap 60 saniye önbellekte tutulur, veritabanı yorulmaz
  if (url.pathname === "/veri") {
    const onbellek = caches.default;
    const anahtar = new Request(url.origin + "/veri", { method: "GET" });
    const kayitli = await onbellek.match(anahtar);
    if (kayitli) return kayitli;
    const [k, g] = await env.DB.batch([
      env.DB.prepare("SELECT zaman, kaynak, fiyatlar FROM kayit ORDER BY ts"),
      env.DB.prepare("SELECT tarih, fiyatlar FROM gunluk ORDER BY tarih"),
    ]);
    const govde = `{"kayitlar":[${k.results.map(kayitJson).join(",")}],"gunluk":[${
      g.results.map(r => `{"tarih":"${r.tarih}","fiyatlar":${r.fiyatlar}}`).join(",")}]}`;
    const yanit = new Response(govde, { headers: { ...BASLIK, "Cache-Control": "public, max-age=60" } });
    ctx.waitUntil(onbellek.put(anahtar, yanit.clone()));
    return yanit;
  }
  return new Response("Kur Takip veri servisi. /son ve /veri adreslerini kullanın.\n", {
    headers: { "Content-Type": "text/plain; charset=utf-8", "Access-Control-Allow-Origin": "*" },
  });
}

// Cloudflare'in aradığı giriş noktaları: fetch istek gelince, scheduled zamanı gelince çalışır
export default {
  fetch: istek,
  scheduled: (olay, env, ctx) => ctx.waitUntil(zamanli(olay, env)),
};
