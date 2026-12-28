"""Scraping masivo del catálogo de EpubLibre.
Recorre todas las páginas del catálogo (no solo novedades) y agrega los libros faltantes.
"""
import sys
import time
from pathlib import Path

# Añadir el proyecto al path
sys.path.insert(0, str(Path(__file__).parent / "src"))

from epub_search.sources import epublibre_scraper as eps
from epub_search import db

# URL del catálogo completo (no novedades)
# Formato: /catalogo/index/{pagina}/todos/todos/sin/todos/--/ajax
CATALOGO_URL = "https://epublibre.org/catalogo/index/{pagina}/todos/todos/sin/todos/--/ajax"


def obtener_todos_ids(paginas: int, pausa: float = 2.0) -> list[str]:
    """Obtiene todos los IDs de libros del catálogo."""
    ids = []
    seen = set()
    
    for p in range(paginas):
        url = CATALOGO_URL.format(pagina=p)
        print(f"📄 Página {p+1}/{paginas}: {url}", end=" ")
        
        try:
            html = eps._get_html(url)
            nuevos = [m for m in eps._ID_RE.findall(html) if m not in seen]
            seen.update(nuevos)
            ids.extend(nuevos)
            print(f"✅ {len(nuevos)} nuevos IDs (total: {len(ids)})")
        except Exception as e:
            print(f"❌ Error: {e}")
        
        time.sleep(pausa)
    
    return ids


def scrapear_libros(ids: list[str], pausa: float = 3.0) -> list:
    """Scrapea los detalles de cada libro."""
    libros = []
    
    for i, epl_id in enumerate(ids, 1):
        print(f"📖 [{i}/{len(ids)}] ID {epl_id}…", end=" ", flush=True)
        
        try:
            scraped = eps.fetch_detalle(epl_id, pausa=0)  # Sin pausa interna
        except Exception as e:
            print(f"❌ Error: {e}")
            continue
        
        if scraped and scraped.magnet:
            m = __import__('re').search(r"btih:([A-Fa-f0-9]{40})", scraped.magnet)
            h = m.group(1).upper() if m else ""
            
            from epub_search.models import Book
            libros.append(Book(
                source="epublibre",
                source_id=scraped.epl_id,
                title=scraped.title or f"(sin título) {scraped.epl_id}",
                author=scraped.author,
                year=scraped.year,
                language="es",
                extension="epub",
                magnet=scraped.magnet,
                download_hash=h,
                cover_url=scraped.cover_url,
            ))
            print(f"✓ {scraped.title[:40]}")
        else:
            print("✗ Sin magnet")
        
        time.sleep(pausa)
    
    return libros


def main():
    print("🚀 Scraping masivo de EpubLibre\n")
    
    # Conectar a la DB para obtener IDs existentes
    conn = db.connect()
    existentes = {
        r["source_id"]
        for r in conn.execute(
            "SELECT source_id FROM books WHERE source='epublibre'"
        ).fetchall()
    }
    conn.close()
    
    print(f"📚 Ya tienes {len(existentes)} libros en la base\n")
    
    # Paso 1: Obtener todos los IDs del catálogo
    print("📋 Paso 1: Obteniendo IDs del catálogo…")
    paginas_catalogo = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    todos_ids = obtener_todos_ids(paginas_catalogo, pausa=2.0)
    
    print(f"\n📊 Total de IDs encontrados: {len(todos_ids)}")
    
    # Filtrar solo los nuevos
    nuevos_ids = [i for i in todos_ids if i not in existentes]
    print(f"🆕 IDs nuevos (no en DB): {len(nuevos_ids)}\n")
    
    if not nuevos_ids:
        print("✅ No hay libros nuevos que scrapear")
        return
    
    # Paso 2: Scrapear solo los nuevos
    print("📖 Paso 2: Scrapeando libros nuevos…")
    pausa_scrapeo = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
    libros_nuevos = scrapear_libros(nuevos_ids, pausa=pausa_scrapeo)
    
    print(f"\n📊 Libros scrapeados: {len(libros_nuevos)}")
    
    # Paso 3: Insertar en la DB
    if libros_nuevos:
        print("\n💾 Paso 3: Insertando en la base de datos…")
        conn = db.connect()
        for i, b in enumerate(libros_nuevos, 1):
            db.upsert_book(conn, b)
            if i % 10 == 0:
                print(f"  … {i}/{len(libros_nuevos)}")
        conn.commit()
        db.rebuild_fts(conn)
        conn.close()
        print(f"✅ {len(libros_nuevos)} libros añadidos")
    else:
        print("⚠️  No se scrapeó ningún libro válido")


if __name__ == "__main__":
    main()