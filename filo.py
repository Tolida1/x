# -*- coding: utf-8 -*-
"""fullhdfilmizlesene.now -> yelon.m3u (tüm site, kategorili, yalnızca açık adresler)"""

from __future__ import annotations

import argparse
import base64
import codecs
import json
import logging
import os
import re
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from requests.exceptions import RequestException

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BASE = "https://www.fullhdfilmizlesene.now"
OUTPUT_FILE = "yelon.m3u"
MIN_KAYIT = 10  # bundan az kayıt çıkarsa eski dosya korunur

# Tüm filmleri içeren tek liste (48 kaynağın birleşimiyle aynı sayıda film verdi)
TAM_KAYNAK = "/filmizle/imdb-puani-yuksek-filmler"
# Keşif başarısız olursa kullanılacak yedek kaynak
YEDEK_KAYNAKLAR = ["/yil/2026-filmleri-izle"]
# Keşfedilen adreslerden hangi kalıplar taransın (--hepsi için)
KAYNAK_KALIBI = re.compile(r"/(?:filmizle|yil)/[^/]+")

headers = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}

# Oynatıcı (iframe) isteklerinde tarayıcının gönderdiği başlıklar
OYNATICI_BASLIKLARI = {
    "Origin": BASE,
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "iframe",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "cross-site",
}

_yerel = threading.local()
nedenler: Counter = Counter()
_kilit = threading.Lock()
_islenen = 0
BITIS = None  # --sure ile ayarlanır (monotonic zaman damgası)


def neden(metin: str) -> None:
    with _kilit:
        nedenler[metin] += 1


def oturum() -> requests.Session:
    """İş parçacığı başına bir oturum: sunucunun verdiği çerezler saklanır."""
    if not hasattr(_yerel, "s"):
        s = requests.Session()
        s.headers.update(headers)
        _yerel.s = s
    return _yerel.s


def al(url: str, referer: str | None = None, max_retries: int = 4,
       sessiz: bool = False, ekstra: dict | None = None,
       yeniden_404: bool = False) -> requests.Response | None:
    """GET + yeniden deneme. 404'te tekrar denemez (yeniden_404=True ise dener)."""
    h = {"Referer": referer} if referer else {}
    if ekstra:
        h.update(ekstra)
    son = "bilinmiyor"
    for n in range(max_retries):
        try:
            r = oturum().get(url, headers=h, timeout=15)
        except RequestException as e:
            son = e.__class__.__name__
        else:
            cloudflare = "Just a moment" in r.text[:4000]
            if r.status_code == 200 and not cloudflare:
                return r
            son = f"HTTP {r.status_code}" + (" (Cloudflare doğrulaması)" if cloudflare else "")
            if r.status_code == 404 and not cloudflare and not yeniden_404:
                break
        sleep(1.5 * (n + 1))
    neden(son)
    if not sessiz:
        logging.warning(f"{url} alınamadı: {son}")
    return None


def decode_link(encoded):
    """Eski oynatıcıdaki kodlanmış bağlantıyı çözer (av('...'))."""
    key = "K9L"
    reversed_str = encoded[::-1]
    try:
        step1 = base64.b64decode(reversed_str).decode("utf-8", errors="ignore")
    except Exception:
        return None
    output = ""
    for i in range(len(step1)):
        r = key[i % 3]
        n = ord(step1[i]) - (ord(r) % 5 + 1)
        output += chr(n)
    try:
        return base64.b64decode(output).decode("utf-8", errors="ignore")
    except Exception:
        return None


# ---------------------------------------------------------------- kaynak keşfi / liste sayfaları

def kaynak_kesfet() -> list[str]:
    """Ana sayfa ve bir liste sayfasındaki menülerden tür/yıl liste adreslerini bulur."""
    yollar: dict[str, None] = {}
    for baslangic in ("/", YEDEK_KAYNAKLAR[0]):
        r = al(BASE + baslangic, sessiz=True)
        if r is None:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.find_all("a", href=True):
            p = urlparse(urljoin(BASE + "/", a["href"]))
            if p.netloc and p.netloc != urlparse(BASE).netloc:
                continue
            yol = p.path.rstrip("/")
            if KAYNAK_KALIBI.fullmatch(yol):
                yollar[yol] = None
    bulunan = list(yollar)
    logging.info(f"Keşfedilen kaynak sayısı: {len(bulunan)}")
    return bulunan or list(YEDEK_KAYNAKLAR)


def sayfa_url(yol: str, n: int) -> str:
    return BASE + yol if n == 1 else f"{BASE}{yol}/{n}"


def liste_oku(html: str) -> list[dict]:
    """Liste sayfasındaki film kartlarını okur."""
    soup = BeautifulSoup(html, "html.parser")
    sonuc = []
    for li in soup.select("ul.list li.film"):
        a = li.select_one("a.tt[href]") or li.find("a", href=True)
        if not a:
            continue
        m = re.search(r"/film/([^/?#]+)", a["href"])
        if not m:
            continue
        ad = li.select_one(".film-title")
        en = li.select_one(".kt")
        tur = li.select_one(".ktt")
        img = li.find("img")
        tur_metin = tur.get_text(" ", strip=True) if tur else ""
        sonuc.append({
            "slug": m.group(1),
            "tr": ad.get_text(" ", strip=True) if ad else m.group(1).replace("-", " ").title(),
            "en": en.get_text(" ", strip=True) if en else None,
            "genre": (tur_metin.split(",")[0].strip() if tur_metin else "Diğer"),
            "poster": img.get("src") if img else None,
        })
    return sonuc


def son_sayfa_bul(html: str) -> int:
    soup = BeautifulSoup(html, "html.parser")
    en_buyuk = 1
    for a in soup.select(".sayfalama a"):
        m = re.search(r"(\d+)\s*$", a.get("aria-label", "")) or re.fullmatch(
            r"\d+", a.get_text(strip=True)
        )
        if m:
            en_buyuk = max(en_buyuk, int(m.group(1) if m.groups() else m.group(0)))
    return en_buyuk


def kaynak_tara(yol: str, max_sayfa: int) -> list[dict]:
    r = al(sayfa_url(yol, 1), sessiz=True, yeniden_404=True)
    if r is None:
        logging.warning(f"{yol}: ilk sayfa alınamadı")
        return []
    ilk = liste_oku(r.text)
    son = son_sayfa_bul(r.text)
    if max_sayfa:
        son = min(son, max_sayfa)

    def sayfa_cek(n: int) -> list[dict]:
        rr = al(sayfa_url(yol, n), sessiz=True, yeniden_404=True)
        return liste_oku(rr.text) if rr is not None else []

    sonuc = list(ilk)
    with ThreadPoolExecutor(max_workers=3) as ex:
        for kayitlar in ex.map(sayfa_cek, range(2, son + 1)):
            sonuc.extend(kayitlar)
    logging.info(f"{yol}: {son} sayfa, {len(sonuc)} film kartı.")
    return sonuc


# ---------------------------------------------------------------- film sayfası / video

def _ilk(kalip: str, metin: str) -> str | None:
    m = re.search(kalip, metin)
    return m.group(1) if m else None


def scx_coz(kodlu: str) -> str | None:
    """scx içindeki kodlu adres: ROT13 -> base64."""
    try:
        r = codecs.decode(kodlu, "rot13")
        r += "=" * (-len(r) % 4)
        url = base64.b64decode(r).decode("utf-8", errors="ignore").strip()
        return url if url.startswith("http") else None
    except Exception:
        return None


def scx_oynaticilar(film_page: str) -> list[str]:
    """Film sayfasındaki 'var scx = {...}' içinden oynatıcı adreslerini çıkarır."""
    m = re.search(r"var\s+scx\s*=\s*(\{.*?\})\s*;", film_page, re.S)
    if not m:
        return []
    try:
        veri = json.loads(m.group(1))
    except ValueError:
        return []
    adresler: list[str] = []
    kaynaklar = sorted(
        (v for v in veri.values() if isinstance(v, dict)),
        key=lambda v: v.get("order", 99),
    )
    for k in kaynaklar:
        sx = k.get("sx", {}) or {}
        for anahtar in ("t", "p"):
            for kodlu in sx.get(anahtar, []) or []:
                url = scx_coz(str(kodlu))
                if url and url not in adresler:
                    adresler.append(url)
    return adresler


def api_oynatici(metin: str) -> str | None:
    """player/api.php cevabı: JSON içindeki 'html' bir adres ya da tam <iframe ...> olabilir."""
    html = ""
    try:
        html = str(json.loads(metin).get("html", ""))
    except (ValueError, AttributeError):
        m = re.search(r'"html"\s*:\s*"((?:[^"\\]|\\.)*)"', metin)
        html = m.group(1) if m else ""
    html = html.replace("\\/", "/").replace('\\"', '"').strip()
    if not html:
        return None
    m = re.search(r"""src\s*=\s*["']([^"']+)["']""", html)
    if m:
        return m.group(1)
    return html if html.startswith(("http", "//")) else None


def _kacis_coz(s: str) -> str:
    s = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), s)
    s = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)
    return s.replace("\\/", "/")


def video_bul(iframe_page: str) -> str | None:
    """Oynatıcı sayfasında düz yazı olarak duran video adresini çıkarır."""
    sayfa = _kacis_coz(iframe_page)

    kodlu = _ilk(r"\"file\"\s*:\s*av\(['\"]([^'\"]+)['\"]\)", sayfa) or _ilk(
        r"\bav\(['\"]([^'\"]+)['\"]\)", sayfa
    )
    if kodlu:
        video = decode_link(kodlu)
        if video:
            return video

    for m in re.finditer(r"""["']?file["']?\s*:\s*["']([^"']+)["']""", sayfa):
        u = m.group(1).strip()
        if u.startswith(("http", "//")) and not re.search(
            r"\.(?:vtt|srt|jpg|jpeg|png|webp|gif|js|css)(?:\?|$)", u, re.I
        ):
            return "https:" + u if u.startswith("//") else u

    duz = re.search(r"""["'](https?://[^"'<>\\\s]+?\.(?:m3u8|mp4)(?:\?[^"'<>\\\s]*)?)["']""", sayfa)
    return duz.group(1) if duz else None


def oynatici_dene(aday: str):
    """Bir oynatıcı adresini açıp video + altyazıları çıkarmayı dener."""
    aday = aday.replace("\\/", "/").strip()
    if aday.startswith("//"):
        aday = "https:" + aday
    url = urljoin(BASE + "/", aday)
    ir = al(url, referer=BASE + "/", sessiz=True, ekstra=OYNATICI_BASLIKLARI)
    if ir is None:
        return None, []
    video = video_bul(ir.text)
    if not video:
        return None, []
    tracks = [
        (urljoin(url, s), label)
        for s, label in re.findall(
            r'<track[^>]+src=[\'"]([^\'"]+)[\'"][^>]*label=[\'"]([^\'"]+)[\'"]', ir.text
        )
    ]
    return video, tracks


def get_video_and_subtitles(slug: str, meta: dict):
    film_url = f"{BASE}/film/{slug}/"
    tr_title = meta["tr"]
    en_title = meta.get("en")
    genre = meta.get("genre") or "Diğer"
    poster_url = meta.get("poster")

    r = al(film_url, referer=BASE + "/", sessiz=True)
    if r is None:
        return None, [], poster_url, genre, tr_title, en_title
    film_page = r.text
    soup = BeautifulSoup(film_page, "html.parser")

    vid = _ilk(r"vidid\s*=\s*['\"]([^'\"]+)['\"]", film_page)
    poster_url = _ilk(r"vidimg\s*=\s*['\"]([^'\"]+)['\"]", film_page) or poster_url

    video_url, tracks = None, []
    denenen = 0

    for aday in scx_oynaticilar(film_page):
        denenen += 1
        video_url, tracks = oynatici_dene(aday)
        if video_url:
            break

    if not video_url and vid:
        api_url = f"{BASE}/player/api.php?id={vid}&type=t&name=atom&get=video&format=json"
        ar = al(api_url, referer=film_url, sessiz=True)
        aday = api_oynatici(ar.text) if ar is not None else None
        if aday:
            denenen += 1
            video_url, tracks = oynatici_dene(aday)

    if not video_url:
        f = soup.find("iframe", src=True) or soup.find("iframe", attrs={"data-src": True})
        aday = (f.get("src") or f.get("data-src")) if f else None
        if aday:
            denenen += 1
            video_url, tracks = oynatici_dene(aday)

    if not video_url:
        neden("oynatıcı adresi yok" if denenen == 0 else "video adresi açık değil (şifreli/yok)")
    return video_url, tracks, poster_url, genre, tr_title, en_title


# ---------------------------------------------------------------- M3U

def _q(metin: str) -> str:
    return (metin or "").replace('"', "'")


def build_entry(slug, video_url, subtitles, poster_url, genre, tr_title, en_title) -> str:
    display_title = f"{tr_title} ({en_title})" if en_title else tr_title
    satir = f'#EXTINF:-1 tvg-id="{_q(slug)}" tvg-name="{_q(tr_title)}"'
    if poster_url:
        satir += f' tvg-logo="{_q(poster_url)}"'
    satir += f' group-title="{_q(genre)}",{display_title}\n'

    sorted_subs = sorted(subtitles, key=lambda x: ("Türkçe" not in x[1], x[1]))
    for sub_url, _label in sorted_subs:
        satir += f"#EXTVLCOPT:sub-file={sub_url}\n"
    # Uygulama HLS'i adreste ".m3u8" geçince tanıyor; #parça HTTP'ye gitmez.
    if ".m3u8" not in video_url.lower():
        video_url += "#.m3u8"
    return satir + video_url + "\n"


def process_film(meta: dict) -> tuple[str, str] | None:
    """(kategori, M3U girişi) döndürür; açık adres yoksa None."""
    global _islenen
    if BITIS and monotonic() > BITIS:
        neden("süre doldu, işlenmedi")
        return None
    slug = meta["slug"]
    sonuc = None
    try:
        video_url, subtitles, poster_url, genre, tr_title, en_title = get_video_and_subtitles(slug, meta)
        if video_url:
            sonuc = (genre, build_entry(slug, video_url, subtitles, poster_url,
                                        genre, tr_title, en_title))
    except Exception as e:
        neden(f"beklenmeyen hata: {e.__class__.__name__}")
        logging.error(f"{slug} işlenirken hata: {e}")
    with _kilit:
        _islenen += 1
        if _islenen % 500 == 0:
            logging.info(f"İlerleme: {_islenen} film işlendi.")
    return sonuc


def build_m3u(max_sayfa=0, limit=0, output_file=OUTPUT_FILE, max_workers=6,
              kaynaklar=None, hepsi=False) -> int:
    kullanici_kaynagi = bool(kaynaklar)
    if not kaynaklar:
        kaynaklar = kaynak_kesfet() if hepsi else [TAM_KAYNAK]

    filmler: dict[str, dict] = {}
    for yol in kaynaklar:
        for meta in kaynak_tara(yol, max_sayfa):
            filmler.setdefault(meta["slug"], meta)

    # Tam liste alınamadı ya da beklenenden küçükse (site değişmiş olabilir) yedeklere geç
    if not hepsi and not kullanici_kaynagi and (
        not filmler or (not max_sayfa and len(filmler) < 1000)
    ):
        logging.warning("Tam liste alınamadı/küçük, yedek kaynaklar taranıyor...")
        yedekler = list(dict.fromkeys(YEDEK_KAYNAKLAR + kaynak_kesfet()))
        for yol in yedekler:
            if yol in kaynaklar:
                continue
            for meta in kaynak_tara(yol, max_sayfa):
                filmler.setdefault(meta["slug"], meta)
            if max_sayfa and filmler:   # deneme modunda ilk çalışan kaynak yeter
                break

    liste = list(filmler.values())
    logging.info(f"Toplam {len(liste)} benzersiz film bulundu.")
    if limit:
        liste = liste[:limit]
    logging.info(f"{len(liste)} film için video adresi aranacak.")

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        sonuclar = list(ex.map(process_film, liste))  # sıra korunur

    girisler = [s for s in sonuclar if s]
    girisler.sort(key=lambda x: x[0].casefold())      # kategoriye göre (kararlı sıralama)
    logging.info(f"Açık adresli: {len(girisler)}  Atlanan: {len(sonuclar) - len(girisler)}")

    kategoriler = Counter(g for g, _ in girisler)
    logging.info("Kategori dağılımı: " + ", ".join(f"{k}: {v}" for k, v in kategoriler.most_common()))
    if nedenler:
        logging.info("Atlama/hata nedenleri:")
        for n, c in nedenler.most_common():
            logging.info(f"  {c:6d} x {n}")

    if len(girisler) < MIN_KAYIT and not limit and not max_sayfa:
        logging.error(
            f"Sadece {len(girisler)} kayıt bulundu (eşik {MIN_KAYIT}). "
            f"Mevcut {output_file} KORUNDU."
        )
        return 1
    if not girisler:
        logging.error("Hiç kayıt yok, dosya yazılmadı.")
        return 1

    gecici = output_file + ".tmp"
    with open(gecici, "w", encoding="utf-8", newline="\n") as f:
        f.write("#EXTM3U\n")
        f.writelines(g for _, g in girisler)
    os.replace(gecici, output_file)
    logging.info(f"{len(girisler)} film {output_file} dosyasına yazıldı.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=0, help="kaynak başına en fazla sayfa (0 = hepsi)")
    ap.add_argument("--limit", type=int, default=0, help="test için en fazla N film")
    ap.add_argument("--workers", type=int, default=6, help="paralel iş sayısı")
    ap.add_argument("--hepsi", action="store_true", help="48 kaynağın hepsini tara (yavaş)")
    ap.add_argument("--kaynak", action="append",
                    help='liste adresi, tekrarlanabilir. Örn: --kaynak /filmizle/korku-filmleri')
    ap.add_argument("--sure", type=int, default=0,
                    help="dakika; dolunca kalan filmler atlanır, eldekiler yazılır")
    a = ap.parse_args()
    if a.sure:
        BITIS = monotonic() + a.sure * 60
    sys.exit(build_m3u(max_sayfa=a.pages, limit=a.limit, max_workers=a.workers,
                       kaynaklar=a.kaynak, hepsi=a.hepsi))
