from dataclasses import dataclass
from typing import Optional

@dataclass
class Book:
    source: str
    source_id: str
    title: str
    author: str = ""
    publisher: str = ""
    year: Optional[int] = None
    language: str = "es"
    extension: str = "epub"
    magnet: str = ""
    download_hash: str = ""
    cover_url: str = ""
    genres: str = ""
    synopsis: str = ""
    pages: Optional[int] = None
    rating: Optional[float] = None
    revision: str = ""
    collection: str = ""
    volume: str = ""
