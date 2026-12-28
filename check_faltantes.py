"""Compara tu DB con el catálogo real de EpubLibre."""
from epub_search import db
from epub_search.sources import epublibre_scraper as eps
import re

# IDs en tu DB
conn = db.connect()
db_ids = {r["source_id"] for r in conn.execute("SELECT source_id FROM books WHERE source='epublibre'").fetchall()}
conn.close()
print(f"📚 Libros en tu DB: {len(db_ids)}")

# IDs en las primeras 10 páginas del catálogo completo
web_ids = set()
for p in range(10):
    url = f"https://epublibre.org/catalogo/index/{p}/todos/todos/sin/todos/"
    try:
        html = eps._get_html(url)
        found = re.findall(r"/libro/detalle/(\d+)", html)
        web_ids.update(found)
        print(f"  Página {p}: {len(found)} IDs (total acumulado: {len(web_ids)})")
    except Exception as e:
        print(f"  Página {p}: error {e}")
    import time
    time.sleep(2)

faltantes = web_ids - db_ids
print(f"\n🔍 En las primeras 10 páginas: {len(web_ids)} IDs")
print(f"📊 Faltantes en tu DB: {len(faltantes)}")
if faltantes:
    print(f"   Primeros 20: {sorted(faltantes)[:20]}")