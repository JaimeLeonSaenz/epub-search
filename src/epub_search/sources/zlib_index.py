"""Cliente del índice local de Z-Library (Dataset de Hugging Face).
Permite buscar en el catálogo masivo sin límites de API ni rate limiting.
"""
import json
import pandas as pd
import httpx
from pathlib import Path
from typing import List
from ..config import CACHE_DIR
from ..models import Book

# Ya no necesitamos la URL porque el archivo se genera localmente con el script
LOCAL_PARQUET = CACHE_DIR / "zlib_index_full.parquet"

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}

def _ensure_parquet() -> Path:
    if not LOCAL_PARQUET.exists():
        raise FileNotFoundError(
            "No se encontró el índice completo.\n"
            "Ejecuta primero: python download_full_index.py"
        )
    return LOCAL_PARQUET

def _parse_meta(meta) -> dict:
    """Convierte la columna 'metadata' a diccionario, sea string o dict."""
    if isinstance(meta, dict):
        return meta
    if isinstance(meta, str):
        try:
            return json.loads(meta)
        except json.JSONDecodeError:
            return {}
    return {}

def search(query: str, lang: str = "es", limit: int = 20) -> List[Book]:
    """Busca en el índice local de Z-Library."""
    parquet_path = _ensure_parquet()
    df = pd.read_parquet(parquet_path)
    
    # 1. Filtrar por idioma (si se especifica)
    if lang and lang != "todos":
        mask_lang = df['metadata'].apply(
            lambda m: lang.lower() in str(_parse_meta(m).get('language', '')).lower()
        )
        df = df[mask_lang]
    
    # 2. Filtrar por query (título o autor)
    q = query.lower()
    mask_query = df['metadata'].apply(
        lambda m: q in str(_parse_meta(m).get('title', '')).lower() or 
                  q in str(_parse_meta(m).get('author', '')).lower()
    )
    df_results = df[mask_query].head(limit)
    
    # 3. Mapear a objetos Book
    books: List[Book] = []
    for _, row in df_results.iterrows():
        meta = _parse_meta(row['metadata'])
        md5 = meta.get('md5_reported', '')
        
        books.append(Book(
            source="zlib_index",
            source_id=md5,
            title=meta.get('title', 'Sin título'),
            author=meta.get('author', 'Desconocido'),
            publisher=meta.get('publisher', ''),
            year=int(meta.get('year', 0)) if str(meta.get('year', '')).isdigit() else None,
            language=meta.get('language', lang),
            extension=meta.get('extension', 'epub'),
            download_hash=md5,
            cover_url=meta.get('cover_url', ''),
        ))
    
    return books

def get_annas_archive_url(md5: str) -> str:
    """Genera la URL de ficha en Anna's Archive para un MD5 dado."""
    return f"https://annas-archive.li/md5/{md5}"