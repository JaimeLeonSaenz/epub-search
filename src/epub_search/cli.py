import hashlib
import io
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Optional
import threading
import time
import httpx
import typer
from rich.panel import Panel
from rich.console import Console
from rich.prompt import Confirm
from rich.table import Table
from . import config_remota, db
from .config import CACHE_DIR
from .sources import epub_libre

app = typer.Typer(
    help="Buscador CLI personal de EPUB (EpubLibre + LibGen). "
    "Sin argumentos abre el menú interactivo."
)
console = Console()

DEFAULT_ZIP_URL = "https://www.dropbox.com/s/a9r4p7oyaftaz1b/csv_full_imgs.zip?dl=1"
DEFAULT_CSV_NAME = "csv_full_imgs.csv"

_LANG_MAP = {
    "esp": "es", "spanish": "es", "español": "es", "espanol": "es",
    "cat": "ca", "catalan": "ca", "catalán": "ca",
    "eng": "en", "english": "en", "inglés": "en", "ingles": "en",
    "fre": "fr", "french": "fr", "francés": "fr", "frances": "fr",
    "ger": "de", "german": "de", "alemán": "de", "aleman": "de",
    "gal": "gl", "galician": "gl", "gallego": "gl",
    "ita": "it", "italian": "it", "italiano": "it",
    "epo": "eo", "esperanto": "eo",
    "eus": "eu", "basque": "eu", "euskera": "eu", "vasco": "eu",
    "por": "pt", "portuguese": "pt", "portugués": "pt", "portugues": "pt",
    "swe": "sv", "swedish": "sv", "sueco": "sv",
    "chi": "zh", "chinese": "zh", "mandarín": "zh", "mandarin": "zh",
}

# ─── Preferencias de carpeta de descarga ───────────────────────────────
_PREFS_FILE = CACHE_DIR / "prefs.json"

def _load_prefs() -> dict:
    try:
        return json.loads(_PREFS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _save_prefs(prefs: dict) -> None:
    try:
        _PREFS_FILE.write_text(
            json.dumps(prefs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass

def _ask_output_dir() -> Path:
    prefs = _load_prefs()
    default = prefs.get("last_download_dir") or str(Path.cwd())
    raw = typer.prompt(
        "¿Dónde guardar la descarga?", default=default, show_default=True
    ).strip()
    path = Path(raw).expanduser()
    if not path.exists():
        if typer.confirm(f"La carpeta '{path}' no existe. ¿Crearla?", default=True):
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                console.print(f"[red]No se pudo crear: {e}[/red]")
                raise typer.Exit(1)
        else:
            console.print("[yellow]Descarga cancelada.[/yellow]")
            raise typer.Exit(1)
    prefs["last_download_dir"] = str(path.resolve())
    _save_prefs(prefs)
    return path.resolve()

# ─── Comandos ──────────────────────────────────────────────────────────

@app.callback(invoke_without_command=True)
def _default(ctx: typer.Context):
    """Sin subcomando → abre el menú interactivo."""
    if ctx.invoked_subcommand is None:
        _run_menu()
        raise typer.Exit(0)

@app.command()
def sync(
    csv_path: Path = typer.Option(Path("csv_full_imgs.csv"), "--csv", "-c"),
    limit: int = typer.Option(0, "--limit", "-n", help="Límite (0=todos)"),
    all_languages: bool = typer.Option(False, "--all-languages"),
    include_pending: bool = typer.Option(False, "--include-pending"),
):
    """Carga el catálogo de EpubLibre desde un CSV local."""
    console.print(f"[bold]Leyendo CSV:[/bold] {csv_path}")
    try:
        books = epub_libre.fetch_books(
            csv_path=csv_path,
            limit=limit,
            only_spanish=not all_languages,
            only_available=not include_pending,
        )
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)
    console.print(f"Encontrados [bold]{len(books)}[/bold] libros filtrados")
    conn = db.connect()
    for i, b in enumerate(books, 1):
        db.upsert_book(conn, b)
        if i % 1000 == 0:
            console.print(f"  … {i}")
    conn.commit()
    console.print("[bold]Reconstruyendo índice FTS…[/bold]")
    db.rebuild_fts(conn)
    conn.close()
    console.print(f"[green]✓ {len(books)} libros indexados[/green]")

@app.command()
def update(
    limit: int = typer.Option(0, "--limit", "-n"),
    force: bool = typer.Option(False, "--force", help="Ignorar cache/ETag/MD5"),
    all_languages: bool = typer.Option(False, "--all-languages"),
    include_pending: bool = typer.Option(False, "--include-pending"),
):
    """Descarga el catálogo actualizado (respeta config remota + ETag + MD5)."""
    config_remota.cargar(forzar=force)
    zip_url = config_remota.url("zip_url", DEFAULT_ZIP_URL)
    csv_name = config_remota.nombre_archivo("csv_nombre", DEFAULT_CSV_NAME)
    aviso_txt = config_remota.texto("aviso")
    if aviso_txt:
        console.print(f"[yellow]Aviso del desarrollador:[/yellow] {aviso_txt}")
    console.print(f"[dim]URL: {zip_url}[/dim]")
    meta_path = CACHE_DIR / "updater_meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    }
    if meta.get("etag") and not force:
        headers["If-None-Match"] = meta["etag"]
    try:
        resp = httpx.get(zip_url, headers=headers, follow_redirects=True, timeout=180.0)
    except Exception as e:
        console.print(f"[red]Error descargando: {e}[/red]")
        raise typer.Exit(1)
    if resp.status_code == 304:
        console.print("[green]✓ El catálogo no cambió (304)[/green]")
        return
    resp.raise_for_status()
    md5_actual = hashlib.md5(resp.content).hexdigest()
    if md5_actual == meta.get("md5") and not force:
        console.print("[green]✓ ZIP idéntico (mismo MD5). Sin cambios.[/green]")
        return
    try:
        with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
            candidatos = [n for n in z.namelist() if n.lower().endswith(".csv")]
            if not candidatos:
                console.print("[red]El ZIP no contiene ningún CSV[/red]")
                raise typer.Exit(1)
            miembro = csv_name if csv_name in candidatos else candidatos[0]
            csv_bytes = z.read(miembro)
    except Exception as e:
        console.print(f"[red]Error descomprimiendo: {e}[/red]")
        raise typer.Exit(1)
    tmp = CACHE_DIR / "catalogo_actualizado.csv"
    tmp.write_bytes(csv_bytes)
    books = epub_libre.fetch_books(
        csv_path=tmp,
        limit=limit,
        only_spanish=not all_languages,
        only_available=not include_pending,
    )
    console.print(f"Encontrados [bold]{len(books)}[/bold] libros filtrados")
    conn = db.connect()
    for i, b in enumerate(books, 1):
        db.upsert_book(conn, b)
        if i % 1000 == 0:
            console.print(f"  … {i}")
    conn.commit()
    db.rebuild_fts(conn)
    conn.close()
    meta["etag"] = resp.headers.get("ETag", "")
    meta["md5"] = md5_actual
    meta_path.write_text(json.dumps(meta))
    console.print(f"[green]✓ Actualizados {len(books)} libros[/green]")

@app.command()
def search(
    query: str,
    limit: int = typer.Option(20, "--limit", "-n"),
    libgen_flag: bool = typer.Option(
        False, "--libgen", "-g", help="LibGen (sin límite)"
    ),
    lang: Optional[str] = typer.Option(
        None, "--lang", "-l", help="Filtrar por idioma: es, ca, en, ..."
    ),
):
    """Busca en el catálogo local y en fuentes externas opcionales."""
    lang_code = None
    if lang:
        l = lang.strip().lower()
        lang_code = _LANG_MAP.get(l, l if len(l) == 2 else None)
        if not lang_code:
            console.print(f"[red]Código de idioma no reconocido: {lang}[/red]")
            raise typer.Exit(1)
    conn = db.connect()
    if lang_code:
        pattern = f"%{query}%"
        rows = conn.execute(
            """SELECT * FROM books
               WHERE (title LIKE ? OR author LIKE ? OR genres LIKE ? OR synopsis LIKE ?)
                 AND language = ?
               ORDER BY rating DESC NULLS LAST
               LIMIT ?""",
            (pattern, pattern, pattern, pattern, lang_code, limit),
        ).fetchall()
        results = [dict(r) for r in rows]
    else:
        results = db.search(conn, query, limit=limit)
    conn.close()
    header = "EpubLibre (local)"
    if lang_code:
        header += f" — idioma: {lang_code}"
    _print_results(results, header)
    if libgen_flag:
        console.print("\n[bold]Consultando LibGen…[/bold]")
        try:
            from .sources.libgen import LibgenClient
            lg = LibgenClient()
            console.print(f"[dim]Mirror: {lg.mirror}[/dim]")
            lbooks = lg.search(query, limit=limit, lang=lang_code)
            _print_libgen(lbooks)
        except Exception as e:
            console.print(f"[red]Error LibGen: {e}[/red]")

@app.command()
def download(
    book_id: str = typer.Argument(
        ..., help="epublibre:75552 | libgen:<md5>"
    ),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Carpeta destino"
    ),
):
    """Descarga un libro por su ID."""
    if ":" not in book_id:
        console.print(
            "[red]Formato: source:source_id (ej. epublibre:75552, libgen:<md5>)[/red]"
        )
        raise typer.Exit(1)
    source, sid = book_id.split(":", 1)
    if output is not None:
        out = output.expanduser()
        out.mkdir(parents=True, exist_ok=True)
    else:
        out = _ask_output_dir()
    console.print(f"[dim]Destino:[/dim] {out}")
    if source == "epublibre":
        conn = db.connect()
        row = db.get_by_id(conn, source, sid)
        conn.close()
        if not row:
            console.print("[red]Libro no encontrado en la base local[/red]")
            raise typer.Exit(1)
        if not row["magnet"]:
            console.print("[red]Sin magnet link[/red]")
            raise typer.Exit(1)
        _download_magnet(row["magnet"], out, row["title"])
    elif source == "libgen":
        from .sources.libgen import LibgenClient
        conn = db.connect()
        row = db.get_by_id(conn, source, sid)
        conn.close()
        title_hint = row["title"] if row else sid
        lg = LibgenClient()
        console.print(f"[dim]Mirror: {lg.mirror}[/dim]")
        try:
            fpath = lg.download(sid, out, title_hint=title_hint)
            console.print(f"[green]✓ Guardado en {fpath}[/green]")
        except Exception as e:
            console.print(f"[red]Error LibGen: {e}[/red]")
            raise typer.Exit(1)
    else:
        console.print(f"[red]Fuente desconocida: {source}[/red]")
        raise typer.Exit(1)

@app.command()
def stats():
    """Estadísticas de la base local."""
    conn = db.connect()
    s = db.stats(conn)
    conn.close()
    if not s:
        console.print("[dim]Base vacía. Ejecuta 'epub-search sync' primero.[/dim]")
        return
    table = Table(show_header=True, header_style="bold")
    table.add_column("Fuente")
    table.add_column("Libros", justify="right")
    for src, n in s.items():
        table.add_row(src, str(n))
    console.print(table)

# ─── Helpers ───────────────────────────────────────────────────────────

def _download_libgen_book(md5: str, out: Path, title: str):
    from .sources.libgen import LibgenClient
    lg = LibgenClient()
    console.print(f"[dim]Mirror: {lg.mirror}[/dim]")
    try:
        fpath = lg.download(md5, out, title_hint=title)
        console.print(f"[green]✓ Guardado en {fpath}[/green]")
    except Exception as e:
        console.print(f"[red]Error LibGen: {e}[/red]")

def _download_magnet(magnet: str, out: Path, title: str = ""):
    aria2 = shutil.which("aria2c")
    if aria2:
        console.print("[bold]Iniciando descarga con aria2c…[/bold]")
        subprocess.run(
            ["aria2c", "--dir", str(out), "--seed-time=0", magnet],
            check=False,
        )
    else:
        console.print(
            "[yellow]No encontré aria2c.[/yellow]\n"
            "Instálalo: `winget install aria2.aria2`\n"
            "O copia este magnet manualmente a tu cliente BitTorrent:\n"
            f"[cyan]{magnet}[/cyan]"
        )

def _print_results(rows, header):
    console.print(f"\n[bold]{header}[/bold]")
    if not rows:
        console.print("[dim]Sin resultados[/dim]")
        return
    table = Table(show_header=True, header_style="bold")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Título")
    table.add_column("Autor", style="green")
    table.add_column("Año", justify="right")
    table.add_column("★", justify="right")
    table.add_column("Géneros", style="dim")
    table.add_column("Lang", justify="center", style="dim")
    for r in rows:
        table.add_row(
            f"{r['source']}:{r['source_id']}",
            (r["title"] or "")[:45],
            (r["author"] or "")[:25],
            str(r["year"] or ""),
            str(r.get("rating") or ""),
            (r.get("genres") or "")[:25],
            (r.get("language") or "").upper(),
        )
    console.print(table)

def _print_libgen(books):
    if not books:
        console.print("[dim]Sin resultados en LibGen[/dim]")
        return
    table = Table(show_header=True, header_style="bold")
    table.add_column("MD5", style="cyan", no_wrap=True)
    table.add_column("Título")
    table.add_column("Autor", style="green")
    table.add_column("Año", justify="right")
    table.add_column("Ext", justify="center")
    for b in books:
        table.add_row(
            f"libgen:{b.source_id}",
            b.title[:60],
            b.author[:35],
            str(b.year or ""),
            (b.extension or "").upper(),
        )
    console.print(table)

@app.command()
def find(
    query: str = typer.Argument(..., help="Título, autor, o cualquier texto"),
    limit: int = typer.Option(10, "--limit", "-n", help="Resultados máximos por fuente"),
    lang: str = typer.Option("es", "--lang", "-l", help="Idioma: es, ca, en, o 'todos'"),
    local: bool = typer.Option(False, "--local", "-L", help="Solo catálogo local (rápido)"),
    no_zlib: bool = typer.Option(True, "--no-zlib", help="Saltar Z-Library (pausado)"),
    no_libgen: bool = typer.Option(False, "--no-libgen", help="Saltar LibGen"),
):
    """Búsqueda unificada: local + LibGen. Pregunta qué descargar."""
    lang_code = None
    if lang.strip().lower() not in ("todos", "all", "*"):
        lang_code = _LANG_MAP.get(lang.strip().lower(), lang.strip().lower()[:2])
    all_results: list[tuple[str, object]] = []
    seen: set[tuple[str, str]] = set()
    console.print("[dim]→ Catálogo local…[/dim]")
    conn = db.connect()
    if lang_code:
        pattern = f"%{query}%"
        rows = conn.execute(
            """SELECT *,
                      CASE
                        WHEN title LIKE ? THEN 3
                        WHEN author LIKE ? THEN 2
                        WHEN genres LIKE ? THEN 1
                        WHEN synopsis LIKE ? THEN 0
                        ELSE -1
                      END AS _match_priority
               FROM books
               WHERE (title LIKE ? OR author LIKE ? OR genres LIKE ? OR synopsis LIKE ?)
                 AND language = ?
               ORDER BY _match_priority DESC, rating DESC NULLS LAST
               LIMIT ?""",
            (
                pattern, pattern, pattern, pattern,
                pattern, pattern, pattern, pattern,
                lang_code, limit,
            ),
        ).fetchall()
        local_rows = [dict(r) for r in rows]
    else:
        local_rows = db.search(conn, query, limit=limit)
    conn.close()
    for r in local_rows:
        seen.add((r["source"], r["source_id"]))
        all_results.append(("local", r))
    console.print(f"  [green]{len(local_rows)}[/green] resultado(s)")
    if not local and not no_libgen:
        console.print("[dim]→ LibGen…[/dim]")
        try:
            from .sources.libgen import LibgenClient
            lg = LibgenClient()
            lbooks = lg.search(query, limit=limit, lang=lang_code)
            added = 0
            for b in lbooks:
                if (b.source, b.source_id) in seen:
                    continue
                seen.add((b.source, b.source_id))
                all_results.append(("libgen", b))
                added += 1
            console.print(f"  [green]{added}[/green] resultado(s)")
        except Exception as e:
            console.print(f"  [red]Error LibGen: {e}[/red]")
    if not all_results:
        console.print("\n[yellow]Sin resultados.[/yellow]")
        return
    console.print()
    table = Table(show_header=True, header_style="bold")
    table.add_column("#", justify="right", style="bold yellow")
    table.add_column("Fuente", style="cyan")
    table.add_column("Título")
    table.add_column("Autor", style="green")
    table.add_column("Año", justify="right")
    table.add_column("Ext", justify="center")
    for i, (src, obj) in enumerate(all_results, 1):
        if isinstance(obj, dict):
            source_display = obj.get("source", src)
            title = obj.get("title", "")
            author = obj.get("author", "")
            year = obj.get("year")
            ext = obj.get("extension", "")
        else:
            source_display = src
            title = obj.title
            author = obj.author
            year = obj.year
            ext = obj.extension
        table.add_row(
            str(i), source_display,
            (title or "")[:50], (author or "")[:30],
            str(year or ""), (ext or "").upper(),
        )
    console.print(table)
    console.print("\n[dim]Número para descargar, o Enter para salir.[/dim]")
    try:
        raw = typer.prompt("Descargar", default="", show_default=False).strip()
    except (typer.Abort, KeyboardInterrupt):
        return
    if not raw:
        return
    try:
        n = int(raw)
        if not (1 <= n <= len(all_results)):
            raise ValueError
    except ValueError:
        console.print("[red]Número inválido.[/red]")
        return
    src, obj = all_results[n - 1]
    out = _ask_output_dir()
    if src == "local":
        row = obj
        actual_source = row["source"]
        if actual_source == "epublibre":
            if not row.get("magnet"):
                console.print("[red]Sin magnet link.[/red]")
                return
            _download_magnet(row["magnet"], out, row["title"])
        elif actual_source == "libgen":
            _download_libgen_book(row["download_hash"], out, row["title"])
        else:
            console.print(f"[red]Fuente no soportada: {actual_source}[/red]")
    elif src == "libgen":
        _download_libgen_book(obj.source_id, out, obj.title)

@app.command()
def prune(
    source: str = typer.Option(
        ..., "--source", "-s",
        help="Fuente a eliminar: libgen, zlibrary, epublibre",
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="No preguntar"),
):
    """Elimina de la base local todos los libros de una fuente."""
    if source not in ("libgen", "zlibrary", "epublibre"):
        console.print(f"[red]Fuente no válida: {source}[/red]")
        raise typer.Exit(1)
    conn = db.connect()
    n = conn.execute(
        "SELECT COUNT(*) FROM books WHERE source=?", (source,)
    ).fetchone()[0]
    if n == 0:
        console.print(f"[yellow]No hay libros de '{source}' en la base[/yellow]")
        conn.close()
        return
    if not yes and not Confirm.ask(
        f"Se van a eliminar {n} libros de '{source}'. ¿Continuar?", default=False
    ):
        conn.close()
        return
    conn.execute("DELETE FROM books WHERE source=?", (source,))
    db.rebuild_fts(conn)
    conn.commit()
    conn.close()
    console.print(f"[green]✓ Eliminados {n} libros de '{source}'[/green]")

@app.command()
def scrape(
    paginas: int = typer.Option(3, "--paginas", "-p", help="Páginas de novedades a scrapear"),
    pausa: float = typer.Option(3.0, "--pausa", help="Segundos entre peticiones"),
):
    """Scrapea novedades de EpubLibre y las añade a la base de datos."""
    from .sources import epublibre_scraper as eps
    conn = db.connect()
    existing = {
        r["source_id"]
        for r in conn.execute(
            "SELECT source_id FROM books WHERE source='epublibre'"
        ).fetchall()
    }
    conn.close()
    console.print(f"[bold]Scrapeando novedades ({paginas} páginas)…[/bold]")
    try:
        libros = eps.scrape_novedades(
            paginas=paginas, pausa=pausa, solo_nuevos=existing
        )
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)
    if not libros:
        console.print("[green]✓ No hay novedades nuevas[/green]")
        return
    conn = db.connect()
    for b in libros:
        db.upsert_book(conn, b)
    conn.commit()
    db.rebuild_fts(conn)
    conn.close()
    console.print(f"[green]✓ {len(libros)} libros nuevos añadidos[/green]")

# ─── Nuevas funciones para novedades y catálogo ────────────────────────

def ver_novedades():
    """Muestra los últimos 20 libros agregados a EpubLibre."""
    conn = db.connect()
    try:
        rows = conn.execute("""
            SELECT source_id, title, author, year, language, extension
            FROM books 
            WHERE source='epublibre'
            ORDER BY CAST(source_id AS INTEGER) DESC
            LIMIT 20
        """).fetchall()
        
        if not rows:
            console.print("No hay libros en la base de datos.")
            return
        
        console.print(f"\n📚 Últimos 20 libros agregados:\n")
        table = Table(show_header=True, header_style="bold")
        table.add_column("#", style="cyan", justify="right")
        table.add_column("ID", style="dim")
        table.add_column("Título")
        table.add_column("Autor", style="green")
        table.add_column("Año", justify="right")
        table.add_column("Ext", justify="center")
        
        for i, row in enumerate(rows, 1):
            table.add_row(
                str(i),
                row["source_id"],
                (row["title"] or "(sin título)")[:40],
                (row["author"] or "—")[:25],
                str(row["year"] or "—"),
                (row["extension"] or "EPUB").upper(),
            )
        
        console.print(table)
        
        # Permitir seleccionar un libro
        seleccion = typer.prompt("\nNúmero de libro para descargar (o Enter para volver)", default="")
        if seleccion:
            try:
                idx = int(seleccion) - 1
                if 0 <= idx < len(rows):
                    libro = rows[idx]
                    console.print(f"\n📖 {libro['title']} por {libro['author']}")
                    _descargar_libro_por_id(conn, libro["source_id"], "epublibre")
                else:
                    console.print("Número no válido.")
            except ValueError:
                console.print("Entrada no válida.")
    finally:
        conn.close()

def ver_catalogo():
    """Muestra el catálogo completo con paginación."""
    pagina = 1
    por_pagina = 20
    
    conn = db.connect()
    try:
        while True:
            offset = (pagina - 1) * por_pagina
            
            # Contar total
            total = conn.execute("SELECT COUNT(*) FROM books WHERE source='epublibre'").fetchone()[0]
            total_paginas = (total + por_pagina - 1) // por_pagina
            
            # Obtener libros de la página
            rows = conn.execute("""
                SELECT source_id, title, author, year, language, extension
                FROM books 
                WHERE source='epublibre'
                ORDER BY title
                LIMIT ? OFFSET ?
            """, (por_pagina, offset)).fetchall()
            
            if not rows:
                console.print("No hay libros en la base de datos.")
                return
            
            console.print(f"\n📖 Catálogo completo — Página {pagina}/{total_paginas} (Total: {total} libros)\n")
            table = Table(show_header=True, header_style="bold")
            table.add_column("#", style="cyan", justify="right")
            table.add_column("ID", style="dim")
            table.add_column("Título")
            table.add_column("Autor", style="green")
            table.add_column("Año", justify="right")
            table.add_column("Ext", justify="center")
            
            for i, row in enumerate(rows, 1):
                table.add_row(
                    str(i),
                    row["source_id"],
                    (row["title"] or "(sin título)")[:40],
                    (row["author"] or "—")[:25],
                    str(row["year"] or "—"),
                    (row["extension"] or "EPUB").upper(),
                )
            
            console.print(table)
            
            # Navegación
            console.print("\n[dim][n] siguiente  [p] anterior  [ir N] ir a página  [d N] descargar libro  [q] salir[/dim]")
            accion = typer.prompt("Acción", default="q").strip().lower()
            
            if accion == "q":
                break
            elif accion == "n" and pagina < total_paginas:
                pagina += 1
            elif accion == "p" and pagina > 1:
                pagina -= 1
            elif accion.startswith("ir "):
                try:
                    nueva_pagina = int(accion[3:])
                    if 1 <= nueva_pagina <= total_paginas:
                        pagina = nueva_pagina
                    else:
                        console.print(f"Página no válida. Debe estar entre 1 y {total_paginas}.")
                except ValueError:
                    console.print("Entrada no válida.")
            elif accion.startswith("d "):
                try:
                    idx = int(accion[2:]) - 1
                    if 0 <= idx < len(rows):
                        libro = rows[idx]
                        console.print(f"\n📖 {libro['title']} por {libro['author']}")
                        _descargar_libro_por_id(conn, libro["source_id"], "epublibre")
                    else:
                        console.print("Número no válido.")
                except ValueError:
                    console.print("Entrada no válida.")
            else:
                console.print("Acción no válida.")
    finally:
        conn.close()

def ver_detalles_libro():
    """Muestra los detalles completos de un libro por su ID."""
    id_libro = typer.prompt("ID del libro en EpubLibre (ej: 86335)").strip()
    
    if not id_libro:
        console.print("No se proporcionó ID.")
        return
    
    conn = db.connect()
    try:
        row = conn.execute("""
            SELECT source_id, title, author, year, language, extension, 
                   magnet, cover_url, genres, synopsis, rating
            FROM books 
            WHERE source='epublibre' AND source_id=?
        """, (id_libro,)).fetchone()
        
        if not row:
            console.print(f"Libro con ID {id_libro} no encontrado en la base de datos.")
            return
        
        console.print(f"\n{'='*60}")
        console.print(f"📖 {row['title']}")
        console.print(f"{'='*60}")
        console.print(f"ID:          {row['source_id']}")
        console.print(f"Autor:       {row['author'] or '—'}")
        console.print(f"Año:         {row['year'] or '—'}")
        console.print(f"Idioma:      {row['language'] or '—'}")
        console.print(f"Formato:     {row['extension'] or 'EPUB'}")
        console.print(f"Géneros:     {row['genres'] or '—'}")
        console.print(f"Valoración:  {row['rating'] or '—'}")
        console.print(f"\nSinopsis:")
        console.print(f"  {row['synopsis'] or 'Sin sinopsis disponible.'}")
        console.print(f"\nPortada:     {row['cover_url'] or '—'}")
        console.print(f"Magnet:      {row['magnet'] or '—'}")
        console.print(f"{'='*60}\n")
        
        # Opción de descargar
        if row['magnet']:
            descargar = typer.prompt("¿Descargar este libro?", default="n").strip().lower()
            if descargar == "s":
                _descargar_libro_por_id(conn, row["source_id"], "epublibre")
        else:
            console.print("⚠️  Este libro no tiene enlace magnet disponible.")
    finally:
        conn.close()

def _descargar_libro_por_id(conn, source_id: str, source: str):
    """Descarga un libro específico."""
    console.print(f"\n🔍 Buscando libro {source}:{source_id}...")
    
    if source == "epublibre":
        row = db.get_by_id(conn, source, source_id)
        if not row:
            console.print("❌ Libro no encontrado.")
            return
        
        if not row.get("magnet"):
            console.print("❌ Este libro no tiene enlace magnet.")
            return
        
        console.print(f"📖 {row['title']} por {row['author']}")
        console.print(f"🔗 Magnet: {row['magnet'][:80]}...")
        
        # Confirmar descarga
        confirmar = typer.prompt("\n¿Iniciar descarga?", default="n").strip().lower()
        if confirmar != "s":
            console.print("Descarga cancelada.")
            return
        
        # Iniciar descarga con aria2c
        out = _ask_output_dir()
        console.print(f"\n⬇️  Descargando a: {out}")
        console.print("Iniciando aria2c...\n")
        
        _download_magnet(row["magnet"], out, row["title"])
    else:
        console.print(f"Fuente {source} no soportada aún.")

# ─── Menú interactivo ──────────────────────────────────────────────────

def _run_subcommand(*args: str) -> int:
    """Ejecuta `epub-search <args>` como subproceso."""
    import sys
    exe = shutil.which("epub-search")
    if exe:
        cmd = [exe, *args]
    else:
        cmd = [sys.executable, "-m", "epub_search.cli", *args]
    console.print(f"[dim]$ epub-search {' '.join(args)}[/dim]")
    return subprocess.run(cmd).returncode

def _run_menu():
    """Bucle del menú interactivo."""
    while True:
        console.print()
        console.print(Panel.fit(
            "[bold cyan]epub-search[/bold cyan] — Buscador de EPUB\n"
            "[dim]Selecciona una opción[/dim]",
            border_style="cyan",
        ))
        table = Table(show_header=False, box=None, padding=(0, 2))
        table.add_column("Núm", style="bold yellow", justify="right")
        table.add_column("Opción")
        table.add_column("Descripción", style="dim")
        table.add_row("1", "Buscar en todas las fuentes", "local + LibGen")
        table.add_row("2", "Buscar solo en local", "rápido, sin red")
        table.add_row("3", "Buscar sin LibGen", "si los mirrors fallan")
        table.add_row("", "", "")
        table.add_row("4", "Actualizar catálogo EpubLibre", "desde Dropbox")
        table.add_row("5", "Scrapear novedades de EpubLibre", "scraping directo")
        table.add_row("", "", "")
        table.add_row("6", "Descargar por ID", "epublibre:N | libgen:<md5>")
        table.add_row("", "", "")
        table.add_row("7", "Ver estadísticas", "libros por fuente")
        table.add_row("8", "Limpiar fuentes de la base", "eliminar libgen/epublibre")
        table.add_row("", "", "")
        table.add_row("9", "Ver novedades", "últimos 20 libros")
        table.add_row("10", "Ver catálogo completo", "paginado, 20 por página")
        table.add_row("11", "Ver detalles de un libro", "por ID de EpubLibre")
        table.add_row("12", "Abrir interfaz web", "http://127.0.0.1:8000")
        table.add_row("13", "Ver novedades (web)", "abre /novedades")
        table.add_row("14", "Ver catálogo (web)", "abre /catalogo")
        table.add_row("15", "Abrir interfaz web (hot-reload)", "epub-search web --reload")
        table.add_row("", "", "")
        table.add_row("0", "Salir", "")
        console.print(table)
        try:
            choice = typer.prompt("\nOpción", default="0").strip()
        except (KeyboardInterrupt, typer.Abort, EOFError):
            console.print("\n[dim]Hasta luego.[/dim]")
            return
        if choice in ("0", ""):
            console.print("[dim]Hasta luego.[/dim]")
            return
        try:
            _dispatch_choice(choice)
        except (KeyboardInterrupt, typer.Abort, EOFError):
            console.print("\n[yellow]Operación cancelada.[/yellow]")
        console.print()
        try:
            typer.prompt("Enter para volver al menú", default="", show_default=False)
        except (KeyboardInterrupt, typer.Abort, EOFError):
            return

def _dispatch_choice(choice: str):
    """Ejecuta la acción correspondiente a la opción elegida."""
    if choice == "1":
        q = typer.prompt("Buscar").strip()
        if q:
            _run_subcommand("find", q)
    elif choice == "2":
        q = typer.prompt("Buscar (local)").strip()
        if q:
            _run_subcommand("find", q, "--local")
    elif choice == "3":
        q = typer.prompt("Buscar (sin LibGen)").strip()
        if q:
            _run_subcommand("find", q, "--no-libgen")
    elif choice == "4":
        _run_subcommand("update", "--all-languages", "--include-pending")
    elif choice == "5":
        pags = typer.prompt("¿Páginas de novedades?", default="3").strip()
        if pags.isdigit():
            _run_subcommand("scrape", "--paginas", pags, "--pausa", "5")
        else:
            console.print("[red]Número inválido[/red]")
    elif choice == "6":
        bid = typer.prompt(
            "ID (epublibre:N | libgen:<md5>)"
        ).strip()
        if bid:
            _run_subcommand("download", bid)
    elif choice == "7":
        _run_subcommand("stats")
    elif choice == "8":
        src = typer.prompt(
            "Fuente a eliminar (libgen / epublibre)"
        ).strip().lower()
        if src in ("libgen", "epublibre"):
            _run_subcommand("prune", "--source", src)
        else:
            console.print(f"[red]Fuente no válida: {src}[/red]")
    elif choice == "9":
        ver_novedades()
    elif choice == "10":
        ver_catalogo()
    elif choice == "11":
        ver_detalles_libro()
    elif choice == "12":
            # Abre la web app en segundo plano y luego el navegador
        import subprocess
        import sys
        import threading
        import time
        import webbrowser
        def _launch():
                time.sleep(2)
                webbrowser.open("http://127.0.0.1:8000")
        threading.Thread(target=_launch, daemon=True).start()
        console.print("[bold green]▸ Iniciando servidor web en http://127.0.0.1:8000[/bold green]")
        console.print("[dim]Ctrl+C para detener.[/dim]")
        try:
                import uvicorn
                uvicorn.run("epub_search.webapp:app", host="127.0.0.1", port=8000, log_level="warning")
        except KeyboardInterrupt:
                console.print("\n[dim]Servidor detenido.[/dim]")
    elif choice == "13":
            import webbrowser
            webbrowser.open("http://127.0.0.1:8000/novedades")
            console.print("[dim]Abriendo /novedades... (el servidor debe estar corriendo)[/dim]")
    elif choice == "14":
            import webbrowser
            webbrowser.open("http://127.0.0.1:8000/catalogo")
            console.print("[dim]Abriendo /catalogo... (el servidor debe estar corriendo)[/dim]")
    elif choice == "15":
            _run_subcommand("web", "--reload")
    else:
            console.print(f"[red]Opción inválida: {choice}[/red]")
    

@app.command()
def menu():
    """Abre el menú interactivo (también se abre sin argumentos)."""
    _run_menu()

@app.command()
def web(
    host: str = typer.Option("127.0.0.1", "--host", help="Interfaz de red"),
    port: int = typer.Option(8000, "--port", "-p", help="Puerto"),
    no_browser: bool = typer.Option(False, "--no-browser", help="No abrir navegador"),
    reload: bool = typer.Option(False, "--reload", "-r", help="Recarga automática al editar archivos"),
):
    """Lanza la interfaz web local (http://localhost:8000)."""
    try:
        import uvicorn
    except ImportError:
        console.print(
            "[red]Falta uvicorn.[/red] Instálalo con:\n"
            "  pip install fastapi 'uvicorn[standard]'"
        )
        raise typer.Exit(1)
    if not no_browser:
        import webbrowser
        def _open():
            time.sleep(1.5)
            try:
                webbrowser.open(f"http://{host}:{port}")
            except Exception:
                pass
        threading.Thread(target=_open, daemon=True).start()
    console.print(f"[bold green]▸ Interfaz web:[/bold green] http://{host}:{port}")
    if reload:
        console.print("[dim]Hot-reload activado.[/dim]")
    console.print("[dim]Ctrl+C para detener.[/dim]")
    uvicorn.run(
        "epub_search.webapp:app",
        host=host,
        port=port,
        log_level="warning",
        reload=reload,
    )

if __name__ == "__main__":
    app()