"""Cliente de LibGen (Library Genesis) — sin límites, sin cuenta.

Usa BeautifulSoup para parsear la tabla HTML de resultados.
Soporta la familia libgen.li (fork principal) y .is/.rs/.st.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from ..models import Book

MIRRORS = [
    "https://libgen.li",
    "https://libgen.vg",
    "https://libgen.la",
    "https://libgen.is",
    "https://libgen.rs",
    "https://libgen.st",
]

UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    )
}

_MD5_RE = re.compile(r"(?:md5=|btih:)([a-fA-F0-9]{32})", re.I)

_EXT_KNOWN = {
    "epub",
    "pdf",
    "mobi",
    "azw3",
    "fb2",
    "djvu",
    "txt",
    "cbr",
    "cbz",
    "rtf",
    "doc",
    "docx",
    "html",
    "htm",
    "lit",
    "pdb",
    "zip",
}

_LANG_WORDS = {
    "english": "en",
    "inglés": "en",
    "ingles": "en",
    "spanish": "es",
    "español": "es",
    "espanol": "es",
    "catalan": "ca",
    "català": "ca",
    "catalán": "ca",
    "french": "fr",
    "français": "fr",
    "francés": "fr",
    "german": "de",
    "deutsch": "de",
    "alemán": "de",
    "italian": "it",
    "italiano": "it",
    "portuguese": "pt",
    "português": "pt",
    "portugués": "pt",
    "russian": "ru",
    "русский": "ru",
    "romanian": "ro",
    "română": "ro",
    "dutch": "nl",
    "polish": "pl",
}


@dataclass
class _Row:
    md5: str
    title: str
    author: str
    year: Optional[int]
    language: str
    extension: str


def _pick_text(cell) -> str:
    """Texto limpio de una celda (BeautifulSoup .get_text)."""
    if cell is None:
        return ""
    return " ".join(cell.get_text(" ", strip=True).split())


def _parse_year(text: str) -> Optional[int]:
    m = re.search(r"\b(19|20)\d{2}\b", text or "")
    if m:
        try:
            return int(m.group(0))
        except ValueError:
            return None
    return None


def _parse_language(text: str) -> str:
    tl = (text or "").lower()
    for word, code in _LANG_WORDS.items():
        if word in tl:
            return code
    return ""


def _parse_extension(text: str) -> str:
    for token in re.split(r"[\s/,]+", (text or "").lower()):
        t = token.strip(".")
        if t in _EXT_KNOWN:
            return t
    return ""


class LibgenClient:
    def __init__(self):
        self.client = httpx.Client(headers=UA, timeout=30.0, follow_redirects=True)
        self.mirror = self._pick_mirror()

    # ─── Descubrimiento ────────────────────────────────────────────────

    def _pick_mirror(self) -> str:
        for m in MIRRORS:
            try:
                r = httpx.get(
                    f"{m}/index.php",
                    params={"req": "test"},
                    headers=UA,
                    timeout=8.0,
                    follow_redirects=True,
                )
                if r.status_code == 200 and "<table" in r.text.lower():
                    return m
            except httpx.RequestError:
                continue
        return MIRRORS[0]

    # ─── Búsqueda ──────────────────────────────────────────────────────

    def search(
        self,
        query: str,
        limit: int = 20,
        lang: Optional[str] = None,
    ) -> list[Book]:
        """Busca en LibGen. `lang` = código ISO ('es', 'en', 'ca'...)."""
        r = self.client.get(f"{self.mirror}/index.php", params={"req": query})
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "lxml")

        # La tabla de resultados es la que contiene enlaces ads.php?md5=
        results_table = None
        for table in soup.find_all("table"):
            if table.find("a", href=re.compile(r"md5=")):
                results_table = table
                break
        if results_table is None:
            return []

        out: list[Book] = []
        seen: set[str] = set()

        for row in results_table.find_all("tr"):
            if len(out) >= limit:
                break
            md5_m = _MD5_RE.search(str(row))
            if not md5_m:
                continue
            md5 = md5_m.group(1).lower()
            if md5 in seen:
                continue

            cells = row.find_all("td")
            if len(cells) < 5:
                continue

            # Estrategia de extracción robusta:
            # 1. Título: primer <a> cuyo href apunte a book/index.php o edition.php
            title = ""
            for a in row.find_all("a", href=True):
                href = a["href"]
                if "book/index.php" in href or "edition.php" in href:
                    title = _pick_text(a)
                    if title and len(title) > 2:
                        break

            # 2. Autor: primer enlace a /author/ o texto del segundo <td>
            author = ""
            for a in row.find_all("a", href=True):
                if "/author/" in a["href"]:
                    author = _pick_text(a)
                    if author:
                        break
            if not author and len(cells) >= 2:
                author = _pick_text(cells[1])

            # 3. Año, idioma, extensión: buscar en todo el texto de la fila
            row_text = _pick_text(row)
            year = _parse_year(row_text)
            language = _parse_language(row_text)
            extension = _parse_extension(row_text) or "epub"

            # Filtro de idioma si se pidió
            if lang and language and language != lang:
                continue

            if not title:
                continue

            seen.add(md5)
            out.append(
                Book(
                    source="libgen",
                    source_id=md5,
                    title=title,
                    author=author,
                    year=year,
                    language=language or "en",
                    extension=extension,
                    download_hash=md5,
                    cover_url="",
                )
            )

        return out

    # ─── Descarga ─────────────────────────────────────────────────────

    def get_download_link(self, md5: str) -> str:
        md5 = md5.lower()
        r = self.client.get(f"{self.mirror}/ads.php", params={"md5": md5})
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "lxml")

        # Buscar <a href="get.php?md5=..."> dentro de la página de ads
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "get.php" in href and "md5" in href:
                return urljoin(self.mirror, href)

        # Alternativa: a veces el enlace está en un <a> con texto "GET"
        for a in soup.find_all("a", href=True):
            if a.get_text(strip=True).upper() == "GET":
                return urljoin(self.mirror, a["href"])

        raise RuntimeError(
            f"No se encontró enlace de descarga en ads.php para MD5 {md5}. "
            "El mirror puede requerir JavaScript o haber cambiado el HTML."
        )

    def download(
        self,
        md5: str,
        out_dir: Path,
        title_hint: str = "",
        progress_cb=None,
        is_cancelled=None,
    ) -> Path:
        import time

        out_dir.mkdir(parents=True, exist_ok=True)
        link = self.get_download_link(md5)
        with self.client.stream("GET", link, follow_redirects=True) as r:
            r.raise_for_status()
            cd = r.headers.get("content-disposition", "") or ""
            fname = None
            m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd, re.I)
            if m:
                fname = m.group(1).strip().strip('"').strip("'")
            if not fname:
                safe = "".join(
                    c for c in (title_hint or md5)[:60] if c.isalnum() or c in " -_"
                )
                fname = f"{safe or md5}.epub"
            fpath = out_dir / fname

            total = int(r.headers.get("content-length") or 0)
            received = 0
            start = time.monotonic()
            last_report = 0.0
            with fpath.open("wb") as f:
                for chunk in r.iter_bytes(chunk_size=65536):
                    if is_cancelled and is_cancelled():
                        f.close()
                        fpath.unlink(missing_ok=True)
                        raise RuntimeError("Cancelada por el usuario")
                    f.write(chunk)
                    received += len(chunk)
                    now = time.monotonic()
                    if progress_cb and (now - last_report >= 0.35 or (total and received >= total)):
                        last_report = now
                        elapsed = max(now - start, 0.001)
                        bps = received / elapsed
                        speed = (
                            f"{bps / (1024 * 1024):.1f}MiB"
                            if bps >= 1024 * 1024
                            else f"{bps / 1024:.0f}KiB"
                        )
                        pct = min(100, int(received * 100 / total)) if total > 0 else 0
                        eta = ""
                        if total > received and bps > 0:
                            rem = int((total - received) / bps)
                            eta = f"{rem}s" if rem < 60 else f"{rem // 60}m{rem % 60:02d}s"
                        progress_cb(pct, speed, eta)
        return fpath
