"""Diagnóstico del HTML de la página de detalle de EpubLibre."""
import requests
from bs4 import BeautifulSoup

url = "https://epublibre.org/libro/detalle/86340"
headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

print(f"🔍 Descargando {url}...")
r = requests.get(url, headers=headers, timeout=15)
print(f"Status: {r.status_code}")
print(f"Tamaño: {len(r.text)} chars")

soup = BeautifulSoup(r.text, "lxml")

# Buscar título con múltiples estrategias
print("\n=== ESTRATEGIAS DE EXTRACCIÓN DE TÍTULO ===\n")

# 1. Meta og:title
og = soup.find("meta", property="og:title")
if og:
    print(f"1. og:title: '{og.get('content', '')}'")

# 2. H1
h1 = soup.find("h1")
if h1:
    print(f"2. H1: '{h1.get_text(strip=True)}'")
    print(f"   Clases: {h1.get('class', [])}")

# 3. Título en la estructura de EpubLibre
# Buscar divs con clases comunes
for cls in ["titulo", "title", "nombre", "book-title", "libro-titulo"]:
    elem = soup.find(class_=cls)
    if elem:
        print(f"3. .{cls}: '{elem.get_text(strip=True)}'")

# 4. Primer enlace que contenga "/libro/"
links = soup.find_all("a", href=True)
for link in links[:10]:
    if "/libro/" in link.get("href", ""):
        print(f"4. Link /libro/: '{link.get_text(strip=True)}' (href: {link['href']})")
        break

# 5. Buscar en el texto completo
import re
text = soup.get_text()
m = re.search(r"(?:título|title|nombre)[:\s]+([^\n]{5,100})", text, re.I)
if m:
    print(f"5. Regex texto: '{m.group(1).strip()}'")

# 6. Mostrar estructura alrededor del ID 86340
print("\n=== ESTRUCTURA HTML RELEVANTE ===\n")
# Buscar elementos que contengan "86340"
for elem in soup.find_all(string=re.compile(r"86340")):
    parent = elem.parent
    print(f"Elemento: {parent.name}")
    print(f"Clases: {parent.get('class', [])}")
    print(f"HTML: {parent.prettify()[:500]}")
    print("---")

# 7. Mostrar los primeros 2000 chars del body
print("\n=== PRIMEROS 2000 CHARS DEL BODY ===\n")
body = soup.find("body")
if body:
    print(body.get_text()[:2000])