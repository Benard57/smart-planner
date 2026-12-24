"""Fixtures partagées pour les tests applicatifs et E2E SmartPlanner."""

from __future__ import annotations

import functools
import http.server
import logging
import socketserver
import threading
from pathlib import Path
from typing import Any, Callable

import pytest

from src.ui.bridge import SmartPlannerBridge

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
WEB_DIR = ROOT_DIR / "src" / "ui" / "web"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    """Serveur statique silencieux pour `src/ui/web` pendant les tests Playwright."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class _ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def reset_smartplanner_logger() -> None:
    """Ferme et détache tous les handlers du logger `smartplanner` (évite toute fuite entre tests)."""
    lg = logging.getLogger("smartplanner")
    for handler in list(lg.handlers):
        try:
            handler.flush()
            handler.close()
        except Exception:
            pass
        lg.removeHandler(handler)


@pytest.fixture
def clean_logger():
    """Garantit un logger `smartplanner` propre avant et après chaque test."""
    reset_smartplanner_logger()
    try:
        yield
    finally:
        reset_smartplanner_logger()


@pytest.fixture(scope="module")
def web_server_url() -> str:
    """Démarre un serveur HTTP local éphémère exposant `src/ui/web`."""
    handler = functools.partial(_QuietHandler, directory=str(WEB_DIR))
    server = _ReusableTCPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, name="e2e-web-server", daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/index.html"
    finally:
        server.shutdown()
        server.server_close()


def _launch_headless_browser(playwright_instance: Any) -> Any:
    """Lance Edge (moteur WebView2 Windows) ou repli Chrome/Chromium ; skip propre si absent."""
    errors: list[str] = []
    for kwargs in (
        {"channel": "msedge", "headless": True},
        {"channel": "chrome", "headless": True},
        {"headless": True},
    ):
        try:
            return playwright_instance.chromium.launch(**kwargs)
        except Exception as exc:
            errors.append(f"{kwargs}: {exc}")
    pytest.skip("Aucun navigateur Playwright (msedge/chrome/chromium) disponible : " + " | ".join(errors))


@pytest.fixture(scope="module")
def e2e_browser():
    """Navigateur headless partagé sur le module UI E2E."""
    playwright_sync = pytest.importorskip(
        "playwright.sync_api",
        reason="Playwright non installé : exécutez `pip install playwright` pour les tests UI E2E.",
    )
    pw = playwright_sync.sync_playwright().start()
    browser = _launch_headless_browser(pw)
    try:
        yield browser
    finally:
        browser.close()
        pw.stop()


@pytest.fixture
def make_ui_session(
    e2e_browser: Any,
    web_server_url: str,
    tmp_path: Path,
    clean_logger: None,
) -> Callable[..., dict[str, Any]]:
    """Fabrique une page Playwright câblée sur une vraie instance `SmartPlannerBridge` isolée."""
    open_contexts: list[Any] = []

    def _factory(
        *,
        precreate_profile: dict[str, Any] | None = None,
        block_osm_tiles: bool = False,
        tile_status: int = 200,
        viewport: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        bridge = SmartPlannerBridge(data_dir=tmp_path)
        if precreate_profile is not None:
            created = bridge.create_profile(precreate_profile)
            assert created["ok"] is True, f"Échec création profil de test : {created}"

        context = e2e_browser.new_context(viewport=viewport or {"width": 1366, "height": 900})
        open_contexts.append(context)
        page = context.new_page()

        tile_patterns = (
            "https://basemaps.cartocdn.com/**",
            "https://tile.openstreetmap.org/**",
        )
        if block_osm_tiles:
            for pattern in tile_patterns:
                page.route(pattern, lambda route: route.abort("internetdisconnected"))
        else:
            # Répond instantanément aux tuiles cartographiques avec un PNG 1x1 déterministe (et statut configurable, ex. 403)
            _TINY_PNG = (
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
                b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
            )
            def _fulfill_tile(route: Any) -> None:
                route.fulfill(
                    status=tile_status,
                    content_type="image/png",
                    headers={"access-control-allow-origin": "*"},
                    body=_TINY_PNG,
                )

            for pattern in tile_patterns:
                page.route(pattern, _fulfill_tile)

        page_errors: list[str] = []
        console_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )

        def _dispatch_bridge(method: str, args: list[Any]) -> Any:
            fn = getattr(bridge, method, None)
            if fn is None or not callable(fn) or method.startswith("_"):
                return {"ok": False, "error": f"Méthode bridge inconnue : {method}"}
            return fn(*args)

        page.expose_function("__sp_bridge_call", _dispatch_bridge)
        page.add_init_script(
            """
            (() => {
              const apiProxy = new Proxy({}, {
                get(_target, prop) {
                  if (typeof prop !== "string" || prop === "then") return undefined;
                  return (...args) => window.__sp_bridge_call(prop, args);
                },
              });
              window.pywebview = { api: apiProxy };
            })();
            """
        )

        page.goto(web_server_url, wait_until="domcontentloaded")
        page.wait_for_function("() => Boolean(window.SmartPlanner && window.SmartPlanner.navigation)")
        # Laisse le bootstrap initial (`get_initial_state`) terminer
        page.wait_for_timeout(350)

        return {
            "page": page,
            "context": context,
            "bridge": bridge,
            "data_dir": tmp_path,
            "page_errors": page_errors,
            "console_errors": console_errors,
        }

    try:
        yield _factory
    finally:
        for ctx in open_contexts:
            try:
                ctx.close()
            except Exception:
                pass
