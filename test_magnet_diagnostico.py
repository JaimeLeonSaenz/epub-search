"""Diagnóstico del magnet link en EpubLibre."""
import requests
from bs4 import BeautifulSoup

url = "https://epublibre.org/libro/detalle/86296"
headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

print(f"🔍 Descargando {url}...")
r = requests.get(url, headers=headers, timeout=15)
print(f"Status: {r.status_code}")

soup = BeautifulSoup(r.text, "lxml")

# Buscar el botón de descarga con múltiples estrategias
print("\n=== ESTRATEGIAS PARA ENCONTRAR EL MAGNET ===\n")

# 1. Buscar por id="en_desc" (el que usa el scraper actual)
magnet_a = soup.find("a", id="en_desc")
if magnet_a:
    print(f"✅ 1. id='en_desc': {magnet_a.get('href', 'SIN HREF')}")
else:
    print("❌ 1. id='en_desc': No encontrado")

# 2. Buscar cualquier enlace que contenga "magnet:"
magnet_links = soup.find_all("a", href=lambda x: x and "magnet:" in x)
if magnet_links:
    for i, link in enumerate(magnet_links):
        print(f"✅ 2.{i+1}. Enlace magnet: {link.get('href', '')[:100]}")
else:
    print("❌ 2. Enlaces con 'magnet:': No encontrados")

# 3. Buscar botones o enlaces con texto "Descargar"
download_elements = soup.find_all(["a", "button"], string=lambda x: x and "descargar" in x.lower())
if download_elements:
    for i, elem in enumerate(download_elements):
        href = elem.get("href", "")
        print(f"✅ 3.{i+1}. Texto 'Descargar': href='{href[:100]}'")
else:
    print("❌ 3. Elementos con texto 'Descargar': No encontrados")

# 4. Buscar por clases comunes
for cls in ["download", "magnet", "descarga", "btn-download"]:
    elements = soup.find_all(class_=cls)
    if elements:
        print(f"✅ 4. Clase '{cls}': {len(elements)} elementos encontrados")
        for elem in elements[:2]:
            href = elem.get("href", "")
            print(f"   href='{href[:100]}'")

# 5. Mostrar todos los enlaces de la página
print("\n=== TODOS LOS ENLACES DE LA PÁGINA ===\n")
all_links = soup.find_all("a", href=True)
for i, link in enumerate(all_links[:20]):
    href = link.get("href", "")
    text = link.get_text(strip=True)[:50]
    if href:
        print(f"{i+1}. {text} → {href[:100]}")

# 6. Guardar HTML para análisis manual
with open("detalle_86296.html", "w", encoding="utf-8") as f:
    f.write(r.text)
print(f"\n💾 HTML guardado en detalle_86296.html ({len(r.text)} chars)")