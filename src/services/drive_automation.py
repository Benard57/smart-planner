"""Automatisation du panier de courses récurrentes (Drive / supermarché configurable) via Playwright."""

from __future__ import annotations

import logging
import unicodedata
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import quote_plus

from src.models import (
    AppConfig,
    DriveCartFillResult,
    GroceryItemInput,
    RecurringGroceryItem,
)
from src.paths import get_browser_profile_dir, get_cache_dir

logger = logging.getLogger("smartplanner.drive_automation")

DEFAULT_DRIVE_PROVIDER = "Mon drive (supermarché)"

PROVIDER_URLS: dict[str, str] = {
    "E.Leclerc Drive": "https://www.leclercdrive.fr/",
    "Carrefour Drive": "https://www.carrefour.fr/drive",
    "Auchan Drive": "https://www.auchan.fr/courses-en-ligne",
    "Intermarché Drive": "https://www.intermarche.com/",
    "Courses U": "https://www.coursesu.com/",
    "Chronodrive": "https://www.chronodrive.com/",
}

_LOGIN_KEYWORDS = (
    "se connecter",
    "connexion",
    "mot de passe",
    "identifiant",
    "inloggen",
    "log in",
    "sign in",
    "code sms",
    "scanner le qr",
)


def _norm_provider(provider: str) -> str:
    cleaned = (provider or "").strip()
    low = unicodedata.normalize("NFKD", cleaned.lower())
    low = "".join(ch for ch in low if not unicodedata.combining(ch))
    if "leclerc" in low:
        return "E.Leclerc Drive"
    if "carrefour" in low:
        return "Carrefour Drive"
    if "auchan" in low:
        return "Auchan Drive"
    if "intermarche" in low:
        return "Intermarché Drive"
    if "courses u" in low or "super u" in low or "hyper u" in low:
        return "Courses U"
    if "chronodrive" in low:
        return "Chronodrive"
    return cleaned or DEFAULT_DRIVE_PROVIDER


def prepare_recurring_cart_reminder(
    config: AppConfig,
    *,
    provider: str | None = None,
) -> dict[str, Any]:
    """Prépare la bannière de rappel avant remplissage du panier récurrent (Drive configurable)."""
    enabled_items = [it for it in config.recurring_groceries if it.enabled]
    if not config.recurring_grocery_reminder_enabled or not enabled_items:
        return {
            "ready": False,
            "provider": _norm_provider(provider or config.last_drive_provider or DEFAULT_DRIVE_PROVIDER),
            "items": [],
            "count": 0,
            "message": "",
        }

    if provider:
        target_provider = _norm_provider(provider)
    else:
        counts: dict[str, int] = {}
        for it in enabled_items:
            p = _norm_provider(it.store)
            counts[p] = counts.get(p, 0) + 1
        target_provider = max(counts.items(), key=lambda pair: pair[1])[0]

    provider_items = [
        it for it in enabled_items if _norm_provider(it.store) == target_provider
    ] or enabled_items

    return {
        "ready": True,
        "provider": target_provider,
        "items": [it.model_dump(mode="json") for it in provider_items],
        "count": len(provider_items),
        "message": (
            f"Ta commande récurrente {target_provider} est prête ({len(provider_items)} article(s)) — "
            "veux-tu ajouter quelque chose avant que je remplisse le panier ?"
        ),
    }


def collect_drive_cart_items(
    config: AppConfig,
    *,
    provider: str,
    include_weekly_groceries: bool = True,
    extra_items: Sequence[str | dict[str, Any]] = (),
) -> list[dict[str, str]]:
    """Fusionne les articles récurrents du fournisseur, les articles ponctuels Drive/menu et les ajouts de dernière minute."""
    target_provider = _norm_provider(provider)
    collected: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(name: str, quantity: str = "") -> None:
        clean_name = name.strip()
        if not clean_name:
            return
        key = clean_name.lower()
        if key in seen:
            return
        seen.add(key)
        collected.append({"name": clean_name, "quantity": quantity.strip()})

    for rec in config.recurring_groceries:
        if rec.enabled and _norm_provider(rec.store) == target_provider:
            _add(rec.name, rec.quantity)

    if include_weekly_groceries:
        for item in config.grocery_items:
            if isinstance(item, GroceryItemInput):
                st = _norm_provider(item.store)
                # Inclure les articles du fournisseur ou génériques Drive/menu
                if st == target_provider or "leclerc" in item.store.lower():
                    _add(item.name, item.quantity)

    for extra in extra_items:
        if isinstance(extra, dict):
            _add(str(extra.get("name", "")), str(extra.get("quantity", "")))
        else:
            _add(str(extra))

    return collected


class DriveAutomationService:
    """Service Playwright à profil persistant pour pré-remplir un panier Drive configurable."""

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        playwright_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._playwright_factory = playwright_factory

    def _get_playwright(self) -> Any | None:
        if self._playwright_factory is not None:
            return self._playwright_factory()
        try:
            from playwright.sync_api import sync_playwright

            return sync_playwright()
        except Exception as exc:
            logger.info("Playwright indisponible pour drive_automation (%s).", exc)
            return None

    def fill_drive_cart(
        self,
        provider: str,
        items: Sequence[dict[str, str] | RecurringGroceryItem | GroceryItemInput | str],
        *,
        headless: bool = False,
        timeout_ms: int = 18000,
    ) -> DriveCartFillResult:
        """Ouvre le Drive choisi dans un navigateur persistant et ajoute chaque article au panier.

        S'arrête toujours à l'écran du panier pour le choix du créneau et la validation finale par l'utilisatrice
        (ne soumet jamais le paiement).
        """
        norm_provider = _norm_provider(provider)
        target_url = PROVIDER_URLS.get(
            norm_provider,
            f"https://www.google.com/search?q={quote_plus(norm_provider + ' drive courses en ligne')}",
        )
        profile_dir = get_browser_profile_dir(self._data_dir)
        shots_dir = get_cache_dir(self._data_dir)
        shots_dir.mkdir(parents=True, exist_ok=True)

        normalized_items: list[tuple[str, str]] = []
        for raw in items:
            if isinstance(raw, (RecurringGroceryItem, GroceryItemInput)):
                normalized_items.append((raw.name, raw.quantity))
            elif isinstance(raw, dict):
                name = str(raw.get("name", "")).strip()
                qty = str(raw.get("quantity", "")).strip()
                if name:
                    normalized_items.append((name, qty))
            else:
                txt = str(raw).strip()
                if txt:
                    normalized_items.append((txt, ""))

        if not normalized_items:
            return DriveCartFillResult(
                provider=norm_provider,
                status="failed",
                message="Aucun article à ajouter au panier Drive.",
                profile_dir=str(profile_dir),
                checkout_url=target_url,
            )

        pw_ctx = self._get_playwright()
        if pw_ctx is None:
            return DriveCartFillResult(
                provider=norm_provider,
                status="playwright_unavailable",
                added_items=[],
                missing_items=[name for name, _ in normalized_items],
                message=(
                    f"Playwright n'est pas installé sur ce poste : ouvre {norm_provider} ({target_url}) "
                    "pour ajouter tes articles manuellement."
                ),
                profile_dir=str(profile_dir),
                checkout_url=target_url,
            )

        added_items: list[str] = []
        missing_items: list[str] = []
        shot_path = shots_dir / f"drive_cart_{norm_provider.lower().replace(' ', '_').replace('.', '')}.png"

        try:
            with pw_ctx as pw:
                context = pw.chromium.launch_persistent_context(
                    user_data_dir=str(profile_dir),
                    headless=headless,
                )
                try:
                    page = context.pages[0] if getattr(context, "pages", None) else context.new_page()
                    page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
                    page.wait_for_timeout(1200)

                    # Vérifier si une connexion manuelle est requise (première utilisation du profil persistant)
                    try:
                        body_text = (page.inner_text("body") or "").lower()
                    except Exception:
                        body_text = ""

                    search_selectors = (
                        'input[type="search"]',
                        'input[placeholder*="Recherch"]',
                        'input[placeholder*="Search"]',
                        'input[aria-label*="Recherch"]',
                        'input[name*="search"]',
                        'input[name*="query"]',
                    )

                    search_box = None
                    for sel in search_selectors:
                        try:
                            loc = page.locator(sel).first
                            if loc.count() > 0:
                                search_box = loc
                                break
                        except Exception:
                            continue

                    if search_box is None and any(kw in body_text for kw in _LOGIN_KEYWORDS):
                        try:
                            page.screenshot(path=str(shot_path))
                        except Exception:
                            shot_path = None  # type: ignore[assignment]
                        return DriveCartFillResult(
                            provider=norm_provider,
                            status="paused_login",
                            added_items=[],
                            missing_items=[name for name, _ in normalized_items],
                            message=(
                                f"Connexion {norm_provider} requise : connecte-toi une première fois dans la fenêtre "
                                "ouverte (ta session sera mémorisée dans le profil navigateur), puis relance le remplissage."
                            ),
                            profile_dir=str(profile_dir),
                            checkout_url=target_url,
                            screenshot_path=str(shot_path) if shot_path else None,
                        )

                    for item_name, qty in normalized_items:
                        query = item_name
                        added_ok = False
                        if search_box is not None:
                            try:
                                search_box.fill(query, timeout=3000)
                                search_box.press("Enter")
                                page.wait_for_timeout(900)
                            except Exception:
                                pass

                        add_selectors = (
                            'button[aria-label*="Ajouter"]',
                            'button[data-testid*="add"]',
                            'button:has-text("Ajouter")',
                            'button:has-text("+")',
                        )
                        for add_sel in add_selectors:
                            try:
                                add_btn = page.locator(add_sel).first
                                if add_btn.count() > 0:
                                    add_btn.click(timeout=2500)
                                    page.wait_for_timeout(400)
                                    added_ok = True
                                    break
                            except Exception:
                                continue

                        label = f"{item_name} ({qty})" if qty else item_name
                        if added_ok:
                            added_items.append(label)
                        else:
                            missing_items.append(label)

                    try:
                        page.screenshot(path=str(shot_path))
                    except Exception:
                        shot_path = None  # type: ignore[assignment]

                    return DriveCartFillResult(
                        provider=norm_provider,
                        status="ready_for_checkout",
                        added_items=added_items,
                        missing_items=missing_items,
                        message=(
                            f"Panier {norm_provider} préparé ({len(added_items)} ajouté(s), "
                            f"{len(missing_items)} à vérifier) — choisis ton créneau de retrait/livraison et valide dans le navigateur."
                        ),
                        profile_dir=str(profile_dir),
                        checkout_url=target_url,
                        screenshot_path=str(shot_path) if shot_path else None,
                    )
                finally:
                    context.close()
        except Exception as exc:
            logger.warning("Échec fill_drive_cart (%s) : %s", norm_provider, exc)
            return DriveCartFillResult(
                provider=norm_provider,
                status="failed",
                added_items=added_items,
                missing_items=[name for name, _ in normalized_items],
                message=f"Erreur lors du remplissage du panier {norm_provider} : {exc}",
                profile_dir=str(profile_dir),
                checkout_url=target_url,
            )
