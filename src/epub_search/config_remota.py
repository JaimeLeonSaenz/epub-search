"""Port del módulo config_remota.py de biblioteca_epub.
Lee y valida el JSON firmado del Gist del desarrollador.
Fuente: https://gist.githubusercontent.com/thurston73/cd9a602a4bdbf2db54ceea712f51039f/raw/config.json
"""
import json
import time
from typing import Any
from .config import CACHE_DIR

URL_CONFIG = "https://gist.githubusercontent.com/thurston73/cd9a602a4bdbf2db54ceea712f51039f/raw/config.json"
CLAVE_PUBLICA_B64 = "nBI1pGY9uSEbK3xHtKdJ/2TUnPZDOxtOaqhNjD8wokA="
TTL_HORAS = 6
TIMEOUT_SEG = 10

_CACHE_FILE = CACHE_DIR / "config_remota.json"
_cache: dict[str, Any] = {}


def _bajar():
    import httpx
    try:
        r = httpx.get(URL_CONFIG, timeout=TIMEOUT_SEG, follow_redirects=True)
        if r.status_code != 200:
            return None
        data = r.json()
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _verificar(sobre: dict):
    if not CLAVE_PUBLICA_B64:
        return sobre.get("datos") if isinstance(sobre.get("datos"), dict) else sobre
    try:
        import base64
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError:
        return sobre.get("datos") if isinstance(sobre.get("datos"), dict) else sobre
    try:
        firma = base64.b64decode(sobre.get("firma", ""))
        cuerpo = json.dumps(
            sobre.get("datos"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        pub = ed25519.Ed25519PublicKey.from_public_bytes(
            base64.b64decode(CLAVE_PUBLICA_B64)
        )
        pub.verify(firma, cuerpo)
        return sobre["datos"]
    except Exception:
        return None


def cargar(forzar: bool = False) -> dict:
    global _cache
    _cache = {}
    if _CACHE_FILE.exists():
        try:
            edad_h = (time.time() - _CACHE_FILE.stat().st_mtime) / 3600
            with _CACHE_FILE.open("r", encoding="utf-8") as f:
                guardada = json.load(f)
            verificada = _verificar(guardada) if isinstance(guardada, dict) else None
            _cache = verificada or {}
            if not forzar and edad_h < TTL_HORAS and _cache:
                return _cache
        except Exception:
            pass
    sobre = _bajar()
    if sobre is not None:
        verificada = _verificar(sobre)
        if verificada is not None:
            _cache = verificada
            try:
                _CACHE_FILE.write_text(json.dumps(sobre), encoding="utf-8")
            except OSError:
                pass
    return _cache


def valor(clave, defecto, minimo, maximo):
    v = _cache.get(clave)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return defecto
    if v < minimo or v > maximo:
        return defecto
    return type(defecto)(v)


def url(clave, defecto):
    v = _cache.get(clave)
    if not isinstance(v, str) or not v.startswith("https://"):
        return defecto
    from urllib.parse import urlparse
    if not urlparse(v).hostname:
        return defecto
    return v


def texto(clave, maximo=300):
    v = _cache.get(clave)
    return v.strip()[:maximo] if isinstance(v, str) else ""


def nombre_archivo(clave, defecto):
    v = _cache.get(clave)
    if not isinstance(v, str):
        return defecto
    v = v.strip()
    if not v or len(v) > 120 or v.startswith(".") or ".." in v:
        return defecto
    if "/" in v or "\\" in v or "\x00" in v:
        return defecto
    return v
