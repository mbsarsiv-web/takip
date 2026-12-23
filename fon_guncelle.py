"""
BIST Takip - Fon Fiyat & Sözlük Güncelleyici (Sadece ING)
1. alsat/veriler.json içindeki aktif FON kodlarını okur.
2. Sözlükte olmayan veya eksik kalan fon kodunun tam adını otomatik olarak:
   - ING detaylı fon listesinden (fon-fiyatlari-detayli),
   - fvt.com.tr/fonlar/<KOD> sayfasından,
   - fintables.com/fonlar/<KOD> sayfasından
   bulup fon_sozluk.json dosyasına kaydeder.
3. Yalnızca ing.com.tr/tr/bilgi-destek/yatirim/fon-fiyatlari sayfasından
   hata korumalı ve tekrar denemeli olarak bugünkü ve önceki iş günü
   fiyatlarını çeker, arşivler ve fon_veriler.json üretir.
4. Her fonun kendi güncelleme tarih ve saatini (guncelleme_zamani) ayrı
   ayrı saklar; fiyatı değişmeyen fonun saatini sonraki kontrollerde ezmez.
5. Önceki fiyatı "farklı fiyata" göre değil, bir önceki tarihe göre alır;
   böylece fiyatı sabit kalan fonlarda %0,00 değişim kalıcı olur.
6. ING verisi alınamazsa veya JSON dosyaları bozuksa sessizce üzerine
   yazmak yerine hata verip durur.
"""

from __future__ import annotations

import html as html_lib
import http.cookiejar
import json
import math
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Istanbul")
ALSAT_VERILER_URL = "https://mbsarsiv-web.github.io/alsat/veriler.json"
ING_FON_URL = "https://www.ing.com.tr/tr/bilgi-destek/yatirim/fon-fiyatlari"
ING_FON_DETAYLI_URL = "https://www.ing.com.tr/tr/bilgi-destek/yatirim/fon-fiyatlari-detayli"
FVT_FON_URL = "https://fvt.com.tr/fonlar/{kod}"
FINTABLES_FON_URL = "https://fintables.com/fonlar/{kod}"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

SOZLUK_PATH = Path("fon_sozluk.json")
ARSIV_PATH = Path("fon_arsiv.json")
CIKTI_PATH = Path("fon_veriler.json")

VARSAYILAN_SOZLUK = {
    "AFT": "AK PORTFÖY YENİ TEKNOLOJİLER YABANCI HİSSE SENEDİ FONU",
    "AIS": "AK PORTFÖY PARA PİYASASI KATILIM FONU",
    "BDS": "BULLS PORTFÖY ALTINCI HİSSE SENEDİ SERBEST FON (HİSSE SENEDİ YOĞUN FON)",
    "DDH": "TERA PORTFÖY DÖRDÜNCÜ",
    "GGK": "INVEO PORTFÖY ALTIN FON",
    "GPN": "GARANTİ PORTFÖY PARA PİYASASI KATILIM (TL) FONU",
    "HRZ": "AKTİF PORTFÖY BIST HALKA ARZ ŞİRKETLERİ HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "IDH": "İŞ PORTFÖY BIST 100 DIŞI ŞİRKETLER HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "KHA": "PARDUS PORTFÖY İKİNCİ HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "KZL": "KUVEYT TÜRK PORTFÖY ALTIN KATILIM FONU",
    "MAC": "MARMARA CAPİTAL PORTFÖY HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "MTH": "MT PORTFÖY BİRİNCİ HİSSE SENEDİ FONU (HİSSE SENEDİ YOĞUN FON)",
    "NNF": "HEDEF PORTFÖY BİRİNCİ HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "PLR": "OSMANLI PORTFÖY PARA PİYASASI FONU",
    "PNU": "PUSULA PORTFÖY İKİNCİ PARA PİYASASI (TL) FONU",
    "PPJ": "AK PORTFÖY İKİNCİ PARA PİYASASI SERBEST (TL) FON",
    "THF": "TERA PORTFÖY HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "TUA": "TEB PORTFÖY ALTIN FONU",
}


def tr_temizle(metin: str) -> str:
    if not metin:
        return ""
    tab = str.maketrans("İıŞşĞğÇçÖöÜü", "IiSsGgCcOoUu")
    return metin.translate(tab).strip().upper()


def ing_html_temizle(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"<[^>]*>", " ", s)
    s = html_lib.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def ing_ad_norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", tr_temizle(ing_html_temizle(s)))


def tr_sayi_oku(val) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    if not val:
        return 0.0
    s = re.sub(r"[^0-9,.\-]", "", str(val))
    s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def load_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_url(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def ing_detayli_sozluk_cek() -> dict[str, str]:
    harita: dict[str, str] = {}
    try:
        page = fetch_url(ING_FON_DETAYLI_URL, timeout=20)
        for opt in re.findall(r"<option[^>]*>([\s\S]*?)</option>", page, re.IGNORECASE):
            temiz = ing_html_temizle(opt)
            m = re.match(r"^([A-Z0-9]{2,6})\s*-\s*(.+)$", temiz)
            if not m:
                continue
            kod = m.group(1).strip().upper()
            ad = re.sub(r"\s*-\s*(TL|USD|EUR|GBP|CHF)\s*$", "", m.group(2).strip(), flags=re.IGNORECASE).strip()
            if kod and ad and kod not in harita:
                harita[kod] = ad
    except Exception as exc:
        print(f"ING detayli sozluk sorgu hatasi: {exc}")
    return harita


def fvt_uzun_ad_bul(kod: str) -> str | None:
    url = FVT_FON_URL.format(kod=urllib.parse.quote(kod))
    try:
        page = fetch_url(url, timeout=8)
        m_h1 = re.search(r'<h1[^>]*class="sr-only"[^>]*>(.*?)</h1>', page, re.IGNORECASE | re.DOTALL)
        if m_h1:
            temiz = re.sub(r"<!--.*?-->", "", m_h1.group(1), flags=re.DOTALL)
            temiz = html_lib.unescape(re.sub(r"<[^>]*>", " ", temiz))
            temiz = re.sub(r"\s+", " ", temiz).strip()
            m_ad = re.match(rf"^{re.escape(kod)}\s+(.+?)\s+yatırım\s+fonu\b", temiz, re.IGNORECASE)
            if m_ad:
                return m_ad.group(1).strip()
    except Exception as exc:
        print(f"FVT sorgu hatasi ({kod}): {exc}")
    return None


def fintables_uzun_ad_bul(kod: str) -> str | None:
    ad = fvt_uzun_ad_bul(kod)
    if ad:
        return ad
    url = FINTABLES_FON_URL.format(kod=urllib.parse.quote(kod))
    try:
        page = fetch_url(url, timeout=8)
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.IGNORECASE | re.DOTALL)
        if not m:
            return None
        title = html_lib.unescape(m.group(1)).strip()
        if "just a moment" in title.lower():
            return None
        m_ad = re.search(rf"^{re.escape(kod)}\s+fon\s+analiz\s*[-–|:]\s*(.+)$", title, re.IGNORECASE)
        if m_ad:
            ad = m_ad.group(1).strip()
            if ad and "fintables" not in ad.lower():
                return ad
        if " - " in title:
            parca = title.split(" - ", 1)[1].strip()
            if parca and "fintables" not in parca.lower():
                return parca
    except Exception as exc:
        print(f"Fintables sorgu hatasi ({kod}): {exc}")
    return None


def alsat_fonlari_oku(yedek_kodlar: list[str]) -> tuple[list[str], dict[str, float]]:
    try:
        raw = fetch_url(f"{ALSAT_VERILER_URL}?t={int(datetime.now().timestamp())}", timeout=30)
        data = json.loads(raw)
        islemler = data if isinstance(data, list) else data.get("islemler", [])
    except Exception as exc:
        print(f"alsat/veriler.json okuma hatasi, sozluk kodlari kullanilacak: {exc}")
        return sorted(yedek_kodlar), {}

    def rank(r):
        tip = r.get("islem_tipi") or ""
        if "SATIŞ" in tip:
            return 2
        if tip == "TEMETTÜ":
            return 1
        return 0

    chrono = sorted(
        [r for r in islemler if "FON" in (r.get("islem_tipi") or "")],
        key=lambda r: (r.get("tarih") or "", rank(r)),
    )

    net_lot: dict[str, float] = {}
    son_fiyat: dict[str, float] = {}
    tum_kodlar: set[str] = set()

    for r in chrono:
        kod = str(r.get("hisse") or "").strip().upper()
        if not kod:
            continue
        tum_kodlar.add(kod)
        tip = r.get("islem_tipi") or ""
        lot = float(r.get("lot") or 0)
        fiyat = float(r.get("fiyat") or 0)
        if fiyat > 0:
            son_fiyat[kod] = fiyat
        if "SATIŞ" in tip:
            net_lot[kod] = max(0.0, net_lot.get(kod, 0.0) - lot)
        elif "ALIŞ" in tip:
            net_lot[kod] = net_lot.get(kod, 0.0) + lot

    aktif_kodlar = sorted(k for k, l in net_lot.items() if l >= 0.5)
    return aktif_kodlar or sorted(tum_kodlar) or sorted(yedek_kodlar), son_fiyat


def ing_tablo_ayikla(page_html: str) -> list[dict]:
    liste = []
    for row_html in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", page_html, re.IGNORECASE):
        cells = [ing_html_temizle(c) for c in re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", row_html, re.IGNORECASE)]
        if len(cells) < 2 or not cells[0]:
            continue
        fiyat = tr_sayi_oku(cells[1])
        if fiyat <= 0:
            continue
        liste.append({"ad": cells[0], "norm": ing_ad_norm(cells[0]), "fiyat": fiyat})
    return liste


def ing_ozellik_al(tag: str, ad: str) -> str | None:
    m = re.search(rf'(?:^|[\s<]){ad}\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', tag, re.IGNORECASE)
    if not m:
        return None
    return html_lib.unescape(m.group(1) if m.group(1) is not None else m.group(2))


def ing_tarih_coz(metin: str | None) -> datetime | None:
    if not metin:
        return None
    m = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", metin.strip())
    if not m:
        return None
    return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), 12, 0, tzinfo=TZ)


def ing_form_alanlari(page_html: str) -> dict:
    alanlar: dict[str, str] = {}
    tarih_alani = None
    tarih_deger = None
    bicim = "%d/%m/%Y"
    buton_adi = "5954$BtnSend"
    buton_degeri = "GÖRÜNTÜLE"

    for tag in re.findall(r"<input\b[^>]*>", page_html, re.IGNORECASE):
        ad = ing_ozellik_al(tag, "name")
        if not ad:
            continue
        tip = (ing_ozellik_al(tag, "type") or "text").lower()
        deger = ing_ozellik_al(tag, "value") or ""
        if tip in ("submit", "button", "image"):
            if re.search(r"BtnSend", ad, re.IGNORECASE):
                buton_adi = ad
                if deger:
                    buton_degeri = deger
            continue
        if tip in ("checkbox", "radio", "file"):
            continue
        alanlar[ad] = deger
        if tip == "text" and not tarih_alani:
            m = re.match(r"^(\d{1,2})([./-])(\d{1,2})\2(\d{4})$", deger.strip())
            if m or re.search(r"tarih|date", ad, re.IGNORECASE):
                tarih_alani = ad
                tarih_deger = deger.strip()
                if m:
                    sep = m.group(2)
                    bicim = f"%d{sep}%m{sep}%Y"

    m_btn = re.search(r'WebForm_PostBackOptions\((?:&quot;|")([^"&]+)(?:&quot;|")', page_html)
    if m_btn:
        buton_adi = m_btn.group(1)

    return {
        "alanlar": alanlar,
        "tarih_alani": tarih_alani,
        "tarih_deger": tarih_deger,
        "bicim": bicim,
        "buton_adi": buton_adi,
        "buton_degeri": buton_degeri,
    }


def ing_sayfa_getir(
    opener: urllib.request.OpenerDirector,
    tarih: datetime | None = None,
    html_onbellek: str | None = None,
    deneme_sayisi: int = 3,
) -> str | None:
    etiket = tarih.strftime("%Y-%m-%d") if tarih else "bugun"
    for deneme in range(1, deneme_sayisi + 1):
        try:
            html1 = html_onbellek
            if html1 is None:
                req1 = urllib.request.Request(
                    ING_FON_URL,
                    headers={
                        "User-Agent": UA,
                        "Accept-Language": "tr-TR,tr;q=0.9",
                        "Cache-Control": "no-cache",
                        "Pragma": "no-cache",
                    },
                )
                with opener.open(req1, timeout=30) as r1:
                    if r1.status != 200:
                        raise RuntimeError(f"HTTP {r1.status}")
                    html1 = r1.read().decode("utf-8", errors="replace")

            if tarih is None:
                return html1

            form = ing_form_alanlari(html1)
            if not form["tarih_alani"]:
                return None

            payload = dict(form["alanlar"])
            payload[form["tarih_alani"]] = tarih.strftime(form["bicim"])
            payload["__EVENTTARGET"] = form["buton_adi"]
            payload["__EVENTARGUMENT"] = ""
            if form["buton_adi"] and form["buton_degeri"]:
                payload[form["buton_adi"]] = form["buton_degeri"]

            encoded = urllib.parse.urlencode(payload).encode("utf-8")
            req2 = urllib.request.Request(
                ING_FON_URL,
                data=encoded,
                headers={
                    "User-Agent": UA,
                    "Accept-Language": "tr-TR,tr;q=0.9",
                    "Referer": ING_FON_URL,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Cache-Control": "no-cache",
                    "Pragma": "no-cache",
                },
            )
            with opener.open(req2, timeout=30) as r2:
                if r2.status != 200:
                    raise RuntimeError(f"POST HTTP {r2.status}")
                return r2.read().decode("utf-8", errors="replace")
        except Exception as exc:
            print(f"ING sayfa erisim hatasi ({etiket}, deneme {deneme}/{deneme_sayisi}): {exc}")
            html_onbellek = None
            if deneme < deneme_sayisi:
                time.sleep(2 * deneme)
    return None


def ing_aday_sec(liste: list[dict], norm: str, hedef: float = 0.0) -> dict | None:
    if not norm:
        return None
    adaylar = [x for x in liste if x["norm"] == norm]
    if not adaylar and len(norm) >= 15:
        adaylar = [
            x
            for x in liste
            if len(x["norm"]) >= 15 and (x["norm"].startswith(norm) or norm.startswith(x["norm"]))
        ]
    if not adaylar:
        return None
    if len(adaylar) == 1 or hedef <= 0:
        return adaylar[0]
    return min(adaylar, key=lambda x: abs(math.log(x["fiyat"] / hedef)))


def ing_seviyeler(hist: list[dict]) -> list[dict]:
    sirali = sorted(hist, key=lambda x: (x.get("tarih", ""), x.get("idx", 0)))
    sev: list[dict] = []
    for item in sirali:
        if not sev or abs(sev[-1]["fiyat"] - item["fiyat"]) > 1e-7:
            sev.append(item)
    return sev


def arsive_kaydet(
    hist: list[dict], tarih: str, fiyat: float, idx: int, zaman: str = ""
) -> list[dict]:
    if not tarih or fiyat <= 0:
        return hist
    guncellendi = False
    for item in hist:
        if item.get("tarih") == tarih:
            item["fiyat"] = fiyat
            item["idx"] = idx
            if zaman:
                item["zaman"] = zaman
            guncellendi = True
            break
    if not guncellendi:
        kayit: dict = {"tarih": tarih, "fiyat": fiyat, "idx": idx}
        if zaman:
            kayit["zaman"] = zaman
        hist.append(kayit)
    hist.sort(key=lambda x: (x.get("tarih", ""), x.get("idx", 0)))
    return hist[-60:]


def kayit_zamani_bul(hist: list[dict], tarih: str) -> str:
    eslesen = [x for x in hist if x.get("tarih") == tarih]
    if eslesen:
        son = max(eslesen, key=lambda x: x.get("idx", 0))
        if son.get("zaman"):
            return str(son["zaman"])
        idx = son.get("idx")
        if isinstance(idx, (int, float)) and 1_700_000_000 <= idx <= 2_500_000_000:
            return datetime.fromtimestamp(idx, TZ).strftime("%d.%m.%Y %H:%M")
    if tarih and re.match(r"^\d{4}-\d{2}-\d{2}$", tarih):
        y, m, d = tarih.split("-")
        return f"{d}.{m}.{y}"
    return ""


def onceki_fiyat_bul(hist: list[dict], tarih: str) -> float:
    eski = [x for x in hist if x.get("tarih", "") < tarih]
    if not eski:
        return 0.0
    return max(eski, key=lambda x: (x.get("tarih", ""), x.get("idx", 0)))["fiyat"]


def main() -> None:
    simdi = datetime.now(TZ)
    bugun_str = simdi.strftime("%Y-%m-%d")
    simdi_zaman_str = simdi.strftime("%d.%m.%Y %H:%M")

    sozluk: dict[str, str] = load_json(SOZLUK_PATH, dict(VARSAYILAN_SOZLUK))
    arsiv: dict[str, list[dict]] = load_json(ARSIV_PATH, {})

    sozluk_degisti = False
    for vk, vad in VARSAYILAN_SOZLUK.items():
        if (
            not sozluk.get(vk)
            or (vk == "GGK" and sozluk.get(vk) == "INVE0 PORTFÖY ALTIN FONU")
            or (vk == "HRZ" and sozluk.get(vk) == "AKTİF PORTFÖY DİST HALKA")
        ):
            sozluk[vk] = vad
            sozluk_degisti = True

    aktif_kodlar, son_fiyatlar = alsat_fonlari_oku(list(sozluk.keys()))
    print(f"Aktif fon kodlari ({len(aktif_kodlar)}): {', '.join(aktif_kodlar)}")

    # Eksik veya eksik yazilmis ("FON" gecmeyen, ornegin DDH) fon adlarini otomatik tamamla
    tamamlanacak_kodlar = [
        k for k in sorted(set(aktif_kodlar) | set(sozluk.keys()))
        if not sozluk.get(k) or "FON" not in tr_temizle(sozluk.get(k, ""))
    ]
    ing_detayli_harita: dict[str, str] = {}
    if tamamlanacak_kodlar:
        ing_detayli_harita = ing_detayli_sozluk_cek()

    for kod in tamamlanacak_kodlar:
        mevcut_ad = sozluk.get(kod, "")
        bulunan = ing_detayli_harita.get(kod) or (fintables_uzun_ad_bul(kod) if kod in aktif_kodlar else None)
        if bulunan and (not mevcut_ad or len(bulunan) > len(mevcut_ad)):
            sozluk[kod] = bulunan
            sozluk_degisti = True
            kaynak_ad = "ING detayli" if ing_detayli_harita.get(kod) else "FVT/Fintables"
            print(f"Fon adi tamamlandi ({kaynak_ad}): {kod} -> {bulunan}")
        elif not mevcut_ad and kod in aktif_kodlar:
            print(f"UYARI: {kod} icin uzun ad bulunamadi.")

    if sozluk_degisti or not SOZLUK_PATH.exists():
        save_json(SOZLUK_PATH, dict(sorted(sozluk.items())))

    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    liste_bugun: list[dict] = []
    sayfa_tarihi = simdi
    html_bugun = ing_sayfa_getir(opener, None)
    if html_bugun:
        liste_bugun = ing_tablo_ayikla(html_bugun)
        frm = ing_form_alanlari(html_bugun)
        pt = ing_tarih_coz(frm["tarih_deger"])
        if pt:
            sayfa_tarihi = pt

        # ING varsayilan GET yaniti eski tarihli gelirse hafta ici bugunun tarihiyle POST dene
        if simdi.weekday() < 5 and sayfa_tarihi.date() < simdi.date():
            print(
                f"ING GET eski tarihli ({sayfa_tarihi.strftime('%Y-%m-%d')}), "
                f"bugun ({bugun_str}) icin POST deneniyor..."
            )
            html_post = ing_sayfa_getir(opener, simdi, html_onbellek=html_bugun, deneme_sayisi=2)
            if html_post:
                liste_post = ing_tablo_ayikla(html_post)
                frm_post = ing_form_alanlari(html_post)
                pt_post = ing_tarih_coz(frm_post["tarih_deger"])
                if liste_post:
                    liste_bugun = liste_post
                    sayfa_tarihi = pt_post or simdi

    print(f"ING satir sayisi: {len(liste_bugun)} | Sayfa tarihi: {sayfa_tarihi.strftime('%Y-%m-%d')}")
    if aktif_kodlar and not liste_bugun:
        raise SystemExit("HATA: ING verisi alinamadi, is akisi durduruldu.")

    sayfa_tarihi_str = sayfa_tarihi.strftime("%Y-%m-%d")

    # 1. gecis: Adaylari bul ve ING'nin yeni gun fiyatlarini gercekten yayinlayip yayinlamadigini kontrol et
    aday_harita: dict[str, dict | None] = {}
    yeni_gun_yayinlandi = False
    for kod in aktif_kodlar:
        uzun_ad = sozluk.get(kod)
        if not uzun_ad:
            continue
        hist = arsiv.get(kod, [])
        sev0 = ing_seviyeler(hist)
        son_sev = sev0[-1] if sev0 else None
        hedef = son_fiyatlar.get(kod, 0.0) or (son_sev["fiyat"] if son_sev else 0.0)
        aday = ing_aday_sec(liste_bugun, ing_ad_norm(uzun_ad), hedef)
        aday_harita[kod] = aday
        if aday and (not son_sev or abs(son_sev["fiyat"] - aday["fiyat"]) > 1e-7):
            yeni_gun_yayinlandi = True

    sonuclar: dict[str, dict] = {}
    onceki_gerekli: list[str] = []
    sayac = int(simdi.timestamp())

    for kod in aktif_kodlar:
        uzun_ad = sozluk.get(kod)
        if not uzun_ad:
            continue
        hist = arsiv.get(kod, [])
        sev0 = ing_seviyeler(hist)
        son_sev = sev0[-1] if sev0 else None
        son_kayit_tarihi = max((x.get("tarih", "") for x in hist), default="")
        aday = aday_harita.get(kod)

        if aday:
            fiyat = aday["fiyat"]
            ing_adi = aday["ad"]
            kaynak = "ING"
            if not son_sev or abs(son_sev["fiyat"] - fiyat) > 1e-7:
                fiyat_tarihi = sayfa_tarihi_str
                sayac += 1
                arsiv[kod] = arsive_kaydet(hist, fiyat_tarihi, fiyat, sayac, zaman=simdi_zaman_str)
            elif (
                yeni_gun_yayinlandi
                and son_kayit_tarihi < sayfa_tarihi_str
                and simdi.hour >= 15
                and sayfa_tarihi.weekday() < 5
            ):
                # Diger fonlar guncellenmis ama bu fon gun sonuna kadar sabit kalmis: yeni tarihle kaydet (%0 degisim)
                fiyat_tarihi = sayfa_tarihi_str
                sayac += 1
                arsiv[kod] = arsive_kaydet(hist, fiyat_tarihi, fiyat, sayac, zaman=simdi_zaman_str)
            else:
                fiyat_tarihi = son_kayit_tarihi or (son_sev.get("tarih") if son_sev else sayfa_tarihi_str)
        elif son_sev:
            fiyat = son_sev["fiyat"]
            ing_adi = uzun_ad
            kaynak = "ARSIV"
            fiyat_tarihi = son_kayit_tarihi or son_sev.get("tarih") or sayfa_tarihi_str
        else:
            continue

        guncelleme_zamani = kayit_zamani_bul(arsiv.get(kod, []), fiyat_tarihi)

        sonuclar[kod] = {
            "kod": kod,
            "uzun_ad": uzun_ad,
            "ing_ad": ing_adi,
            "fiyat": fiyat,
            "onceki_fiyat": 0.0,
            "degisim_yuzde": 0.0,
            "fiyat_tarihi": fiyat_tarihi,
            "guncelleme_zamani": guncelleme_zamani,
            "kaynak": kaynak,
        }

        if aday and onceki_fiyat_bul(arsiv.get(kod, []), fiyat_tarihi) <= 0:
            onceki_gerekli.append(kod)

    # Arsivde bu tarihten onceki gun kaydi olmayan fonlar icin ING'den onceki is gunlerini sorgula
    if onceki_gerekli and liste_bugun:
        kalan = list(onceki_gerekli)
        d = sayfa_tarihi
        deneme = 0
        guvenlik = 0
        while kalan and deneme < 5 and guvenlik < 14:
            guvenlik += 1
            d = d - timedelta(days=1)
            if d.weekday() >= 5:
                continue
            deneme += 1
            html_onceki = ing_sayfa_getir(opener, d)
            if not html_onceki:
                break
            liste_onceki = ing_tablo_ayikla(html_onceki)
            if not liste_onceki:
                break
            yeni_kalan = []
            for kod in kalan:
                aday_o = ing_aday_sec(liste_onceki, ing_ad_norm(sozluk[kod]), sonuclar[kod]["fiyat"])
                if aday_o and abs(aday_o["fiyat"] - sonuclar[kod]["fiyat"]) > 1e-7:
                    sayac += 1
                    arsiv[kod] = arsive_kaydet(
                        arsiv.get(kod, []), d.strftime("%Y-%m-%d"), aday_o["fiyat"], sayac
                    )
                else:
                    yeni_kalan.append(kod)
            kalan = yeni_kalan

    for kod, bilgi in sonuclar.items():
        onceki = onceki_fiyat_bul(arsiv.get(kod, []), bilgi["fiyat_tarihi"])
        if onceki > 0:
            bilgi["onceki_fiyat"] = onceki
            bilgi["degisim_yuzde"] = ((bilgi["fiyat"] / onceki) - 1.0) * 100.0

    en_yeni_tarih = max(
        (b.get("fiyat_tarihi", "") for b in sonuclar.values() if b.get("fiyat_tarihi")),
        default=sayfa_tarihi_str,
    )
    en_eski_tarih = min(
        (b.get("fiyat_tarihi", "") for b in sonuclar.values() if b.get("fiyat_tarihi")),
        default=sayfa_tarihi_str,
    )

    save_json(ARSIV_PATH, arsiv)
    cikti = {
        "son_guncelleme": simdi_zaman_str,
        "sayfa_tarihi": en_yeni_tarih,
        "en_eski_tarih": en_eski_tarih,
        "guncelleme_tarihi": bugun_str,
        "fonlar": sonuclar,
    }
    save_json(CIKTI_PATH, cikti)
    print(
        f"Tamamlandi: {len(sonuclar)} fon fon_veriler.json dosyasina yazildi "
        f"(en yeni: {en_yeni_tarih}, en eski: {en_eski_tarih})."
    )


if __name__ == "__main__":
    main()
