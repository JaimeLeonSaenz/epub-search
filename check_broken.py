from epub_search import db
c = db.connect()
total = c.execute('SELECT COUNT(*) FROM books').fetchone()[0]
rotos = c.execute("SELECT COUNT(*) FROM books WHERE title LIKE '%(sin título)%'").fetchone()[0]
print(f'Total en DB: {total}')
print(f'Libros con título roto: {rotos}')
print(f'Porcentaje afectado: {rotos/total*100:.1f}%')
if rotos > 0:
    print('\nPrimeros 10:')
    rows = c.execute("SELECT source_id, title FROM books WHERE title LIKE '%(sin título)%' LIMIT 10").fetchall()
    for r in rows:
        print(f'  {r[0]}: {r[1]}')
c.close()
