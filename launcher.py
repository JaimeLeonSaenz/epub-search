"""Punto de entrada nativo para epub-search (pywebview / WebView2 + tray + FastAPI).

- Con `--pick-folder <dir>` abre el selector nativo de carpetas y devuelve la ruta.
- Sin argumentos inicia FastAPI en segundo plano, abre la ventana nativa y
  mantiene la app en la bandeja del sistema (tray) al pulsar la X.
"""
import multiprocessing
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path


def _pick_folder(initial: str) -> None:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    folder = filedialog.askdirectory(
        initialdir=initial,
        title="Elegir carpeta de descarga",
    )
    root.destroy()
    if folder:
        print(folder, end="")


def _find_free_port(preferred: int = 8000) -> int:
    for port in (preferred, *range(8001, 8020)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return preferred


def _wait_for_server(host: str, port: int, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex((host, port)) == 0:
                return
        time.sleep(0.08)


def _load_tray_image():
    from PIL import Image, ImageDraw

    candidates = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "app_icon.ico")
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "app_icon.ico")
    candidates.append(Path(__file__).resolve().parent / "app_icon.ico")
    for p in candidates:
        if p.exists():
            try:
                return Image.open(p)
            except Exception:
                pass
    # Fallback simple si no se encuentra el .ico
    img = Image.new("RGBA", (64, 64), (29, 78, 216, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([16, 16, 48, 48], outline=(255, 255, 255, 255), width=4)
    return img


def main() -> None:
    multiprocessing.freeze_support()

    if len(sys.argv) >= 2 and sys.argv[1] == "--pick-folder":
        initial = sys.argv[2] if len(sys.argv) >= 3 else ""
        _pick_folder(initial)
        return

    # Con console=False en PyInstaller (Windows), stdout/stderr son None
    # y uvicorn falla al comprobar isatty() en su formatter por defecto.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    port = _find_free_port(8000)
    url = f"http://127.0.0.1:{port}"

    import uvicorn
    from epub_search.webapp import app, set_notify_callback

    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning", log_config=None
    )
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    _wait_for_server("127.0.0.1", port)

    quitting = {"flag": False}
    tray_ref = {"icon": None}

    try:
        import webview

        window = webview.create_window(
            "epub-search",
            url,
            width=1320,
            height=840,
            min_size=(860, 600),
            background_color="#000000",
        )

        # Intentar iniciar ícono en la bandeja del sistema (tray)
        try:
            import pystray

            def _show_window(icon=None, item=None):
                try:
                    window.show()
                    window.restore()
                except Exception:
                    pass

            def _show_downloads(icon=None, item=None):
                _show_window()
                try:
                    window.evaluate_js(
                        "const btn = document.querySelector('.nav-item[data-tab=\"descargas\"]'); if (btn) btn.click();"
                    )
                except Exception:
                    pass

            def _quit_app(icon=None, item=None):
                quitting["flag"] = True
                server.should_exit = True
                try:
                    if tray_ref["icon"] is not None:
                        tray_ref["icon"].stop()
                except Exception:
                    pass
                try:
                    window.destroy()
                except Exception:
                    pass

            def _on_closing():
                if quitting["flag"]:
                    return True
                try:
                    window.hide()
                except Exception:
                    return True
                try:
                    if tray_ref["icon"] is not None:
                        tray_ref["icon"].notify(
                            "epub-search sigue activo en segundo plano.",
                            "Minimizado a la bandeja",
                        )
                except Exception:
                    pass
                return False

            menu = pystray.Menu(
                pystray.MenuItem("Abrir epub-search", _show_window, default=True),
                pystray.MenuItem("Ver descargas", _show_downloads),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Salir", _quit_app),
            )
            tray = pystray.Icon("epub-search", _load_tray_image(), "epub-search", menu)
            tray_ref["icon"] = tray

            def _notify_user(title: str, message: str):
                try:
                    tray.notify(message, title)
                except Exception:
                    pass

            set_notify_callback(_notify_user)
            window.events.closing += _on_closing

            tray_thread = threading.Thread(target=tray.run, daemon=True)
            tray_thread.start()
        except Exception:
            pass

        webview.start()
    except Exception:
        webbrowser.open(url)
        try:
            while server_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        server.should_exit = True
        try:
            if tray_ref["icon"] is not None:
                tray_ref["icon"].stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
