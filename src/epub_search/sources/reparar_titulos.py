"""Repara títulos mal guardados en la base de datos.
Busca libros con '(sin título)' y vuelve a scrapear para obtener el título correcto.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from epub_search import db
from epub_search.sources import epublibre_scraper as eps

def reparar_titulos():
    conn = db.connect()
    
    # Buscar libros con títulos mal formados
    rows = conn.execute(
        "SELECT source_id, title FROM books WHERE source='epublibre' AND title LIKE '%(sin título)%'"
    ).fetchall()
    
    print(f"🔍 Encontrados {len(rows)} libros con títulos incorrectos\n")
    
    if not rows:
        print("✅ No hay nada que reparar")
        conn.close()
        return
    
    reparados = 0
    for i, row in enumerate(rows, 1):
        epl_id = row["source_id"]
        titulo_malo = row["title"]
        
        print(f"[{i}/{len(rows)}] Reparando ID {epl_id}: {titulo_malo[:50]}…", end=" ", flush=True)
        
        try:
            # Re-scrapear el libro
            scraped = eps.fetch_detalle(epl_id, pausa=2.0)
            
            if scraped and scraped.title and scraped.title != titulo_malo:
                # Actualizar en la DB
                conn.execute(
                    "UPDATE books SET title=?, author=?, year=?, cover_url=? WHERE source_id=?",
                    (scraped.title, scraped.author, scraped.year, scraped.cover_url, epl_id)
                )
                conn.commit()
                print(f"✓ → '{scraped.title[:50]}'")
                reparados += 1
            else:
                print("✗ (título no mejorado)")
        except Exception as e:
            print(f"✗ (error: {e})")
        
        # Pausa para no saturar el servidor
        time.sleep(3.0)
    
    conn.close()
    print(f"\n✅ Reparados {reparados} de {len(rows)} libros")

if __name__ == "__main__":
    reparar_titulos()