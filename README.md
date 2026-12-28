# epub-search

> **Aviso:** herramienta local de búsqueda, indexación y descarga ordenada de libros electrónicos desarrollada como proyecto personal por **Jaime León**. **No aloja libros, enlaces propios ni archivos.**

Aplicación de escritorio híbrida para Windows (**`pywebview` + FastAPI + SQLite FTS5 + CLI con Typer/Rich**) que permite buscar al instante en un catálogo local (~74,790 títulos) y en LibGen desde una sola interfaz limpia, gestionar descargas concurrentes y entregar archivos listos para Kindle.

---

## Características principales

- **Búsqueda ultrarrápida (SQLite FTS5):** consulta local insensible a tildes (`unicode61 remove_diacritics 1`) en **~14–24 ms** (optimizado desde ~12 s con UDF Python, **~500× más rápido**).
- **Interfaz moderna estilo WeLib:**
  - Barra superior fija, inicio centrado (*hero*) y vistas de resultados en 2 columnas (filtros fijos a la izquierda + tarjetas horizontales con portada ampliable y sinopsis).
  - **Tema claro** y **tema oscuro en negro neutro puro** (`#000000`).
  - Filtros por orden (`Order by`), formato (`EPUB`, `PDF`, `MOBI`, `AZW3`), idioma, género, disponibilidad y fuente.
  - Estado de búsqueda, filtros y página sincronizado en la URL.
  - Animaciones CSS suaves respetando `prefers-reduced-motion`.
- **Descargas robustas y concurrentes:**
  - **Múltiples descargas en paralelo** (sin bloqueo global; subcarpeta temporal aislada por job).
  - **Selección múltiple en lote:** elige la carpeta una sola vez y descarga varios libros simultáneamente.
  - **Mini dock flotante** abajo a la izquierda con progreso en vivo (`%`, velocidad, ETA), cancelar y abrir carpeta (`explorer.exe /select,...`).
  - **Progreso en tiempo real** tanto para EpubLibre (`aria2c`) como para LibGen (*streaming*).
  - **Renombrado automático** al formato `Título - Autor.<ext>`.
  - Watchdog de timeout real y limpieza persistente en servidor.
- **Experiencia nativa de Windows:**
  - Ventana propia con **`pywebview` (Microsoft Edge WebView2)** sin consola negra ni navegador externo.
  - **Bandeja del sistema (*tray*)** con `pystray`: cerrar la `X` mantiene las descargas activas en segundo plano.
  - **Notificaciones nativas** cuando una descarga finaliza o falla.
  - **Actualización de catálogo** desde la propia interfaz (`↻ Actualizar`, con modal de progreso) y verificación de nuevas versiones vía GitHub Releases (`GET /api/version`).

---

## Stack técnico

- **Backend:** Python 3.13, FastAPI, Uvicorn, SQLite FTS5, httpx, BeautifulSoup4 / lxml
- **Frontend:** HTML, CSS y JavaScript vanilla (`src/epub_search/static/index.html`, sin Node.js ni *build step*)
- **Escritorio y empaquetado:** pywebview (WebView2), pystray, Pillow, aria2c, PyInstaller, Inno Setup 6
- **CLI:** Typer, Rich

---

## Instalación (usuarios finales — Windows)

1. Descarga `epub-search-Setup.exe` desde la sección **Releases** de este repositorio.
2. Ejecuta el instalador (no requiere Python, `pip`, `aria2c` ni permisos de administrador).
3. Abre **epub-search** desde el Escritorio o Menú Inicio.
4. En el primer arranque, pulsa **`↻ Actualizar`** en la barra superior para descargar e indexar el catálogo local.

*(Al desinstalar, la carpeta de la aplicación se elimina por completo; la base de datos local permanece en `%USERPROFILE%\.epub-search\`.)*

---

## Cómo usar la app (tutorial rápido)

1. **Buscar un libro:** escribe título, autor, género o parte de la sinopsis en el buscador central y pulsa **Enter** (o usa los *chips* rápidos de sugerencias). Por defecto busca en **EpubLibre (local)**, **Español** y **EPUB**.
2. **Filtrar resultados:** usa la columna izquierda para cambiar **Order by** (relevancia, valoración, año, título, autor), **Filetype** (`EPUB`, `PDF`, `MOBI`, `AZW3`), **Language**, **Content / Género**, **Access** y **Source** (local o LibGen).
3. **Ver sinopsis o ampliar portada:**
   - Haz **click en el título** de cualquier libro para abrir su ficha completa con sinopsis, colección/volumen, valoración y páginas.
   - Haz **click en la portada** (en la tarjeta o dentro del modal) para verla en grande.
4. **Explorar por novedades o género:** abre las pestañas **Novedades** o **Géneros** en la barra superior y filtra desde la columna izquierda.
5. **Descargar uno o varios libros:**
   - **Individual:** pulsa **⬇ Descargar**, elige la carpeta destino y listo.
   - **En lote (varios a la vez):** marca las casillas a la izquierda de los libros que quieras y pulsa **⬇ Descargar seleccionados** en la barra inferior — solo eliges la carpeta **una vez**.
   - Sigue el progreso (`%`, velocidad, ETA), cancela o pulsa **Abrir** desde el **mini panel inferior izquierdo** o la pestaña **Descargas**.
   - Todos los archivos se renombran automáticamente a `Título - Autor.<ext>`.
6. **Seguir en segundo plano (tray):** si pulsas la **`X`** mientras baja un libro, la app se minimiza a la bandeja del sistema y te avisa con una **notificación de Windows** al terminar. Para cerrarla por completo, haz click derecho en el ícono del tray → **Salir**.
7. **Mantener el catálogo al día:** pulsa **`↻ Actualizar`** en la barra superior cuando quieras bajar los libros nuevos de EpubLibre.

---

## Desarrollo local

```powershell
git clone https://github.com/JaimeLeonSaenz/epub-search.git
cd epub-search
pip install -e .
```

### Interfaz web con recarga automática
```powershell
epub-search web --reload
```

### Comandos CLI útiles
```powershell
epub-search                                       # menú interactivo
epub-search update --all-languages --include-pending
epub-search find "Andy Weir"
epub-search stats
```

### Recompilar el instalador de Windows
Requiere PyInstaller y Inno Setup 6:
```powershell
.\build_installer.ps1
```
Salida: `dist/installer/epub-search-Setup.exe` (~33.9 MB, incluye `aria2c.EXE` y `static/index.html`).

---

## Licencia

Distribuido bajo la licencia [MIT + No Capture License (MITNC-1.1)](LICENSE) (`LicenseRef-MITNC-1.1`, *source-available*) © 2026 **Jaime León**.
