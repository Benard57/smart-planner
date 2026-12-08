"""Propositions proactives de RDV (institut / esthéticienne) et réservation assistée Playwright."""

from __future__ import annotations

import logging
import re
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable, Sequence
from zoneinfo import ZoneInfo

from src.core.scheduler import (
    build_constraint_blocks,
    build_dynamic_rule_events,
    format_french_day_label,
)
from src.models import (
    AppConfig,
    AppointmentBookingResult,
    AppointmentMatch,
    AppointmentRequest,
    CalendarEvent,
    ExternalAppointmentSlot,
    UserIdentity,
)
from src.paths import get_browser_profile_dir, get_cache_dir
from src.services.appointment_service import (
    AppointmentService,
    _detect_verification_gate,
    _format_short_fr_date,
)
from src.services.transvilles_service import TransvillesT1Service

logger = logging.getLogger("smartplanner.booking_automation")


def _build_proactive_daytime_candidates(
    request: AppointmentRequest,
    *,
    events: Sequence[CalendarEvent],
    config: AppConfig,
    transvilles_service: TransvillesT1Service | None = None,
    now: datetime | None = None,
) -> list[ExternalAppointmentSlot]:
    """Génère des créneaux candidats en journée (mercredi aprèm / vendredi / jours sans cours)
    lorsqu'aucun créneau externe n'a encore été collé ou récupéré.
    """
    tz = config.get_zoneinfo()
    current_now = (
        now.astimezone(tz)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
    )
    window_start = current_now.replace(hour=0, minute=0, second=0, microsecond=0)
    window_end = window_start + timedelta(days=request.target_window_days + 1)

    dynamic_events = build_dynamic_rule_events(
        events=events,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    effective_events = list(events) + dynamic_events
    constraint_blocks = build_constraint_blocks(
        events=effective_events,
        window_start=window_start,
        window_end=window_end,
        config=config,
        transvilles_service=transvilles_service,
    )
    busy: list[tuple[datetime, datetime]] = []
    for ev in effective_events:
        if ev.is_holiday or ev.is_all_day:
            continue
        busy.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))
    for blk in constraint_blocks:
        busy.append((blk.start.astimezone(tz), blk.end.astimezone(tz)))

    course_days = {
        ev.start.astimezone(tz).date()
        for ev in effective_events
        if ev.is_course and not ev.is_holiday and not ev.is_all_day
    }

    dur = timedelta(minutes=request.duration_minutes)
    # Créneaux types en journée (priorité mercredi/vendredi après-midi : 14:30, 15:30, 10:30)
    candidate_hours = (time(14, 30), time(15, 30), time(10, 30), time(16, 0), time(11, 0))
    candidates: list[ExternalAppointmentSlot] = []

    for offset in range(request.target_window_days):
        day = current_now.date() + timedelta(days=offset)
        # Instituts généralement fermés le dimanche
        if day.weekday() == 6:
            continue
        if request.no_courses_same_day and day in course_days:
            continue

        for cand_t in candidate_hours:
            start_dt = datetime.combine(day, cand_t, tzinfo=tz)
            end_dt = start_dt + dur
            if start_dt <= current_now + timedelta(minutes=30):
                continue
            if any(not (end_dt <= bs or start_dt >= be) for bs, be in busy):
                continue
            candidates.append(
                ExternalAppointmentSlot(
                    slot_id=f"proactive-{day.isoformat()}-{cand_t.strftime('%H%M')}",
                    start=start_dt,
                    end=end_dt,
                    provider_name=request.provider_name or "Institut / Esthéticienne",
                    booking_url=request.booking_url,
                    raw_label=f"{format_french_day_label(start_dt)} {cand_t.strftime('%H:%M')}",
                )
            )
    return candidates


def detect_proactive_appointment_proposals(
    requests: Sequence[AppointmentRequest],
    *,
    events: Sequence[CalendarEvent],
    config: AppConfig,
    appointment_service: AppointmentService | None = None,
    transvilles_service: TransvillesT1Service | None = None,
    now: datetime | None = None,
    fetch_external: bool = False,
) -> list[dict[str, Any]]:
    """Croise les créneaux libres en journée sans cours avec les demandes de RDV (esthéticienne, etc.)
    pour afficher des propositions proactives (« Créneau idéal trouvé : Mercredi 14h30 »).

    Par défaut (`fetch_external=False`), n'exécute aucun appel Playwright synchrone lors du
    rafraîchissement de l'agenda afin de ne jamais bloquer l'interface.
    """
    appt_svc = appointment_service or AppointmentService(timezone=config.timezone)
    proposals: list[dict[str, Any]] = []

    for req in requests:
        if req.status == "booked":
            continue

        ext_slots: list[ExternalAppointmentSlot] = []
        source_mode = "proactive_free_day"
        if fetch_external and req.booking_url:
            fetched, mode = appt_svc.fetch_available_slots(req, now=now)
            if fetched:
                ext_slots = fetched
                source_mode = mode

        if not ext_slots:
            ext_slots = _build_proactive_daytime_candidates(
                req,
                events=events,
                config=config,
                transvilles_service=transvilles_service,
                now=now,
            )

        matches: list[AppointmentMatch] = appt_svc.match_best_slots(
            req,
            ext_slots,
            events=events,
            config=config,
            transvilles_service=transvilles_service,
            now=now,
        )
        if not matches:
            continue

        # Favoriser mercredi (2) et vendredi (4) après-midi dans les propositions proactives à score proche
        best = max(
            matches,
            key=lambda m: (
                m.score
                + (6.0 if m.slot.start.weekday() in (2, 4) and 13 <= m.slot.start.hour <= 17 else 0.0)
            ),
        )
        proposals.append(
            {
                "request_id": req.id,
                "request_title": req.title,
                "provider_name": req.provider_name or best.provider_name,
                "service_label": req.service_label or req.title,
                "booking_url": req.booking_url or best.booking_url,
                "headline": f"Créneau idéal trouvé : {_format_short_fr_date(best.slot.start)} à {best.slot.start.strftime('%Hh%M')}",
                "rationale": best.rationale,
                "source_mode": source_mode,
                "is_recurring": req.is_recurring,
                "slot": best.slot.model_dump(mode="json"),
                "match": best.model_dump(mode="json"),
            }
        )

    return proposals


class BookingAutomationService:
    """Automatisation Playwright persistante pour pré-remplir une réservation jusqu'à l'écran final."""

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        timezone: str = "Europe/Paris",
        playwright_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._tz = ZoneInfo(timezone)
        self._playwright_factory = playwright_factory

    def _get_playwright(self) -> Any | None:
        if self._playwright_factory is not None:
            return self._playwright_factory()
        try:
            from playwright.sync_api import sync_playwright

            return sync_playwright()
        except Exception as exc:
            logger.info("Playwright indisponible pour booking_automation (%s).", exc)
            return None

    def assist_booking(
        self,
        request: AppointmentRequest,
        slot: ExternalAppointmentSlot,
        *,
        user_identity: UserIdentity | None = None,
        headless: bool = False,
        screenshot_dir: Path | None = None,
        timeout_ms: int = 15000,
    ) -> AppointmentBookingResult:
        """Ouvre le navigateur (profil persistant), sélectionne la prestation/créneau et pré-remplit les coordonnées
        jusqu'à l'écran de confirmation finale (sans jamais valider un paiement bancaire).
        """
        target_url = (slot.booking_url or request.booking_url or "").strip()
        identity = request.user_identity or user_identity or UserIdentity()
        profile_dir = get_browser_profile_dir(self._data_dir)

        if not target_url:
            return AppointmentBookingResult(
                status="fallback_manual",
                message="Créneau ajouté à Google Agenda (aucune URL de réservation externe configurée).",
                booking_url="",
            )

        pw_ctx = self._get_playwright()
        if pw_ctx is None:
            return AppointmentBookingResult(
                status="fallback_manual",
                message=(
                    "Playwright non installé : ouvre la page du salon pour finaliser la réservation "
                    "(le créneau est déjà ajouté à ton Google Agenda)."
                ),
                booking_url=target_url,
            )

        shots_dir = screenshot_dir or get_cache_dir(self._data_dir)
        shots_dir.mkdir(parents=True, exist_ok=True)
        shot_path = shots_dir / f"booking_assist_{request.id}_{slot.start.strftime('%Y%m%d_%H%M')}.png"

        try:
            with pw_ctx as pw:
                context = pw.chromium.launch_persistent_context(
                    user_data_dir=str(profile_dir),
                    headless=headless,
                )
                try:
                    page = context.pages[0] if getattr(context, "pages", None) else context.new_page()
                    page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
                    page.wait_for_timeout(800)

                    # 1. Sélection de la prestation
                    service_txt = (request.service_label or request.title or "").strip()
                    if service_txt:
                        try:
                            page.get_by_text(service_txt, exact=False).first.click(timeout=3000)
                            page.wait_for_timeout(400)
                        except Exception:
                            pass

                    # 2. Sélection du créneau horaire
                    time_str = slot.start.strftime("%H:%M")
                    try:
                        page.get_by_text(time_str, exact=False).first.click(timeout=3000)
                        page.wait_for_timeout(400)
                    except Exception:
                        pass

                    # 3. Pré-remplissage des coordonnées
                    field_mappings = [
                        (identity.first_name, 'input[name*="first"], input[autocomplete="given-name"]'),
                        (identity.last_name, 'input[name*="last"], input[autocomplete="family-name"]'),
                        (identity.email, 'input[type="email"], input[name*="mail"]'),
                        (identity.phone, 'input[type="tel"], input[name*="phone"], input[name*="tel"]'),
                    ]
                    for val, selector in field_mappings:
                        if not val:
                            continue
                        try:
                            loc = page.locator(selector).first
                            if loc.count() > 0:
                                loc.fill(val, timeout=2000)
                        except Exception:
                            pass

                    # 4. Vérification SMS / paiement / écran final
                    body_text = ""
                    try:
                        body_text = page.inner_text("body")
                    except Exception:
                        body_text = ""

                    gate = _detect_verification_gate(body_text)
                    try:
                        page.screenshot(path=str(shot_path))
                    except Exception:
                        shot_path = None  # type: ignore[assignment]

                    if gate is not None:
                        return AppointmentBookingResult(
                            status="paused_verification",
                            message=(
                                f"Pré-remplissage terminé jusqu'à l'écran final ({gate}) : "
                                "vérifie et valide directement dans la fenêtre ouverte."
                            ),
                            screenshot_path=str(shot_path) if shot_path else None,
                            booking_url=target_url,
                        )

                    # Cliquer pour atteindre l'écran de récapitulatif / confirmation finale si présent
                    for btn_label in ("Continuer", "Suivant", "Réserver"):
                        try:
                            btn = page.get_by_role("button", name=re.compile(btn_label, re.IGNORECASE)).first
                            if btn.count() > 0:
                                btn.click(timeout=2500)
                                page.wait_for_timeout(600)
                                break
                        except Exception:
                            continue

                    return AppointmentBookingResult(
                        status="paused_verification",
                        message=(
                            f"Prestation et créneau ({_format_short_fr_date(slot.start)} à {slot.start.strftime('%Hh%M')}) "
                            "pré-remplis jusqu'à l'écran de confirmation finale."
                        ),
                        screenshot_path=str(shot_path) if shot_path else None,
                        booking_url=target_url,
                    )
                finally:
                    context.close()
        except Exception as exc:
            logger.warning("Échec assist_booking Playwright : %s", exc)
            return AppointmentBookingResult(
                status="fallback_manual",
                message=f"Automatisation navigateur interrompue ({exc}). Ouvre la page manuellement.",
                booking_url=target_url,
            )
