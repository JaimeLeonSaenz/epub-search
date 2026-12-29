# epub-search — Contexto y aprendizajes del proyecto

- **Autor / Editor:** `Jaime León` (`MyAppPublisher` en `installer.iss` y *footer* web).
- **Enfoque de portafolio:** herramienta local de búsqueda, indexación y descarga ordenada de libros electrónicos. **No aloja libros ni archivos.**

## Arquitectura actual
- **Backend:** FastAPI (`src/epub_search/webapp.py`, v`0.5.0`) + SQLite con FTS5 (`library.db` en `%USERPROFILE%\.epub-search\`).
- **Frontend:** HTML/CSS/JS plano separado en `src/epub_search/static/index.html` (sin React/Vite ni `node_modules`).
  - Layout ancho completo estilo WeLib: barra superior fija, inicio centrado (*hero*) y vistas de resultados en 2 columnas (columna izquierda fija de filtros + tarjetas horizontales con portada ampliable y sinopsis).
  - Tema claro por defecto y tema oscuro en **negro neutro puro** (`#000000` / `#0a0a0a` / `#141414`).
  - Búsqueda por defecto: `Source = EpubLibre (local)`, `Language = Español (es)`, `Filetype = EPUB (epub)`.
  - Animaciones CSS suaves (entrada escalonada, cierre de modales, pulso y *shimmer* en descargas activas) respetando `prefers-reduced-motion`.
  - Estado de búsqueda, pestaña, filtros y página sincronizado en la URL (`history.replaceState`).
- **CLI:** Typer + Rich (`src/epub_search/cli.py`), conservado para desarrollo (`epub-search web --reload`, opción `15` en el menú), scraping y actualización.
- **App de escritorio Windows:** `launcher.py` (`pywebview` / Edge WebView2) + `epub_search.spec` (PyInstaller con `console=False`, `aria2c.EXE` y `static/index.html` empaquetados) + `installer.iss` (Inno Setup 6 en español) + `build_installer.ps1`.
  - Salida: `dist/installer/epub-search-Setup.exe` (~33.9 MB), sin requerir Python ni terminal.

## Aprendizajes y trampas resueltas (NO volver a introducir)
1. **Búsqueda local rápida (FTS5):** NO usar la UDF Python `normalize()` en `WHERE`/`CASE` sobre los ~74,790 libros (tardaba 12–20 s y causaba *timeouts*). Usar `books_fts MATCH ...` (`unicode61 remove_diacritics 1`, insensible a tildes, **~14–24 ms**) con *fallback* a `LIKE` nativo.
2. **Errores vacíos en `/api/search`:** `TimeoutError` produce `str(e) == ""`. En backend devolver siempre `f"{type(e).__name__}: {e}" if str(e) else type(e).__name__`; en frontend comprobar `'error' in item` (no `if (item.error)`).
3. **PyInstaller `console=False` + `uvicorn`:** `sys.stdout` y `sys.stderr` son `None` y `uvicorn` falla con `AttributeError: 'NoneType' object has no attribute 'isatty'`. Redirigir ambos a `os.devnull` si son `None` y pasar `log_config=None` a `uvicorn.Config(...)`.
4. **Subprocesos sin consola:** pasar `creationflags=subprocess.CREATE_NO_WINDOW` al lanzar `aria2c` en Windows para evitar parpadeos de consola.
5. **Selector nativo de carpetas congelado:** en modo `frozen`, `launcher.py` expone `--pick-folder <dir>` para abrir `tkinter.filedialog` sin relanzar el servidor.
6. **Íconos y desinstalación en Windows:** copiar `app_icon.ico` a `{app}` y asignarlo con `IconFilename` en los accesos directos (evita caché vieja del ícono de PyInstaller), e incluir `[UninstallDelete] Type: filesandordirs; Name: "{app}"` para limpiar por completo la carpeta al desinstalar (conservando `%USERPROFILE%\.epub-search\`).
7. **Descargas robustas:** sin `_aria2_lock` global — cada descarga usa una subcarpeta temporal `.epub_dl_<job_id>`, soporta **descargas en paralelo**, watchdog de 300 s, cancelación real (`POST /api/download/{job_id}/cancel`), progreso en vivo (EpubLibre vía `aria2c` y LibGen vía *streaming*), limpieza persistente en servidor (`POST /api/downloads/clear`), botón **Abrir carpeta** (`explorer.exe /select,...`) y renombrado automático a **`Título - Autor.<ext>`**.
8. **Modales y z-index:** `#img-modal` debe tener `z-index: 300` (superior a `#book-modal` en `200`) para que la portada ampliada desde la sinopsis siempre quede al frente.
9. **Typer `@app.callback`:** `raise typer.Exit(0)` debe ir **dentro** de `if ctx.invoked_subcommand is None:`; si va fuera, ningún subcomando se ejecuta.
10. **Actualización de catálogo en la web:** botón `↻ Actualizar` conectado a `POST /api/update` y `GET /api/update/status` (con modal de progreso `#update-modal`), más `GET /api/version` para avisos de nueva versión de la app.
11. **Reinicio automático en Inno Setup (`/SILENT`):** `skipifsilent` en `[Run]` impide que la app se vuelva a abrir tras actualizarse in-app. Usar una segunda entrada `[Run]` con `Check: ShouldRelaunch` (`ExpandConstant('{param:relaunch|0}') = '1'`) y pasar `/SILENT /CLOSEAPPLICATIONS /FORCECLOSEAPPLICATIONS /relaunch=1` desde `/api/app/update/install`.
12. **Puerto libre instantáneo y firma por defecto:** en `launcher.py`, usar `socket.bind(("127.0.0.1", port))` en lugar de `connect_ex()` (`~0.7 ms` vs `~1–2 s` en Windows) y `CreateMutexW` + `POST /api/window/show` para instancia única. `build_installer.ps1` firma automáticamente por defecto con `signtool.exe` (`CN=Jaime León`, flag `-NoSign` para omitir).
13. **Nombre limpio en el Panel de control (Inno Setup):** usar `AppVerName={#MyAppName}` en `[Setup]` de `installer.iss` para que en Windows aparezca solo `epub-search` (sin el sufijo `Versión x.x.x`; la versión sigue en la columna *Versión*).
14. **Diagnóstico de torrents en `0%` (`CN` / `SD`):** un torrent de EpubLibre en `0%` con `[METADATA]` y `SD:0` no es un bug de `aria2c`, sino falta de *seeds*. En `webapp.py` se parsean `CN:(\d+)` y `SD:(\d+)` hacia `status_text` y el frontend lo muestra en el mini dock y la pestaña **Descargas** (`0% · Sin seeds aún (CN:5 · SD:0)`). Para esos libros usar `Source = LibGen`.
15. **Botón «Abrir» en Windows:** no usar `subprocess.Popen(["explorer.exe", f"/select,{target}"])`, porque `list2cmdline` envuelve todo el switch en comillas (`"/select,C:\... con espacios.epub"`) y `explorer.exe` abre `Documents` por defecto. En `webapp.py` usar `_open_folder_select_windows()` (`SHOpenFolderAndSelectItems` vía `ctypes`, soporta espacios y comas) con *fallback* a `subprocess.Popen(f'explorer.exe /select,"{target}"')`.

## Puntos clave para documentar en el portafolio
- **Problema:** buscar y descargar libros entre múltiples fuentes requería saltar entre webs con Cloudflare/caídas, usar clientes BitTorrent externos y renombrar archivos manualmente.
- **Solución:** app híbrida (escritorio nativo con `pywebview` + backend FastAPI + CLI con Typer/Rich) que indexa ~74,790 títulos en SQLite FTS5, busca en paralelo en catálogo local y LibGen, gestiona descargas concurrentes con progreso en vivo y entrega archivos limpios listos para Kindle.
- **Stack:** Python 3.13, FastAPI, Uvicorn, SQLite FTS5, httpx, BeautifulSoup/lxml, Typer, Rich, pywebview (WebView2), aria2c, PyInstaller, Inno Setup 6, HTML/CSS/JS vanilla.
- **Resultado medible:** búsqueda local acelerada de ~12 s a ~14–24 ms (**~500×** más rápido) e instalador Windows autocontenido de ~33.9 MB sin dependencias externas.
