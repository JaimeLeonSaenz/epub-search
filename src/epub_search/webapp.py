"""Web app local para epub-search.

Uso:
    epub-search web              # arranca en http://127.0.0.1:8000
    epub-search web --port 9000
    epub-search web --reload     # recarga automática al editar código
"""

import hashlib
import io
import json
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse, urlunparse

import httpx
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from . import db
from .config import CACHE_DIR, DB_PATH

APP_VERSION = "0.6.7"
# Pon tu repositorio de GitHub aquí (ej. "jaimeleon/epub-search") para avisos automáticos desde Releases
GITHUB_REPO = "JaimeLeonSaenz/epub-search"

app = FastAPI(title="epub-search", version=APP_VERSION)

_notify_cb = None
_show_window_cb = None
_quit_cb = None
_app_update_state: dict = {
    "running": False,
    "progress": 0,
    "message": "",
    "error": None,
    "installer_path": "",
    "ready": False,
}
_app_update_lock = threading.Lock()


def set_notify_callback(cb) -> None:
    """Registra una función (title, message) para notificaciones nativas (pystray)."""
    global _notify_cb
    _notify_cb = cb


def set_show_window_callback(cb) -> None:
    """Registra una función () para traer la ventana al frente (instancia única)."""
    global _show_window_cb
    _show_window_cb = cb


def set_quit_callback(cb) -> None:
    """Registra una función () para cerrar limpiamente la app (ej. al actualizar)."""
    global _quit_cb
    _quit_cb = cb


@app.post("/api/window/show")
def api_window_show():
    if _show_window_cb is not None:
        try:
            _show_window_cb()
        except Exception:
            pass
    return {"ok": True}


def _notify(title: str, message: str) -> None:
    if _notify_cb is None:
        return
    try:
        _notify_cb(title, message)
    except Exception:
        pass


_STATIC_DIR = Path(__file__).resolve().parent / "static"
_INDEX_FILE = _STATIC_DIR / "index.html"

# ─── Jobs de descarga (en memoria) ─────────────────────────────────────

_jobs: dict[str, dict] = {}
_job_procs: dict[str, subprocess.Popen] = {}
_cancelled_jobs: set[str] = set()
_jobs_lock = threading.Lock()
_ARIA2_MAX_SECONDS = 300

_update_state: dict = {"running": False, "message": "", "count": 0, "error": None}
_update_lock = threading.Lock()


def _ensure_db_schema() -> None:
    """Crea la tabla books y books_fts solo si la base no existe o está vacía."""
    if DB_PATH.exists() and DB_PATH.stat().st_size > 0:
        return
    conn = db.connect()
    try:
        conn.executescript(db.SCHEMA)
        try:
            conn.executescript(db.FTS_SCHEMA)
        except Exception:
            pass
        conn.commit()
    finally:
        conn.close()


_ensure_db_schema()


def _ensure_extra_tables() -> None:
    """Crea tablas auxiliares de favoritos e historial persistente de descargas."""
    conn = db.connect()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS favorites (
                source TEXT NOT NULL,
                source_id TEXT NOT NULL,
                title TEXT,
                author TEXT,
                year TEXT,
                language TEXT,
                extension TEXT,
                cover_url TEXT,
                rating TEXT,
                genres TEXT,
                pages TEXT,
                collection TEXT,
                volume TEXT,
                synopsis TEXT,
                added_at REAL,
                PRIMARY KEY (source, source_id)
            );
            CREATE TABLE IF NOT EXISTS download_history (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                source_id TEXT NOT NULL,
                title TEXT,
                author TEXT,
                extension TEXT,
                status TEXT,
                output_path TEXT,
                error TEXT,
                finished_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_dl_hist_book
                ON download_history(source, source_id);
            """
        )
        conn.commit()
    finally:
        conn.close()


_ensure_extra_tables()


def _record_download_history(
    job_id: str,
    info: dict,
    status: str,
    output_path: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    try:
        conn = db.connect()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO download_history
                   (id, source, source_id, title, author, extension, status, output_path, error, finished_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    job_id,
                    str(info.get("source") or ""),
                    str(info.get("source_id") or ""),
                    str(info.get("title") or ""),
                    str(info.get("author") or ""),
                    str(info.get("extension") or ""),
                    status,
                    output_path,
                    error,
                    time.time(),
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def _new_job(info: dict) -> str:
    job_id = uuid.uuid4().hex[:12]
    with _jobs_lock:
        _jobs[job_id] = {
            "id": job_id,
            "status": "queued",
            "title": info.get("title", ""),
            "author": info.get("author", ""),
            "source": info.get("source", ""),
            "source_id": info.get("source_id", ""),
            "output_path": None,
            "error": None,
            "progress": 0,
            "speed": "",
            "eta": "",
            "status_text": "",
            "output_dir": info.get("output_dir", ""),
            "started_at": time.time(),
            "finished_at": None,
        }
    return job_id


def _update_job(job_id: str, **kw):
    with _jobs_lock:
        if job_id in _jobs:
            _jobs[job_id].update(kw)


def _get_job(job_id: str) -> Optional[dict]:
    with _jobs_lock:
        return _jobs.get(job_id)


def _is_cancelled(job_id: str) -> bool:
    with _jobs_lock:
        return job_id in _cancelled_jobs


# ─── Utilidades de nombre de archivo y rutas ───────────────────────────


def _clean_filename_part(text: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", (text or "")).strip(" .")
    s = re.sub(r"\s+", " ", s)
    return s


def _flip_author_name(author: str) -> str:
    a = re.sub(r"\s*\[[^\]]*\]", "", (author or "")).strip()
    if "," in a:
        parts = [p.strip() for p in a.split(",", 1)]
        if len(parts) == 2 and parts[0] and parts[1]:
            if len(parts[0].split()) >= 2 and len(parts[1].split()) >= 2:
                return f"{parts[0]} y {parts[1]}"
            return f"{parts[1]} {parts[0]}"
    return a


def _format_book_filename(title: str, author: str, extension: str) -> str:
    t = _clean_filename_part(title) or "libro"
    a = _clean_filename_part(_flip_author_name(author))
    ext = (extension or "epub").lstrip(".").lower() or "epub"
    base = f"{t} - {a}" if a else t
    # Límite prudente para evitar MAX_PATH en Windows
    if len(base) > 150:
        base = base[:150].rstrip(" .-")
    return f"{base}.{ext}"


def _unique_dest(out_dir: Path, filename: str) -> Path:
    dest = out_dir / filename
    if not dest.exists():
        return dest
    stem, suffix = dest.stem, dest.suffix
    i = 1
    while True:
        candidate = out_dir / f"{stem} ({i}){suffix}"
        if not candidate.exists():
            return candidate
        i += 1


# ─── Búsqueda (insensible a tildes) ────────────────────────────────────

_LANG_MAP = {
    "es": "es",
    "ca": "ca",
    "en": "en",
    "fr": "fr",
    "de": "de",
    "it": "it",
    "todos": None,
}

_SEARCH_ORDER_SQL = {
    "relevance": "bm25(books_fts), b.rating DESC NULLS LAST",
    "rating": "b.rating DESC NULLS LAST, bm25(books_fts)",
    "year_desc": "b.year DESC NULLS LAST, bm25(books_fts)",
    "year_asc": "b.year ASC NULLS LAST, bm25(books_fts)",
    "title": "b.title COLLATE NOCASE ASC",
    "author": "b.author COLLATE NOCASE ASC, b.title COLLATE NOCASE ASC",
}

_SEARCH_ORDER_LIKE_SQL = {
    "relevance": "rating DESC NULLS LAST",
    "rating": "rating DESC NULLS LAST",
    "year_desc": "year DESC NULLS LAST",
    "year_asc": "year ASC NULLS LAST",
    "title": "title COLLATE NOCASE ASC",
    "author": "author COLLATE NOCASE ASC, title COLLATE NOCASE ASC",
}


def _search_local(
    q: str,
    lang: Optional[str],
    limit: int,
    ext: Optional[str] = None,
    content: Optional[str] = None,
    access: str = "all",
    sort: str = "relevance",
    author: Optional[str] = None,
) -> list[dict]:
    if access == "direct":
        return []
    q_clean = (q or "").strip()
    author_clean = (author or "").strip()
    if not q_clean and not author_clean:
        return []
    conn = db.connect()
    try:
        fts_parts: list[str] = []
        if q_clean:
            q_fts = db.fts_query(q_clean)
            if q_fts:
                fts_parts.append(f"({q_fts})" if author_clean else q_fts)
        if author_clean:
            a_terms = [
                t.replace('"', "") for t in author_clean.split() if t.replace('"', "")
            ]
            if a_terms:
                a_fts = " ".join(f'author:"{t}"*' for t in a_terms)
                fts_parts.append(f"({a_fts})" if q_clean else a_fts)
        fts_q = " ".join(fts_parts) if fts_parts else None
        if fts_q:
            where = ["books_fts MATCH ?"]
            params: list = [fts_q]
            if lang:
                where.append("b.language = ?")
                params.append(lang)
            if ext and ext != "all":
                where.append("LOWER(b.extension) = ?")
                params.append(ext.lower())
            if content:
                where.append("b.genres LIKE ?")
                params.append(f"%{content}%")
            if access == "magnet":
                where.append("b.magnet IS NOT NULL AND b.magnet != ''")

            order_sql = _SEARCH_ORDER_SQL.get(sort, _SEARCH_ORDER_SQL["relevance"])
            params.append(limit)
            try:
                rows = conn.execute(
                    f"""SELECT b.*
                        FROM books b
                        JOIN books_fts ON b.id = books_fts.rowid
                        WHERE {" AND ".join(where)}
                        ORDER BY {order_sql}
                        LIMIT ?""",
                    params,
                ).fetchall()
                return [dict(r) for r in rows]
            except Exception:
                pass

        # Fallback rápido con LIKE nativo (sin UDF por fila)
        where = []
        params = []
        if q_clean:
            pat = f"%{q_clean}%"
            where.append(
                "(title LIKE ? OR author LIKE ? OR genres LIKE ? OR synopsis LIKE ?)"
            )
            params.extend([pat, pat, pat, pat])
        if author_clean:
            where.append("author LIKE ?")
            params.append(f"%{author_clean}%")
        if lang:
            where.append("language = ?")
            params.append(lang)
        if ext and ext != "all":
            where.append("LOWER(extension) = ?")
            params.append(ext.lower())
        if content:
            where.append("genres LIKE ?")
            params.append(f"%{content}%")
        if access == "magnet":
            where.append("magnet IS NOT NULL AND magnet != ''")
        order_sql = _SEARCH_ORDER_LIKE_SQL.get(
            sort, _SEARCH_ORDER_LIKE_SQL["relevance"]
        )
        params.append(limit)
        rows = conn.execute(
            f"""SELECT * FROM books
                WHERE {" AND ".join(where)}
                ORDER BY {order_sql}
                LIMIT ?""",
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _search_libgen(
    q: str,
    lang: Optional[str],
    limit: int,
    ext: Optional[str] = None,
    access: str = "all",
    sort: str = "relevance",
) -> list[dict]:
    if access == "magnet":
        return []
    from .sources import libgen

    lg = libgen.LibgenClient()
    books = lg.search(q, limit=limit, lang=lang)
    items = [
        {
            "source": "libgen",
            "source_id": b.source_id,
            "title": b.title,
            "author": b.author,
            "year": b.year,
            "language": b.language,
            "extension": b.extension,
            "download_hash": b.source_id,
            "cover_url": b.cover_url,
        }
        for b in books
    ]
    if ext and ext != "all":
        items = [b for b in items if (b.get("extension") or "").lower() == ext.lower()]
    if sort == "year_desc":
        items.sort(
            key=lambda b: (b.get("year") is not None, b.get("year") or 0), reverse=True
        )
    elif sort == "year_asc":
        items.sort(key=lambda b: (b.get("year") is None, b.get("year") or 9999))
    elif sort == "title":
        items.sort(key=lambda b: (b.get("title") or "").lower())
    elif sort == "author":
        items.sort(key=lambda b: (b.get("author") or "").lower())
    return items


@app.get("/api/search")
def api_search(
    q: str = Query(""),
    author: Optional[str] = Query(None),
    lang: str = Query("es"),
    sources: str = Query("local,libgen"),
    limit: int = Query(25, ge=1, le=100),
    ext: Optional[str] = Query(None),
    content: Optional[str] = Query(None),
    access: str = Query("all"),
    sort: str = Query("relevance"),
):
    q_clean = (q or "").strip()
    author_clean = (author or "").strip()
    if not q_clean and not author_clean:
        raise HTTPException(400, "Indica un término de búsqueda o un autor")

    lang_code = _LANG_MAP.get(lang, lang if len(lang) == 2 else None)
    wanted = {s.strip().lower() for s in sources.split(",") if s.strip()}
    results: dict[str, list] = {"local": [], "libgen": []}
    libgen_q = f"{q_clean} {author_clean}".strip()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = {}
        if "local" in wanted:
            futs["local"] = pool.submit(
                _search_local,
                q_clean,
                lang_code,
                limit,
                ext,
                content,
                access,
                sort,
                author_clean or None,
            )
        if "libgen" in wanted and not content:
            futs["libgen"] = pool.submit(
                _search_libgen, libgen_q, lang_code, limit, ext, access, sort
            )
        for key, fut in futs.items():
            try:
                results[key] = fut.result(timeout=25)
            except Exception as e:
                msg = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
                results[key] = [{"error": msg}]

    return {
        "local": results["local"],
        "libgen": results["libgen"],
    }


# ─── Catálogo, Novedades, Géneros y Detalles ───────────────────────────


@app.get("/api/random")
def api_random(
    lang: Optional[str] = Query("es"),
    genero: Optional[str] = Query(None),
    min_rating: Optional[float] = Query(None),
):
    """Devuelve un libro aleatorio del catálogo local (con filtros opcionales)."""
    conn = db.connect()
    try:
        cols = """source, source_id, title, author, year, language, extension,
                  magnet, cover_url, rating, genres, pages, collection, volume,
                  synopsis"""

        def _pick(use_lang: bool, use_genre: bool, use_rating: bool):
            conds = ["source='epublibre'"]
            params: list = []
            if use_lang and lang:
                conds.append("language=?")
                params.append(lang)
            if use_genre and genero:
                conds.append("genres LIKE ?")
                params.append(f"%{genero}%")
            if use_rating and min_rating is not None and min_rating > 0:
                conds.append("CAST(REPLACE(rating, ',', '.') AS REAL) >= ?")
                params.append(float(min_rating))
            where = " AND ".join(conds)
            return conn.execute(
                f"SELECT {cols} FROM books WHERE {where} ORDER BY RANDOM() LIMIT 1",
                params,
            ).fetchone()

        row = (
            _pick(True, True, True)
            or _pick(True, True, False)
            or _pick(True, False, True)
            or _pick(True, False, False)
            or _pick(False, False, False)
        )
        if not row:
            raise HTTPException(404, "No hay libros en el catálogo local")
        return dict(row)
    finally:
        conn.close()


@app.get("/api/collection")
def api_collection(
    name: str = Query(..., min_length=1),
    source: str = Query("epublibre"),
):
    """Devuelve todos los libros de una saga/colección ordenados por volumen."""
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT source, source_id, title, author, year, language, extension,
                      magnet, cover_url, rating, genres, pages, collection, volume,
                      SUBSTR(synopsis, 1, 260) AS synopsis
               FROM books
               WHERE source=? AND collection=?
               ORDER BY
                 CASE WHEN TRIM(COALESCE(volume, '')) = '' THEN 1 ELSE 0 END,
                 CAST(REPLACE(TRIM(COALESCE(volume, '0')), ',', '.') AS REAL) ASC,
                 title ASC""",
            (source, name.strip()),
        ).fetchall()
        return {"name": name.strip(), "libros": [dict(r) for r in rows]}
    finally:
        conn.close()


class FavoriteRequest(BaseModel):
    source: str = "epublibre"
    source_id: str
    title: str = ""
    author: str = ""
    year: Optional[str] = ""
    language: Optional[str] = ""
    extension: Optional[str] = "epub"
    cover_url: Optional[str] = ""
    rating: Optional[str] = ""
    genres: Optional[str] = ""
    pages: Optional[str] = ""
    collection: Optional[str] = ""
    volume: Optional[str] = ""
    synopsis: Optional[str] = ""


@app.get("/api/favorites")
def api_get_favorites():
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT source, source_id, title, author, year, language, extension,
                      cover_url, rating, genres, pages, collection, volume, synopsis, added_at
               FROM favorites
               ORDER BY added_at DESC"""
        ).fetchall()
        items = [dict(r) for r in rows]
        keys = [f"{r['source']}:{r['source_id']}" for r in items]
        return {"libros": items, "keys": keys}
    finally:
        conn.close()


@app.post("/api/favorites")
def api_add_favorite(req: FavoriteRequest):
    conn = db.connect()
    try:
        conn.execute(
            """INSERT OR REPLACE INTO favorites
               (source, source_id, title, author, year, language, extension,
                cover_url, rating, genres, pages, collection, volume, synopsis, added_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                req.source,
                str(req.source_id),
                req.title or "",
                req.author or "",
                str(req.year or ""),
                str(req.language or ""),
                str(req.extension or "epub"),
                str(req.cover_url or ""),
                str(req.rating or ""),
                str(req.genres or ""),
                str(req.pages or ""),
                str(req.collection or ""),
                str(req.volume or ""),
                str(req.synopsis or ""),
                time.time(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "key": f"{req.source}:{req.source_id}"}


@app.delete("/api/favorites/{source}/{source_id}")
def api_remove_favorite(source: str, source_id: str):
    conn = db.connect()
    try:
        conn.execute(
            "DELETE FROM favorites WHERE source=? AND source_id=?",
            (source, source_id),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "key": f"{source}:{source_id}"}


@app.get("/api/novedades")
def api_novedades(
    pagina: int = Query(1, ge=1),
    por_pagina: int = Query(50, ge=1, le=200),
    lang: Optional[str] = Query(None),
    genero: Optional[str] = Query(None),
):
    """Libros más recientes (ordenados por source_id DESC)."""
    conn = db.connect()
    try:
        offset = (pagina - 1) * por_pagina
        condiciones = ["source='epublibre'"]
        params: list = []

        if lang:
            condiciones.append("language=?")
            params.append(lang)
        if genero:
            condiciones.append("genres LIKE ?")
            params.append(f"%{genero}%")

        where_clause = " AND ".join(condiciones)
        total = conn.execute(
            f"SELECT COUNT(*) FROM books WHERE {where_clause}",
            params,
        ).fetchone()[0]

        rows = conn.execute(
            f"""SELECT source_id, title, author, year, language, extension,
                       magnet, cover_url, rating, genres, pages, collection, volume,
                       SUBSTR(synopsis, 1, 260) AS synopsis
                FROM books
                WHERE {where_clause}
                ORDER BY CAST(source_id AS INTEGER) DESC
                LIMIT ? OFFSET ?""",
            params + [por_pagina, offset],
        ).fetchall()

        return {
            "libros": [dict(r) for r in rows],
            "total": total,
            "pagina": pagina,
            "por_pagina": por_pagina,
            "total_paginas": (total + por_pagina - 1) // por_pagina,
        }
    finally:
        conn.close()


@app.get("/api/generos")
def api_generos():
    """Devuelve todos los géneros únicos de EpubLibre con su conteo."""
    conn = db.connect()
    try:
        counts: dict[str, int] = {}
        for (g_str,) in conn.execute(
            "SELECT genres FROM books WHERE source='epublibre' AND genres IS NOT NULL AND genres != ''"
        ):
            for g in g_str.split(","):
                g = g.strip()
                if g:
                    counts[g] = counts.get(g, 0) + 1
        generos = [
            {"nombre": nombre, "total": total}
            for nombre, total in sorted(counts.items(), key=lambda x: x[0].lower())
        ]
        return {"generos": generos}
    finally:
        conn.close()


@app.get("/api/catalogo")
def api_catalogo(
    pagina: int = Query(1, ge=1),
    por_pagina: int = Query(50, ge=1, le=200),
    buscar: Optional[str] = Query(None),
    autor: Optional[str] = Query(None),
    genero: Optional[str] = Query(None),
    idioma: Optional[str] = Query(None),
    ordenar: str = Query("titulo", enum=["titulo", "autor", "year", "rating"]),
    orden: str = Query("asc", enum=["asc", "desc"]),
):
    """Catálogo completo con filtros y paginación."""
    conn = db.connect()
    try:
        offset = (pagina - 1) * por_pagina
        condiciones = ["source='epublibre'"]
        params: list = []

        if buscar:
            condiciones.append(
                "(normalize(title) LIKE ? OR normalize(author) LIKE ? OR normalize(genres) LIKE ?)"
            )
            patron = f"%{db.normalize_text(buscar)}%"
            params.extend([patron, patron, patron])
        if autor:
            condiciones.append("normalize(author) LIKE ?")
            params.append(f"%{db.normalize_text(autor)}%")
        if genero:
            condiciones.append("genres LIKE ?")
            params.append(f"%{genero}%")
        if idioma:
            condiciones.append("language=?")
            params.append(idioma)

        where_clause = " AND ".join(condiciones)
        orden_map = {
            "titulo": "title",
            "autor": "author",
            "year": "year",
            "rating": "rating",
        }
        orden_columna = orden_map.get(ordenar, "title")
        orden_direccion = "ASC" if orden == "asc" else "DESC"

        total = conn.execute(
            f"SELECT COUNT(*) FROM books WHERE {where_clause}", params
        ).fetchone()[0]

        rows = conn.execute(
            f"""SELECT source_id, title, author, year, language, extension,
                       magnet, cover_url, rating, genres, pages, collection, volume
                FROM books
                WHERE {where_clause}
                ORDER BY {orden_columna} {orden_direccion}
                LIMIT ? OFFSET ?""",
            params + [por_pagina, offset],
        ).fetchall()

        return {
            "libros": [dict(r) for r in rows],
            "total": total,
            "pagina": pagina,
            "por_pagina": por_pagina,
            "total_paginas": (total + por_pagina - 1) // por_pagina,
            "filtros": {
                "buscar": buscar,
                "autor": autor,
                "genero": genero,
                "idioma": idioma,
                "ordenar": ordenar,
                "orden": orden,
            },
        }
    finally:
        conn.close()


@app.get("/api/libro/{source}/{source_id}")
def api_libro_detalle(source: str, source_id: str):
    """Devuelve los detalles completos de un libro (incluida sinopsis)."""
    conn = db.connect()
    try:
        row = db.get_by_id(conn, source, source_id)
        if not row:
            raise HTTPException(404, "Libro no encontrado")
        return row
    finally:
        conn.close()


# ─── Descargas, selector de carpeta y abrir carpeta ────────────────────

_PREFS_FILE = CACHE_DIR / "prefs.json"
_ARIA2_PCT_RE = re.compile(r"\((\d{1,3})%\)")
_ARIA2_DL_RE = re.compile(r"\bDL:([^\s\]]+)")
_ARIA2_ETA_RE = re.compile(r"\bETA:([^\s\]]+)")
_ARIA2_CN_RE = re.compile(r"\bCN:(\d+)")
_ARIA2_SD_RE = re.compile(r"\bSD:(\d+)")


def _load_prefs() -> dict:
    try:
        return json.loads(_PREFS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_prefs(prefs: dict) -> None:
    try:
        _PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _PREFS_FILE.write_text(
            json.dumps(prefs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


def _find_aria2() -> Optional[str]:
    """Busca aria2c.exe junto al ejecutable (PyInstaller) y luego en PATH."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "aria2c.exe")
        candidates.append(exe_dir / "bin" / "aria2c.exe")
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "aria2c.exe")
    here = Path(__file__).resolve().parent
    candidates.append(here / "aria2c.exe")
    for c in candidates:
        if c.exists():
            return str(c)
    return shutil.which("aria2c")


def _open_folder_dialog(initial: str) -> str:
    """Abre el selector nativo de carpetas (seguro en modo normal y frozen)."""
    if getattr(sys, "frozen", False):
        res = subprocess.run(
            [sys.executable, "--pick-folder", initial],
            capture_output=True,
            text=True,
            timeout=180,
        )
    else:
        script = (
            "import sys, tkinter as tk\n"
            "from tkinter import filedialog\n"
            "root = tk.Tk()\n"
            "root.withdraw()\n"
            "root.attributes('-topmost', True)\n"
            "folder = filedialog.askdirectory(initialdir=sys.argv[1], title='Elegir carpeta de descarga')\n"
            "root.destroy()\n"
            "if folder:\n"
            "    print(folder, end='')\n"
        )
        res = subprocess.run(
            [sys.executable, "-c", script, initial],
            capture_output=True,
            text=True,
            timeout=180,
        )
    if res.returncode != 0:
        raise RuntimeError(f"Selector de carpetas falló: {res.stderr[:200]}")
    return res.stdout.strip()


class DownloadRequest(BaseModel):
    source: str
    source_id: str
    title: str = ""
    author: str = ""
    download_hash: str = ""
    magnet: str = ""
    extension: str = "epub"
    output_dir: Optional[str] = None


class OpenFolderRequest(BaseModel):
    path: str


@app.post("/api/pick-folder")
def api_pick_folder():
    """Abre el selector nativo de carpetas y guarda la última elegida."""
    prefs = _load_prefs()
    initial = (
        prefs.get("default_download_dir")
        or prefs.get("last_download_dir")
        or str(Path.home() / "Downloads")
    )
    if not Path(initial).exists():
        initial = str(Path.home())

    try:
        folder = _open_folder_dialog(initial)
    except Exception as e:
        raise HTTPException(500, f"No se pudo abrir el selector de carpetas: {e}")

    if not folder:
        return {"cancelled": True, "path": None}

    resolved = str(Path(folder).resolve())
    prefs["last_download_dir"] = resolved
    _save_prefs(prefs)
    return {"cancelled": False, "path": resolved}


def _open_folder_select_windows(target: Path) -> None:
    """Abre el Explorador de Windows seleccionando el archivo (soporta espacios y comas)."""
    import ctypes
    from ctypes import wintypes

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)

    shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.ILFree.restype = None
    shell32.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.DWORD,
    ]
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long

    co_hr = ole32.CoInitialize(None)
    try:
        pidl = shell32.ILCreateFromPathW(str(target))
        if not pidl:
            raise OSError(f"No se pudo resolver la ruta: {target}")
        try:
            hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
            if hr != 0:
                raise OSError(
                    f"SHOpenFolderAndSelectItems falló (HRESULT 0x{hr & 0xFFFFFFFF:08X})"
                )
        finally:
            shell32.ILFree(pidl)
    finally:
        if co_hr in (0, 1):
            ole32.CoUninitialize()


@app.post("/api/open-folder")
def api_open_folder(req: OpenFolderRequest):
    """Abre el explorador de Windows seleccionando el archivo descargado."""
    target = Path(req.path).resolve()
    if not target.exists():
        raise HTTPException(404, "El archivo no existe en disco")
    try:
        current_platform = platform.system()
        if current_platform == "Windows":
            try:
                _open_folder_select_windows(target)
            except Exception:
                subprocess.Popen(f'explorer.exe /select,"{target}"')
        elif current_platform == "Darwin":
            subprocess.Popen(["open", "-R", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target.parent)])
    except Exception as e:
        raise HTTPException(500, f"No se pudo abrir la carpeta: {e}")
    return {"ok": True}


@app.post("/api/download")
def api_download(req: DownloadRequest):
    out_dir = (req.output_dir or "").strip()
    if req.source == "epublibre":
        conn = db.connect()
        row = db.get_by_id(conn, "epublibre", req.source_id)
        conn.close()
        if not row:
            raise HTTPException(404, f"Libro no encontrado: {req.source_id}")
        if not row.get("magnet"):
            raise HTTPException(400, "Sin magnet link")
        info = {
            "source": "epublibre",
            "source_id": req.source_id,
            "title": row["title"],
            "author": row["author"],
            "extension": row.get("extension") or "epub",
            "magnet": row["magnet"],
            "output_dir": out_dir,
        }
    elif req.source == "libgen":
        info = {
            "source": "libgen",
            "source_id": req.source_id,
            "title": req.title,
            "author": req.author,
            "extension": req.extension or "epub",
            "download_hash": req.source_id,
            "output_dir": out_dir,
        }
    else:
        raise HTTPException(400, f"Fuente desconocida: {req.source}")

    job_id = _new_job(info)
    threading.Thread(target=_run_download, args=(job_id, info), daemon=True).start()
    return {"job_id": job_id, "book": info}


def _run_download(job_id: str, info: dict):
    try:
        if _is_cancelled(job_id):
            _update_job(
                job_id, status="cancelled", speed="", eta="", finished_at=time.time()
            )
            return
        _update_job(job_id, status="running", progress=0)
        prefs = _load_prefs()
        raw_dir = (info.get("output_dir") or "").strip() or (
            prefs.get("default_download_dir") or ""
        ).strip()
        out_dir = (
            Path(raw_dir).expanduser()
            if raw_dir
            else Path.home() / "Downloads" / "epub-search"
        )
        if prefs.get("organize_by_author"):
            author_folder = _clean_filename_part(
                _flip_author_name(info.get("author", ""))
            )
            if author_folder:
                out_dir = out_dir / author_folder
        out_dir.mkdir(parents=True, exist_ok=True)

        if info["source"] == "epublibre":
            path = _dl_epublibre(job_id, info, out_dir)
        elif info["source"] == "libgen":
            path = _dl_libgen(job_id, info, out_dir)
        else:
            raise RuntimeError(f"Fuente no soportada: {info['source']}")

        if _is_cancelled(job_id):
            _update_job(
                job_id, status="cancelled", speed="", eta="", finished_at=time.time()
            )
            return

        _update_job(
            job_id,
            status="done",
            progress=100,
            speed="",
            eta="",
            output_path=str(path),
            finished_at=time.time(),
        )
        _record_download_history(job_id, info, "done", output_path=str(path))
        _notify("Descarga completada", f"{path.name}")
    except Exception as e:
        if _is_cancelled(job_id):
            _update_job(
                job_id,
                status="cancelled",
                error=None,
                speed="",
                eta="",
                finished_at=time.time(),
            )
        else:
            err_text = str(e) or type(e).__name__
            _update_job(
                job_id,
                status="error",
                error=err_text,
                speed="",
                eta="",
                finished_at=time.time(),
            )
            _record_download_history(job_id, info, "error", error=err_text)
            _notify("Error de descarga", f"{info.get('title', 'Libro')}: {err_text}")
    finally:
        with _jobs_lock:
            _job_procs.pop(job_id, None)


_PUBLIC_BT_TRACKERS = ",".join(
    [
        "udp://tracker.opentrackr.org:1337/announce",
        "udp://open.stealth.si:80/announce",
        "udp://tracker.torrent.eu.org:451/announce",
        "udp://tracker.openbittorrent.com:6969/announce",
        "udp://exodus.desync.com:6969/announce",
        "udp://tracker.tiny-vps.com:6969/announce",
        "udp://explodie.org:6969/announce",
        "http://tracker.opentrackr.org:1337/announce",
    ]
)


def _dl_epublibre(job_id: str, info: dict, out_dir: Path) -> Path:
    aria2 = _find_aria2()
    if not aria2:
        raise RuntimeError(
            "aria2c no encontrado. Instálalo con: winget install aria2.aria2"
        )
    work_dir = out_dir / f".epub_dl_{job_id}"
    work_dir.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    dht_file = CACHE_DIR / "dht.dat"
    timed_out = False
    proc = subprocess.Popen(
        [
            aria2,
            "--dir",
            str(work_dir),
            "--seed-time=0",
            "--bt-stop-timeout=150",
            "--enable-dht=true",
            f"--dht-file-path={dht_file}",
            "--enable-peer-exchange=true",
            "--bt-enable-lpd=true",
            "--bt-max-peers=100",
            f"--bt-tracker={_PUBLIC_BT_TRACKERS}",
            "--summary-interval=1",
            "--console-log-level=notice",
            info["magnet"],
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    with _jobs_lock:
        _job_procs[job_id] = proc
        already_cancelled = job_id in _cancelled_jobs
    if already_cancelled:
        try:
            proc.terminate()
        except Exception:
            pass

    def _watchdog():
        nonlocal timed_out
        if proc.poll() is None:
            timed_out = True
            try:
                proc.kill()
            except Exception:
                pass

    timer = threading.Timer(_ARIA2_MAX_SECONDS, _watchdog)
    timer.daemon = True
    timer.start()

    tail: list[str] = []
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            tail.append(line)
            if len(tail) > 15:
                tail.pop(0)
            m_pct = _ARIA2_PCT_RE.search(line)
            if m_pct and not _is_cancelled(job_id):
                pct = min(100, max(0, int(m_pct.group(1))))
                m_dl = _ARIA2_DL_RE.search(line)
                m_eta = _ARIA2_ETA_RE.search(line)
                _update_job(
                    job_id,
                    progress=pct,
                    speed=m_dl.group(1) if m_dl else "",
                    eta=m_eta.group(1) if m_eta else "",
                    status_text="",
                )
            elif not _is_cancelled(job_id):
                m_cn = _ARIA2_CN_RE.search(line)
                m_sd = _ARIA2_SD_RE.search(line)
                if m_cn or m_sd:
                    cn = m_cn.group(1) if m_cn else "0"
                    sd = m_sd.group(1) if m_sd else "0"
                    txt = (
                        f"Sin seeds aún (CN:{cn} · SD:0)"
                        if sd == "0"
                        else f"Conectando… (CN:{cn} · SD:{sd})"
                    )
                    _update_job(job_id, status_text=txt)
        returncode = proc.wait()
        if _is_cancelled(job_id):
            raise RuntimeError("Cancelada por el usuario")
        if timed_out:
            raise RuntimeError(f"Tiempo de espera agotado ({_ARIA2_MAX_SECONDS}s)")
        if returncode != 0:
            err_msg = " | ".join(tail[-3:]) if tail else f"código {returncode}"
            raise RuntimeError(f"aria2c falló: {err_msg[:220]}")

        candidates = sorted(
            [p for p in work_dir.glob("*.epub") if p.is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not candidates:
            candidates = sorted(
                [p for p in work_dir.iterdir() if p.is_file() and p.suffix != ".aria2"],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        if not candidates:
            raise RuntimeError("aria2c terminó pero no se encontró archivo")

        ext = candidates[0].suffix.lstrip(".") or info.get("extension") or "epub"
        clean_name = _format_book_filename(
            info.get("title", ""), info.get("author", ""), ext
        )
        dest = _unique_dest(out_dir, clean_name)
        shutil.move(str(candidates[0]), str(dest))
        return dest
    finally:
        timer.cancel()
        with _jobs_lock:
            _job_procs.pop(job_id, None)
        shutil.rmtree(work_dir, ignore_errors=True)


def _dl_libgen(job_id: str, info: dict, out_dir: Path) -> Path:
    from .sources import libgen

    lg = libgen.LibgenClient()
    work_dir = out_dir / f".epub_dl_{job_id}"
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        raw_path = lg.download(
            info["download_hash"],
            work_dir,
            title_hint=info.get("title", ""),
            progress_cb=lambda pct, speed, eta: _update_job(
                job_id, progress=pct, speed=speed, eta=eta
            ),
            is_cancelled=lambda: _is_cancelled(job_id),
        )
        ext = raw_path.suffix.lstrip(".") or info.get("extension") or "epub"
        clean_name = _format_book_filename(
            info.get("title", ""), info.get("author", ""), ext
        )
        dest = _unique_dest(out_dir, clean_name)
        shutil.move(str(raw_path), str(dest))
        return dest
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


@app.post("/api/download/{job_id}/cancel")
def api_download_cancel(job_id: str):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Job no encontrado")
        if job["status"] in ("done", "error", "cancelled"):
            return job
        _cancelled_jobs.add(job_id)
        job.update(status="cancelled", speed="", eta="", finished_at=time.time())
        proc = _job_procs.get(job_id)
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        except Exception:
            pass
    return _get_job(job_id)


@app.get("/api/download/{job_id}")
def api_download_status(job_id: str):
    job = _get_job(job_id)
    if not job:
        raise HTTPException(404, "Job no encontrado")
    return job


@app.get("/api/downloads/keys")
def api_downloads_keys():
    """Claves 'source:source_id' de todos los libros ya descargados."""
    keys: set[str] = set()
    with _jobs_lock:
        for job in _jobs.values():
            if job.get("status") == "done" and job.get("source_id"):
                keys.add(f"{job.get('source')}:{job.get('source_id')}")
    try:
        conn = db.connect()
        try:
            for src, sid in conn.execute(
                "SELECT source, source_id FROM download_history WHERE status='done'"
            ):
                keys.add(f"{src}:{sid}")
        finally:
            conn.close()
    except Exception:
        pass
    return {"keys": sorted(keys)}


@app.get("/api/downloads")
def api_downloads():
    with _jobs_lock:
        active = list(_jobs.values())
    active_ids = {j.get("id") for j in active}
    persisted: list[dict] = []
    try:
        conn = db.connect()
        try:
            rows = conn.execute(
                """SELECT id, source, source_id, title, author, extension,
                          status, output_path, error, finished_at
                   FROM download_history
                   ORDER BY finished_at DESC
                   LIMIT 200"""
            ).fetchall()
            for r in rows:
                d = dict(r)
                if d.get("id") not in active_ids:
                    d["progress"] = 100 if d.get("status") == "done" else 0
                    d["speed"] = ""
                    d["eta"] = ""
                    persisted.append(d)
        finally:
            conn.close()
    except Exception:
        pass
    return active + persisted


@app.post("/api/downloads/clear")
def api_downloads_clear(scope: str = Query("all")):
    """Elimina descargas completadas, con error o todas (memoria e historial)."""
    s = (scope or "all").strip().lower()
    if s == "done":
        statuses = ("done",)
    elif s == "error":
        statuses = ("error", "cancelled")
    else:
        statuses = ("done", "error", "cancelled")
    with _jobs_lock:
        to_remove = [
            jid for jid, job in _jobs.items() if job.get("status") in statuses
        ]
        for jid in to_remove:
            _jobs.pop(jid, None)
            _cancelled_jobs.discard(jid)
        remaining = list(_jobs.values())
    try:
        conn = db.connect()
        try:
            placeholders = ",".join("?" for _ in statuses)
            cur = conn.execute(
                f"DELETE FROM download_history WHERE status IN ({placeholders})",
                statuses,
            )
            removed_db = cur.rowcount or 0
            conn.commit()
        finally:
            conn.close()
    except Exception:
        removed_db = 0
    return {"removed": len(to_remove) + removed_db, "jobs": remaining}


class DownloadSettingsRequest(BaseModel):
    default_download_dir: Optional[str] = None
    organize_by_author: Optional[bool] = None


@app.get("/api/settings/download")
def api_get_download_settings():
    with _prefs_lock:
        prefs = _load_prefs()
    return {
        "default_download_dir": prefs.get("default_download_dir") or "",
        "organize_by_author": bool(prefs.get("organize_by_author")),
    }


@app.post("/api/settings/download")
def api_set_download_settings(req: DownloadSettingsRequest):
    with _prefs_lock:
        prefs = _load_prefs()
        if req.default_download_dir is not None:
            val = req.default_download_dir.strip()
            if val:
                prefs["default_download_dir"] = val
            else:
                prefs.pop("default_download_dir", None)
        if req.organize_by_author is not None:
            prefs["organize_by_author"] = bool(req.organize_by_author)
        _save_prefs(prefs)
    return {
        "default_download_dir": prefs.get("default_download_dir") or "",
        "organize_by_author": bool(prefs.get("organize_by_author")),
    }


# ─── Actualización de catálogo y versión ───────────────────────────────


def _run_catalog_update(force: bool = False):
    from . import config_remota
    from .sources import epub_libre

    default_zip_url = "https://www.dropbox.com/s/a9r4p7oyaftaz1b/csv_full_imgs.zip?dl=1"
    default_csv_name = "csv_full_imgs.csv"
    try:
        with _update_lock:
            _update_state.update(
                running=True,
                message="Consultando catálogo remoto…",
                error=None,
                count=0,
            )

        config_remota.cargar(forzar=force)
        zip_url = config_remota.url("zip_url", default_zip_url)
        csv_name = config_remota.nombre_archivo("csv_nombre", default_csv_name)

        meta_path = CACHE_DIR / "updater_meta.json"
        meta = (
            json.loads(meta_path.read_text(encoding="utf-8"))
            if meta_path.exists()
            else {}
        )
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/126.0.0.0 Safari/537.36"
            )
        }
        if meta.get("etag") and not force:
            headers["If-None-Match"] = meta["etag"]

        with _update_lock:
            _update_state["message"] = "Descargando catálogo de EpubLibre…"
        resp = httpx.get(zip_url, headers=headers, follow_redirects=True, timeout=180.0)
        if resp.status_code == 304:
            with _update_lock:
                _update_state.update(
                    running=False,
                    message="El catálogo ya está al día (sin cambios).",
                    count=0,
                )
            return
        resp.raise_for_status()

        md5_actual = hashlib.md5(resp.content).hexdigest()
        if md5_actual == meta.get("md5") and not force:
            with _update_lock:
                _update_state.update(
                    running=False,
                    message="El catálogo ya está al día (mismo MD5).",
                    count=0,
                )
            return

        with _update_lock:
            _update_state["message"] = "Descomprimiendo CSV…"
        with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
            candidatos = [n for n in z.namelist() if n.lower().endswith(".csv")]
            if not candidatos:
                raise RuntimeError("El ZIP no contiene ningún CSV")
            miembro = csv_name if csv_name in candidatos else candidatos[0]
            csv_bytes = z.read(miembro)

        tmp = CACHE_DIR / "catalogo_actualizado.csv"
        tmp.write_bytes(csv_bytes)

        with _update_lock:
            _update_state["message"] = "Procesando libros…"
        books = epub_libre.fetch_books(
            csv_path=tmp,
            limit=0,
            only_spanish=False,
            only_available=False,
        )

        with _update_lock:
            _update_state["message"] = f"Indexando {len(books):,} libros…"
        conn = db.connect()
        try:
            for b in books:
                db.upsert_book(conn, b)
            conn.commit()
            db.rebuild_fts(conn)
        finally:
            conn.close()

        meta["etag"] = resp.headers.get("ETag", "")
        meta["md5"] = md5_actual
        meta_path.write_text(json.dumps(meta), encoding="utf-8")

        with _update_lock:
            _update_state.update(
                running=False,
                message=f"✓ Actualizados {len(books):,} libros",
                count=len(books),
                error=None,
            )
    except Exception as e:
        with _update_lock:
            _update_state.update(running=False, message=f"Error: {e}", error=str(e))


@app.post("/api/update")
def api_update(force: bool = Query(False)):
    """Lanza la actualización del catálogo local en segundo plano."""
    with _update_lock:
        if _update_state["running"]:
            return dict(_update_state)
        _update_state.update(
            running=True, message="Iniciando actualización…", error=None, count=0
        )
    threading.Thread(target=_run_catalog_update, args=(force,), daemon=True).start()
    return dict(_update_state)


@app.get("/api/update/status")
def api_update_status():
    with _update_lock:
        return dict(_update_state)


def _version_tuple(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", v or "")]
    return tuple(nums) if nums else (0,)


@app.get("/api/version")
def api_version():
    """Devuelve la versión actual y comprueba actualizaciones (GitHub Releases o config_remota)."""
    latest = ""
    download_url = ""
    release_title = ""
    release_notes = ""
    if GITHUB_REPO:
        try:
            r = httpx.get(
                f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"epub-search/{APP_VERSION}",
                },
                timeout=6.0,
            )
            if r.status_code == 200:
                rel = r.json()
                latest = (rel.get("tag_name") or "").lstrip("vV").strip()
                release_title = (rel.get("name") or "").strip()
                release_notes = (rel.get("body") or "").strip()
                download_url = rel.get("html_url") or ""
                for asset in rel.get("assets") or []:
                    name = (asset.get("name") or "").lower()
                    if name.endswith(".exe"):
                        download_url = asset.get("browser_download_url") or download_url
                        break
        except Exception:
            pass
    if not latest:
        try:
            from . import config_remota

            config_remota.cargar(forzar=False)
            latest = config_remota.texto("ultima_version", maximo=30)
            download_url = config_remota.url("url_app", "")
        except Exception:
            pass
    update_available = bool(latest) and _version_tuple(latest) > _version_tuple(
        APP_VERSION
    )
    return {
        "current": APP_VERSION,
        "latest": latest or APP_VERSION,
        "update_available": update_available,
        "download_url": download_url,
        "release_title": release_title,
        "release_notes": release_notes,
    }


def _download_app_update(download_url: str, target_path: Path):
    try:
        with _app_update_lock:
            _app_update_state.update(
                running=True,
                progress=0,
                message="Conectando con GitHub Releases…",
                error=None,
                installer_path="",
                ready=False,
            )
        with httpx.Client(follow_redirects=True, timeout=180.0) as client:
            with client.stream(
                "GET",
                download_url,
                headers={"User-Agent": f"epub-search/{APP_VERSION}"},
            ) as r:
                r.raise_for_status()
                total = int(r.headers.get("content-length") or 0)
                received = 0
                last_report = 0.0
                with target_path.open("wb") as f:
                    for chunk in r.iter_bytes(chunk_size=131072):
                        f.write(chunk)
                        received += len(chunk)
                        now = time.monotonic()
                        if now - last_report >= 0.2 or (total and received >= total):
                            last_report = now
                            pct = (
                                min(100, int(received * 100 / total))
                                if total > 0
                                else 0
                            )
                            mb_done = received / (1024 * 1024)
                            mb_tot = total / (1024 * 1024) if total > 0 else 0
                            msg = (
                                f"Descargando actualización… {mb_done:.1f} / {mb_tot:.1f} MB"
                                if total > 0
                                else f"Descargando actualización… {mb_done:.1f} MB"
                            )
                            with _app_update_lock:
                                _app_update_state.update(progress=pct, message=msg)

        with _app_update_lock:
            _app_update_state.update(
                running=False,
                progress=100,
                message="Actualización descargada y lista para instalar.",
                installer_path=str(target_path),
                ready=True,
                error=None,
            )
    except Exception as e:
        try:
            target_path.unlink(missing_ok=True)
        except Exception:
            pass
        msg = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
        with _app_update_lock:
            _app_update_state.update(
                running=False,
                message=f"Error descargando actualización: {msg}",
                error=msg,
                ready=False,
            )


@app.post("/api/app/update")
def api_app_update_start():
    """Descarga el instalador de la última Release en segundo plano."""
    with _app_update_lock:
        if _app_update_state["running"]:
            return dict(_app_update_state)
    ver = api_version()
    if not ver.get("update_available") or not ver.get("download_url"):
        raise HTTPException(400, "No hay ninguna actualización disponible")
    import tempfile

    target = Path(tempfile.gettempdir()) / f"epub-search-Setup-{ver['latest']}.exe"
    threading.Thread(
        target=_download_app_update, args=(ver["download_url"], target), daemon=True
    ).start()
    return {
        "running": True,
        "progress": 0,
        "message": "Iniciando descarga…",
        "ready": False,
        "error": None,
    }


@app.get("/api/app/update/status")
def api_app_update_status():
    with _app_update_lock:
        return dict(_app_update_state)


@app.post("/api/app/update/install")
def api_app_update_install():
    """Ejecuta el instalador descargado y cierra la app actual para actualizar."""
    with _app_update_lock:
        installer = _app_update_state.get("installer_path") or ""
    p = Path(installer)
    if not installer or not p.exists():
        raise HTTPException(400, "El instalador aún no está descargado")

    def _launch_and_exit():
        time.sleep(0.5)
        try:
            subprocess.Popen(
                [
                    str(p),
                    "/SILENT",
                    "/CLOSEAPPLICATIONS",
                    "/FORCECLOSEAPPLICATIONS",
                    "/relaunch=1",
                ],
                close_fds=True,
            )
        except Exception:
            pass
        time.sleep(0.4)
        if _quit_cb is not None:
            try:
                _quit_cb()
            except Exception:
                pass

    threading.Thread(target=_launch_and_exit, daemon=True).start()
    return {"ok": True}


# ─── Stats ─────────────────────────────────────────────────────────────


@app.get("/api/stats")
def api_stats():
    conn = db.connect()
    try:
        by_source = db.stats(conn)
        total = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    finally:
        conn.close()
    last_updated = None
    try:
        if DB_PATH.exists() and total > 0:
            last_updated = DB_PATH.stat().st_mtime
    except OSError:
        pass
    return {"by_source": by_source, "total": total, "last_updated": last_updated}


# ─── Proxy de portadas con caché ───────────────────────────────────────

_COVERS_DIR = CACHE_DIR / "covers"
_COVERS_DIR.mkdir(parents=True, exist_ok=True)

_ALLOWED_COVER_HOSTS = {
    "imgur.com",
    "i.imgur.com",
    "images.epublibre.org",
    "i.postimg.cc",
    "postimg.cc",
    "imgz.co",
    "i.ibb.co",
    "ibb.co",
    "mediafire.com",
}

_cover_http = httpx.Client(
    timeout=15.0,
    follow_redirects=True,
    headers={
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/126.0.0.0 Safari/537.36"
        ),
    },
)


def _normalize_cover_url(url: str) -> Optional[str]:
    if not url:
        return None
    url = url.strip()
    parsed = urlparse(url)
    host = parsed.netloc.lower()

    if host == "imgur.com":
        path = parsed.path.strip("/")
        if not path or path.startswith("a/"):
            return None
        if "." not in path.rsplit("/", 1)[-1]:
            path += ".jpg"
        return urlunparse(("https", "i.imgur.com", "/" + path, "", "", ""))

    if host == "i.imgur.com":
        path = parsed.path
        if not path:
            return None
        if "." not in path.rsplit("/", 1)[-1]:
            path += ".jpg"
        return urlunparse(("https", "i.imgur.com", path, "", "", ""))

    return url


def _cover_cache_path(url: str) -> Path:
    h = hashlib.sha1(url.encode("utf-8")).hexdigest()
    return _COVERS_DIR / f"{h}.jpg"


def _cover_referer(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if "imgur" in host:
        return "https://imgur.com/"
    if "postimg" in host:
        return "https://postimg.cc/"
    if "ibb" in host:
        return "https://ibb.co/"
    if "epublibre" in host:
        return "https://www.epublibre.org/"
    return "https://www.google.com/"


@app.get("/api/cover")
def api_cover(url: str = Query(..., min_length=1)):
    original = url.strip()
    parsed = urlparse(original)
    host = parsed.netloc.lower()
    if host not in _ALLOWED_COVER_HOSTS:
        raise HTTPException(400, "Host de portada no permitido")

    normalized = _normalize_cover_url(original)
    if not normalized:
        raise HTTPException(404, "Portada no normalizable")

    cache = _cover_cache_path(normalized)
    if cache.exists():
        return Response(
            content=cache.read_bytes(),
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    try:
        r = _cover_http.get(
            normalized,
            headers={
                "Referer": _cover_referer(normalized),
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            },
        )
        r.raise_for_status()
        content = r.content
        ctype = r.headers.get("content-type", "image/jpeg")
        if not ctype.startswith("image/"):
            raise RuntimeError(f"no es imagen: {ctype}")
    except Exception as e:
        raise HTTPException(404, f"No se pudo descargar la portada: {e}")

    cache.write_bytes(content)
    return Response(
        content=content,
        media_type=ctype,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


# ─── Preferencias persistentes (tema claro/oscuro, etc.) ───────────────

_PREFS_FILE = CACHE_DIR / "preferences.json"
_prefs_lock = threading.Lock()


def _load_prefs() -> dict:
    try:
        if _PREFS_FILE.exists():
            data = json.loads(_PREFS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {"theme": "light"}


def _save_prefs(prefs: dict) -> None:
    try:
        _PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _PREFS_FILE.write_text(
            json.dumps(prefs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass


_ALLOWED_FONTS = {
    "system",
    "arial",
    "calibri",
    "verdana",
    "tahoma",
    "trebuchet",
    "georgia",
    "times",
    "garamond",
    "courier",
}
_ALLOWED_FONT_SIZES = {"compact", "normal", "large"}
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _normalize_prefs_response(prefs: dict) -> dict:
    accent = prefs.get("accent")
    if not (isinstance(accent, str) and _HEX_COLOR_RE.match(accent)):
        accent = ""
    font = prefs.get("font")
    if font not in _ALLOWED_FONTS:
        font = "system"
    font_size = prefs.get("font_size")
    if font_size not in _ALLOWED_FONT_SIZES:
        font_size = "normal"
    return {
        "theme": "dark" if prefs.get("theme") == "dark" else "light",
        "accent": accent.lower(),
        "font": font,
        "font_size": font_size,
    }


class PreferencesRequest(BaseModel):
    theme: Optional[str] = None
    accent: Optional[str] = None
    font: Optional[str] = None
    font_size: Optional[str] = None


@app.get("/api/preferences")
def api_get_preferences():
    with _prefs_lock:
        prefs = _load_prefs()
    return _normalize_prefs_response(prefs)


@app.post("/api/preferences")
def api_set_preferences(req: PreferencesRequest):
    with _prefs_lock:
        prefs = _load_prefs()
        if req.theme in ("light", "dark"):
            prefs["theme"] = req.theme
        if req.accent is not None:
            val = req.accent.strip()
            if val == "":
                prefs.pop("accent", None)
            elif _HEX_COLOR_RE.match(val):
                prefs["accent"] = val.lower()
        if req.font is not None and req.font in _ALLOWED_FONTS:
            prefs["font"] = req.font
        if req.font_size is not None and req.font_size in _ALLOWED_FONT_SIZES:
            prefs["font_size"] = req.font_size
        _save_prefs(prefs)
    return _normalize_prefs_response(prefs)


# ─── Frontend HTML ─────────────────────────────────────────────────────


@app.get("/", response_class=HTMLResponse)
def home():
    return _INDEX_FILE.read_text(encoding="utf-8")


@app.get("/novedades")
def redirect_novedades():
    return RedirectResponse(url="/?tab=novedades", status_code=307)


@app.get("/catalogo")
def redirect_catalogo():
    return RedirectResponse(url="/?tab=generos", status_code=307)
