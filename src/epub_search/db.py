import sqlite3
from .config import DB_PATH
import unicodedata

def normalize_text(text: str) -> str:
    """Convierte 'café' → 'cafe', 'Borges' → 'borges'"""
    if not text:
        return ""
    normalized = unicodedata.normalize('NFD', text)
    ascii_text = ''.join(c for c in normalized if not unicodedata.combining(c))
    return ascii_text.lower()

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT DEFAULT '',
    publisher TEXT DEFAULT '',
    year INTEGER,
    language TEXT DEFAULT 'es',
    extension TEXT DEFAULT 'epub',
    magnet TEXT DEFAULT '',
    download_hash TEXT DEFAULT '',
    cover_url TEXT DEFAULT '',
    genres TEXT DEFAULT '',
    synopsis TEXT DEFAULT '',
    pages INTEGER,
    rating REAL,
    revision TEXT DEFAULT '',
    collection TEXT DEFAULT '',
    volume TEXT DEFAULT '',
    UNIQUE(source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_books_title ON books(title);
CREATE INDEX IF NOT EXISTS idx_books_author ON books(author);
CREATE INDEX IF NOT EXISTS idx_books_lang ON books(language);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
    title, author, genres, synopsis,
    content='books', content_rowid='id'
);
"""


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.create_function("normalize", 1, normalize_text)
    return conn


def upsert_book(conn, book) -> int:
    cur = conn.execute(
        """INSERT INTO books
           (source, source_id, title, author, publisher, year, language,
            extension, magnet, download_hash, cover_url, genres, synopsis,
            pages, rating, revision, collection, volume)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(source, source_id) DO UPDATE SET
             title=excluded.title, author=excluded.author,
             publisher=excluded.publisher, year=excluded.year,
             magnet=excluded.magnet, download_hash=excluded.download_hash,
             cover_url=excluded.cover_url, genres=excluded.genres,
             synopsis=excluded.synopsis, pages=excluded.pages,
             rating=excluded.rating, revision=excluded.revision,
             collection=excluded.collection, volume=excluded.volume""",
        (book.source, book.source_id, book.title, book.author, book.publisher,
         book.year, book.language, book.extension, book.magnet,
         book.download_hash, book.cover_url, book.genres, book.synopsis,
         book.pages, book.rating, book.revision, book.collection, book.volume),
    )
    return cur.lastrowid


def rebuild_fts(conn):
    try:
        conn.execute("INSERT INTO books_fts(books_fts) VALUES('rebuild')")
        conn.commit()
    except sqlite3.OperationalError:
        pass
    
def _create_fts(conn):
    """Crea tabla FTS5 para búsqueda rápida de texto completo."""
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
            title, author, genres, synopsis,
            content=books,
            content_rowid=rowid,
            tokenize='unicode61 remove_diacritics 1'
        )
    """)
    conn.execute("""
        INSERT OR IGNORE INTO books_fts(books_fts) VALUES('rebuild')
    """)
    conn.commit()


def _fts_query(user_q: str):
    terms = [t.replace('"', "") for t in user_q.split() if t.replace('"', "")]
    if not terms:
        return None
    return " ".join(f'"{t}"*' for t in terms)


def search(conn, query: str, limit: int = 20):
    """Búsqueda FTS5 (rápida) con fallback a LIKE."""
    try:
        rows = conn.execute("""
            SELECT books.* FROM books
            JOIN books_fts ON books.rowid = books_fts.rowid
            WHERE books_fts MATCH ?
            ORDER BY rank
            LIMIT ?
        """, (query, limit)).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        # Fallback si FTS5 falla
        pattern = f"%{query}%"
        rows = conn.execute("""
            SELECT * FROM books
            WHERE title LIKE ? OR author LIKE ? OR genres LIKE ? OR synopsis LIKE ?
            LIMIT ?
        """, (pattern, pattern, pattern, pattern, limit)).fetchall()
        return [dict(r) for r in rows]


def get_by_id(conn, source, source_id):
    row = conn.execute(
        "SELECT * FROM books WHERE source=? AND source_id=?",
        (source, source_id),
    ).fetchone()
    return dict(row) if row else None


def stats(conn):
    rows = conn.execute(
        "SELECT source, COUNT(*) AS n FROM books GROUP BY source"
    ).fetchall()
    return {r["source"]: r["n"] for r in rows}
