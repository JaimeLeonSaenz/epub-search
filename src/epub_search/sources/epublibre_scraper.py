"""Scraper incremental de novedades de EpubLibre.
Usa curl_cffi para saltar Cloudflare. Fallback opcional a FlareSolverr.
"""
import os
import re
import time
from dataclasses import dataclass
from typing import Optional

from bs4 import BeautifulSoup

from ..models import Book
from ..db import normalize_text

BASE = "https://epublibre.org"
CATALOGO_URL = f"{BASE}/catalogo/index/{{pagina}}/todos/todos/sin/todos/"
DETALLE_URL = f"{BASE}/libro/detalle/{{id}}"

_ID_RE = re.compile(r"/libro/detalle/(\d+)")

try:
    from curl_cffi import requests as curl_requests
    _HAS_CURL_CFFI = True
except ImportError:
    _HAS_CURL_CFFI = False


@dataclass
class _ScrapedBook:
    epl_id: str
    title: str
    author: str
    year: Optional[int]
    magnet: str
    cover_url: str = ""


def _get_html(url: str, timeout: int = 30) -> str:
    if _HAS_CURL_CFFI:
        try:
            r = curl_requests.get(
                url,
                impersonate="chrome",
                timeout=timeout,
                headers={
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "es-ES,es;q=0.9",
                },
            )
            if r.status_code == 200 and "cloudflare" not in r.text.lower():
                return r.text
            print(f"[scraper] curl_cffi status {r.status_code}")
        except Exception as e:
            print(f"[scraper] curl_cffi falló: {e}")

    flaresolverr = os.environ.get("FLARESOLVERR_URL")
    if flaresolverr:
        import httpx
        payload = {
            "cmd": "request.get",
            "url": url,
            "maxTimeout": timeout * 1000,
        }
        r = httpx.post(flaresolverr, json=payload, timeout=timeout + 10)
        r.raise_for_status()
        data = r.json()
        if data.get("status") == "ok":
            return data["solution"]["response"]
        raise RuntimeError(f"FlareSolverr error: {data.get('message')}")

    raise RuntimeError(
        "No se pudo obtener la página. Cloudflare puede estar bloqueando. "
        "Instala curl_cffi o configura FLARESOLVERR_URL."
    )


def fetch_novedades(paginas: int = 5, pausa: float = 3.0, existentes: set[str] | None = None, stop_cuando_sin_nuevos: bool = False) -> list[str]:
    """Recorre páginas del catálogo. stop_cuando_sin_nuevos=False → NO se detiene."""
    ids: list[str] = []
    seen: set[str] = set()
    consecutive_old = 0

    for p in range(paginas):
        url = CATALOGO_URL.format(pagina=p)
        print(f"[novedades] Página {p}: {url}")
        try:
            html = _get_html(url)
        except Exception as e:
            print(f"[novedades] Error página {p}: {e}")
            continue

        nuevos = [m for m in _ID_RE.findall(html) if m not in seen]
        if not nuevos:
            print(f"[novedades] Página {p} vacía")
            if stop_cuando_sin_nuevos:
                break
            continue

        seen.update(nuevos)
        ids.extend(nuevos)

        # Solo parar si EXPLÍCITAMENTE se pide y hay 5 páginas seguidas sin nada nuevo
        if stop_cuando_sin_nuevos and existentes is not None:
            desconocidos = [m for m in nuevos if m not in existentes]
            if not desconocidos:
                consecutive_old += 1
                if consecutive_old >= 5:
                    print(f"[novedades] {consecutive_old} páginas seguidas sin IDs nuevos → deteniendo")
                    break
            else:
                consecutive_old = 0

        time.sleep(pausa)
    return ids


def _absolute(url: str) -> str:
    """Convierte una URL relativa en absoluta (de EpubLibre)."""
    if not url:
        return ""
    url = url.strip()
    if url.startswith("http://") or url.startswith("https://"):
        return url
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return BASE + url
    return BASE + "/" + url


def _extract_cover(soup: BeautifulSoup, _epl_id: str) -> str:
    del _epl_id
    """Extrae la URL de la portada con varias estrategias, de más a menos fiable."""
    # 1. og:image meta
    og_img = soup.find("meta", property="og:image")
    if og_img and og_img.get("content"):
        url = _absolute(og_img["content"])
        if url.startswith("https://"):
            return url

    # 2. img con id="portada" o class con "portada" / "cover"
    for img in soup.find_all("img"):
        attrs = " ".join([
            img.get("id", "") or "",
            " ".join(img.get("class", []) or []),
            img.get("alt", "") or "",
        ]).lower()
        if any(k in attrs for k in ("portada", "cover", "cubierta")):
            src = img.get("src") or img.get("data-src") or ""
            if src:
                return _absolute(src)

    # 3. Buscar <img> cuyo alt coincida con el título del libro
    title_tag = soup.find("h1")
    if title_tag:
        title_txt = title_tag.get_text(strip=True).lower()[:30]
        for img in soup.find_all("img"):
            alt = (img.get("alt") or "").lower()
            if title_txt and title_txt in alt:
                src = img.get("src") or img.get("data-src") or ""
                if src:
                    return _absolute(src)

    # 4. Fallback: enlace a un host de imágenes conocido
    known_hosts = ("postimg.cc", "i.ibb.co", "ibb.co", "imgur.com", "imgz.co", "mediafire.com")
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if any(host in href for host in known_hosts):
            return _absolute(href)

    return ""


def _extract_title(soup: BeautifulSoup) -> str:
    """Extrae el título con múltiples estrategias, priorizando la estructura de EpubLibre."""
    # 1. Div con clase "titulo" (estructura actual de EpubLibre)
    titulo_div = soup.find("div", class_=re.compile(r"titulo|title|nombre", re.I))
    if titulo_div:
        title = titulo_div.get_text(strip=True)
        if title and len(title) > 2:
            return title
    
    # 2. Meta og:title
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        return og["content"].strip()
    
    # 3. H1 principal
    h1 = soup.find("h1")
    if h1:
        title = h1.get_text(strip=True)
        if title and len(title) > 2:
            return title
    
    # 4. Primer enlace que apunte a /libro/
    link = soup.find("a", href=re.compile(r"/libro/"))
    if link:
        title = link.get_text(strip=True)
        if title and len(title) > 2:
            return title
    
    return ""


def _extract_author(soup: BeautifulSoup) -> str:
    """Extrae el autor."""
    autor_a = soup.find("a", href=re.compile(r"/autor/"))
    if autor_a:
        return autor_a.get_text(strip=True)
    
    # Fallback: buscar en meta
    og_author = soup.find("meta", property="og:author")
    if og_author and og_author.get("content"):
        return og_author["content"].strip()
    
    return ""


def _extract_year(soup: BeautifulSoup) -> Optional[int]:
    """Extrae el año."""
    m = re.search(r"\b(19|20)\d{2}\b", soup.get_text())
    if m:
        return int(m.group(0))
    
    # Fallback: buscar en meta
    og_date = soup.find("meta", property="og:published_time")
    if og_date:
        m = re.search(r"\b(19|20)\d{2}\b", og_date.get("content", ""))
        if m:
            return int(m.group(0))
    
    return None


def _extract_magnet(soup: BeautifulSoup, html: str) -> str:
    """Extrae el magnet link con múltiples estrategias."""
    # 1. Botón con id="en_desc" (estructura clásica)
    magnet_a = soup.find("a", id="en_desc")
    if magnet_a and magnet_a.get("href") and magnet_a["href"].startswith("magnet:"):
        return magnet_a["href"]
    
    # 2. Cualquier enlace que contenga "magnet:"
    for a in soup.find_all("a", href=True):
        if a["href"].startswith("magnet:"):
            return a["href"]
    
    # 3. Regex en todo el HTML (último recurso)
    magnet_re = re.compile(r'(magnet:\?xt=urn:btih:[A-Fa-f0-9]{40}[^"\s]*)')
    m = magnet_re.search(html)
    if m:
        return m.group(1)
    
    return ""


def fetch_detalle(epl_id: str, pausa: float = 3.0) -> Optional[_ScrapedBook]:
    url = DETALLE_URL.format(id=epl_id)
    html = _get_html(url)
    soup = BeautifulSoup(html, "lxml")

    magnet = _extract_magnet(soup, html)
    if not magnet:
        print(f"[detalle {epl_id}] Sin magnet")
        return None

    title = _extract_title(soup)
    author = _extract_author(soup)
    year = _extract_year(soup)
    cover_url = _extract_cover(soup, epl_id)

    time.sleep(pausa)
    return _ScrapedBook(
        epl_id=epl_id,
        title=title,
        author=author,
        year=year,
        magnet=magnet,
        cover_url=cover_url,
    )


def scrape_novedades(
    paginas: int = 3,
    pausa: float = 3.0,
    solo_nuevos: set[str] | None = None,
) -> list[Book]:
    ids = fetch_novedades(paginas=paginas, pausa=pausa, existentes=solo_nuevos)
    print(f"[novedades] {len(ids)} IDs encontrados")

    if solo_nuevos is not None:
        ids = [i for i in ids if i not in solo_nuevos]
        print(f"[novedades] {len(ids)} IDs nuevos (no en la DB)")

    libros: list[Book] = []
    for i, epl_id in enumerate(ids, 1):
        print(f"  [{i}/{len(ids)}] {epl_id}…", end=" ", flush=True)
        try:
            scraped = fetch_detalle(epl_id, pausa=pausa)
        except Exception as e:
            print(f"✗ (error: {e})")
            continue
        if scraped and scraped.magnet:
            m = re.search(r"btih:([A-Fa-f0-9]{40})", scraped.magnet)
            h = m.group(1).upper() if m else ""
            libros.append(
                Book(
                    source="epublibre",
                    source_id=scraped.epl_id,
                    title=normalize_text(scraped.title) if scraped.title else f"(sin título) {scraped.epl_id}",
                    author=normalize_text(scraped.author) if scraped.author else "",
                    year=scraped.year,
                    language="es",
                    extension="epub",
                    magnet=scraped.magnet,
                    download_hash=h,
                    cover_url=scraped.cover_url,
                )
            )
            print(f"✓ ({scraped.title[:40]})")
        else:
            print("✗")
    return libros