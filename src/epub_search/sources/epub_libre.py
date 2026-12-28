"""Lectura del CSV de EpubLibre (formato biblioteca_epub) y normalización de magnets.
Basado en el código decompilado de biblioteca_epub 1.4.0.
"""
import csv
import re
from pathlib import Path
from typing import Optional
from ..models import Book

# ─── Trackers (los mismos que usa la comunidad; la app original NO los pone,
#     confía en DHT de libtorrent. Con aria2c necesitamos estos para encontrar peers.)
TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://www.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://p4p.arenabg.ch:1337/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.torrent.eu.org:451/announce",
]

_HEX40 = "0123456789abcdefABCDEF"
_BASE32_32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"

_PATRON_PUBLICADO = re.compile(r"^([AP]):(\d{2})-(\d{2})-(\d{4})$")


def parsear_publicado(valor: str):
    """Convierte 'P:15-12-2026' a ('P', '2026-12-15'). Devuelve (None, None) si no encaja."""
    m = _PATRON_PUBLICADO.match((valor or "").strip())
    if not m:
        return (None, None)
    tipo, dia, mes, anio = m.groups()
    return (tipo, f"{anio}-{mes}-{dia}")


def normalizar_magnet(enlace_str: str, add_trackers: bool = True) -> Optional[str]:
    """Convierte el campo 'Enlace(s)' del CSV en un magnet URI usable.
    Acepta hex40, base32-32, magnet completo, o URL http(s).
    Devuelve None si no hay nada usable.
    """
    if not enlace_str:
        return None
    crudo = enlace_str.split(",")[0].strip().strip("'\"[] ")
    if not crudo:
        return None

    if len(crudo) == 40 and all(c in _HEX40 for c in crudo):
        magnet = f"magnet:?xt=urn:btih:{crudo}"
    elif len(crudo) == 32 and all(c in _BASE32_32 for c in crudo.upper()):
        magnet = f"magnet:?xt=urn:btih:{crudo.upper()}"
    elif crudo.startswith("magnet:") or crudo.startswith("http"):
        return crudo
    else:
        return None

    if add_trackers:
        for tr in TRACKERS:
            magnet += f"&tr={tr}"
    return magnet


def _parse_year(v) -> Optional[int]:
    if not v:
        return None
    try:
        return int(str(v)[:4])
    except (ValueError, TypeError):
        return None


def _parse_int(v) -> Optional[int]:
    try:
        return int(str(v).strip())
    except (ValueError, TypeError):
        return None


def _parse_float(v) -> Optional[float]:
    try:
        return float(str(v).replace(",", ".").strip())
    except (ValueError, TypeError):
        return None

def _lang_code(idioma: str) -> str:
    """Convierte el nombre del idioma del CSV a código ISO 639-1."""
    i = (idioma or "").strip().lower()
    if i.startswith("espa"):  return "es"
    if i.startswith("catal"): return "ca"
    if i.startswith("ingl"):  return "en"
    if i.startswith("franc"): return "fr"
    if i.startswith("alem"):  return "de"
    if i.startswith("galleg"): return "gl"
    if i.startswith("ital"):  return "it"
    if i.startswith("esper"): return "eo"
    if i.startswith("eusk"):  return "eu"
    if i.startswith("port"):  return "pt"
    if i.startswith("suec"):  return "sv"
    if i.startswith("manda"): return "zh"
    return i[:2] if i else ""

def fetch_books(
    csv_path: str | Path,
    limit: int = 0,
    only_spanish: bool = True,
    only_available: bool = True,
) -> list[Book]:
    """Lee el CSV de EpubLibre. Formato: 17 columnas, coma-delimitado, con comillas."""
    csv_path = Path(csv_path)
    if not csv_path.exists():
        raise FileNotFoundError(f"No existe el CSV: {csv_path}")

    books: list[Book] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, delimiter=",", quotechar='"')
        next(reader, None)  # cabecera
        for i, row in enumerate(reader):
            if limit and i >= limit:
                break
            if len(row) < 17:
                continue

            epl_id = row[0].strip()
            titulo = row[1].strip()
            autor = row[2].strip()
            generos = row[3].strip()
            coleccion = row[4].strip()
            volumen = row[5].strip()
            ano = row[6].strip()
            sinopsis = row[7][:1500]
            paginas = row[8].strip()
            revision = row[9].strip()
            idioma = row[10].strip()
            publicado = row[11].strip()
            estado = row[12].strip()
            valoracion = row[13].strip()
            votos = row[14].strip()
            enlace = row[15].strip()
            portada = row[16].strip()

            if not titulo or not enlace:
                continue
            if only_spanish and not idioma.lower().startswith("espa"):
                continue
            if only_available and not estado.lower().startswith("disp"):
                continue

            tipo_pub, fecha_pub = parsear_publicado(publicado)
            if not fecha_pub:
                continue

            magnet = normalizar_magnet(enlace)
            if magnet is None:
                continue

            books.append(Book(
                source="epublibre",
                source_id=epl_id,
                title=titulo,
                author=autor,
                publisher=coleccion,
                year=_parse_year(ano),
                language=_lang_code(idioma),
                extension="epub",
                magnet=magnet,
                download_hash=enlace.upper(),
                cover_url=portada,
                genres=generos,
                synopsis=sinopsis,
                pages=_parse_int(paginas),
                rating=_parse_float(valoracion),
                revision=revision,
                collection=coleccion,
                volume=volumen,
            ))
    return books
