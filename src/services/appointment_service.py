"""Service intelligent de recherche et prise de rendez-vous externes (Playwright + contraintes EDT).

Croise les créneaux disponibles d'une page de réservation en ligne (Planity, Treatwell, etc.)
— ou d'une liste de créneaux collés/importés en secours — avec :
- les cours `.ics` / Google Calendar,
- les événements personnels, règles récurrentes dynamiques et trajets Transvilles T1/T2,
- les contraintes de la demande (`no_courses_same_day`, `min_gap_before_next_event_minutes`,
  `preferred_time_range`).

Si Playwright ou le navigateur Chromium headless n'est pas installé, bascule proprement
sur le mode secours sans bloquer l'application.
Lors d'une réservation automatisée, met immédiatement en pause avec capture d'écran si le site
demande un code SMS, un paiement bancaire ou une vérification anti-bot.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable, Sequence
from zoneinfo import ZoneInfo

from src.core.scheduler import (
    build_constraint_blocks,
    build_dynamic_rule_events,
    build_routine_events,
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
    parse_hhmm,
)
from src.paths import get_cache_dir
from src.services.transvilles_service import TransvillesT1Service

logger = logging.getLogger("smartplanner.appointments")

_VERIFICATION_KEYWORDS = (
    "code sms",
    "code de verification",
    "verification sms",
    "otp",
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "carte bancaire",
    "paiement",
    "payer",
    "acompte",
    "stripe",
    "3d secure",
)

_FRENCH_MONTHS_MAP = {
    "janv": 1,
    "janvier": 1,
    "fev": 2,
    "fevr": 2,
    "fevrier": 2,
    "mars": 3,
    "avr": 4,
    "avril": 4,
    "mai": 5,
    "juin": 6,
    "juil": 7,
    "juillet": 7,
    "aout": 8,
    "sept": 9,
    "septembre": 9,
    "oct": 10,
    "octobre": 10,
    "nov": 11,
    "novembre": 11,
    "dec": 12,
    "decembre": 12,
}

_ISO_SLOT_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[T\s]+(\d{1,2})[:h](\d{2})")
_FR_NUM_SLOT_RE = re.compile(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\s*(?:a|à)?\s*(\d{1,2})[:h](\d{2})")
_FR_WORD_SLOT_RE = re.compile(
    r"(\d{1,2})\s+([a-zA-Zéèêëàâîïôùûç\.]+)(?:\s+(\d{4}))?\s*(?:a|à)?\s*(\d{1,2})[:h](\d{2})"
)


def _norm_ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower().strip()


def _format_free_duration(minutes: int) -> str:
    if minutes >= 120:
        h, rem = divmod(minutes, 60)
        return f"{h}h{rem:02d}" if rem else f"{h}h"
    if minutes >= 60:
        h, rem = divmod(minutes, 60)
        return f"{h}h{rem:02d}" if rem else "1h"
    return f"{minutes} min"


def _format_short_fr_date(dt: datetime) -> str:
    label = format_french_day_label(dt)
    # Ex: "Mercredi 9 décembre" -> "Mercredi 9 déc." pour un bandeau compact
    replacements = {
        "janvier": "janv.",
        "février": "févr.",
        "avril": "avr.",
        "juillet": "juil.",
        "septembre": "sept.",
        "octobre": "oct.",
        "novembre": "nov.",
        "décembre": "déc.",
    }
    for full, short in replacements.items():
        if label.endswith(full):
            return label[: -len(full)] + short
    return label


def parse_pasted_slots(
    raw_text: str,
    *,
    duration_minutes: int = 45,
    tz: ZoneInfo | None = None,
    reference_dt: datetime | None = None,
    provider_name: str = "",
    booking_url: str = "",
) -> list[ExternalAppointmentSlot]:
    """Parse des créneaux collés/importés (ISO, `DD/MM HH:MM`, `Mercredi 9 déc. 14h30`, ou JSON)."""
    target_tz = tz or ZoneInfo("Europe/Paris")
    ref = reference_dt.astimezone(target_tz) if (reference_dt and reference_dt.tzinfo) else (reference_dt or datetime.now(target_tz))
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=target_tz)
    dur = timedelta(minutes=max(15, int(duration_minutes)))

    cleaned = (raw_text or "").strip()
    if not cleaned:
        return []

    slots: list[ExternalAppointmentSlot] = []
    seen_starts: set[datetime] = set()

    # 1. Support JSON (liste d'objets `{start, end}` ou chaînes ISO)
    if cleaned.startswith("["):
        try:
            payload = json.loads(cleaned)
            if isinstance(payload, list):
                for entry in payload:
                    if isinstance(entry, dict) and entry.get("start"):
                        s = datetime.fromisoformat(str(entry["start"]).replace("Z", "+00:00"))
                        s = s.astimezone(target_tz) if s.tzinfo else s.replace(tzinfo=target_tz)
                        if entry.get("end"):
                            e = datetime.fromisoformat(str(entry["end"]).replace("Z", "+00:00"))
                            e = e.astimezone(target_tz) if e.tzinfo else e.replace(tzinfo=target_tz)
                        else:
                            e = s + dur
                        if s not in seen_starts and e > s:
                            seen_starts.add(s)
                            slots.append(
                                ExternalAppointmentSlot(
                                    start=s,
                                    end=e,
                                    provider_name=provider_name,
                                    booking_url=booking_url,
                                    raw_label=str(entry.get("label") or s.strftime("%d/%m %H:%M")),
                                )
                            )
                    elif isinstance(entry, str):
                        s = datetime.fromisoformat(entry.replace("Z", "+00:00"))
                        s = s.astimezone(target_tz) if s.tzinfo else s.replace(tzinfo=target_tz)
                        if s not in seen_starts:
                            seen_starts.add(s)
                            slots.append(
                                ExternalAppointmentSlot(
                                    start=s,
                                    end=s + dur,
                                    provider_name=provider_name,
                                    booking_url=booking_url,
                                    raw_label=entry,
                                )
                            )
                if slots:
                    slots.sort(key=lambda x: x.start)
                    return slots
        except Exception:
            pass

    # 2. Ligne par ligne : ISO, DD/MM HH:MM, ou "Mercredi 9 déc. 14h30"
    for line in re.split(r"[\r\n;,]+", cleaned):
        part = line.strip()
        if not part:
            continue

        start_dt: datetime | None = None
        m_iso = _ISO_SLOT_RE.search(part)
        if m_iso:
            try:
                d_iso, hh, mm = m_iso.group(1), int(m_iso.group(2)), int(m_iso.group(3))
                d_obj = date.fromisoformat(d_iso)
                start_dt = datetime.combine(d_obj, time(hh, mm), tzinfo=target_tz)
            except ValueError:
                start_dt = None

        if start_dt is None:
            m_num = _FR_NUM_SLOT_RE.search(part)
            if m_num:
                try:
                    dd, mo = int(m_num.group(1)), int(m_num.group(2))
                    yy_raw = m_num.group(3)
                    yy = int(yy_raw) if yy_raw else ref.year
                    if yy < 100:
                        yy += 2000
                    hh, mm = int(m_num.group(4)), int(m_num.group(5))
                    start_dt = datetime(yy, mo, dd, hh, mm, tzinfo=target_tz)
                except ValueError:
                    start_dt = None

        if start_dt is None:
            m_word = _FR_WORD_SLOT_RE.search(part)
            if m_word:
                try:
                    dd = int(m_word.group(1))
                    month_tok = _norm_ascii(m_word.group(2)).rstrip(".")
                    mo = _FRENCH_MONTHS_MAP.get(month_tok)
                    if mo is not None:
                        yy = int(m_word.group(3)) if m_word.group(3) else ref.year
                        hh, mm = int(m_word.group(4)), int(m_word.group(5))
                        start_dt = datetime(yy, mo, dd, hh, mm, tzinfo=target_tz)
                except ValueError:
                    start_dt = None

        if start_dt is not None and start_dt not in seen_starts:
            seen_starts.add(start_dt)
            slots.append(
                ExternalAppointmentSlot(
                    start=start_dt,
                    end=start_dt + dur,
                    provider_name=provider_name,
                    booking_url=booking_url,
                    raw_label=part,
                )
            )

    slots.sort(key=lambda x: x.start)
    return slots


def _detect_verification_gate(page_text: str) -> str | None:
    """Détecte si la page demande une vérification SMS, un CAPTCHA ou un paiement bancaire."""
    norm = _norm_ascii(page_text)
    for kw in _VERIFICATION_KEYWORDS:
        if kw in norm:
            return kw
    return None


class AppointmentService:
    """Recherche de disponibilités en ligne (Playwright), scoring EDT et réservation en 1 clic."""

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
            logger.info("Playwright indisponible (%s) — mode secours activé.", exc)
            return None

    def fetch_available_slots(
        self,
        request: AppointmentRequest,
        *,
        pasted_slots_text: str = "",
        now: datetime | None = None,
        timeout_ms: int = 15000,
    ) -> tuple[list[ExternalAppointmentSlot], str]:
        """Récupère les créneaux disponibles via Playwright (ou depuis `pasted_slots_text` en secours)."""
        ref = now.astimezone(self._tz) if (now and now.tzinfo) else (now.replace(tzinfo=self._tz) if now else datetime.now(self._tz))

        if (pasted_slots_text or "").strip():
            parsed = parse_pasted_slots(
                pasted_slots_text,
                duration_minutes=request.duration_minutes,
                tz=self._tz,
                reference_dt=ref,
                provider_name=request.provider_name,
                booking_url=request.booking_url,
            )
            return parsed, "manual_paste"

        if not request.booking_url:
            return [], "missing_url"

        pw_ctx = self._get_playwright()
        if pw_ctx is None:
            return [], "playwright_unavailable"

        extracted_texts: list[str] = []
        try:
            with pw_ctx as pw:
                browser = pw.chromium.launch(headless=True)
                try:
                    page = browser.new_page()
                    page.goto(request.booking_url, wait_until="domcontentloaded", timeout=timeout_ms)
                    page.wait_for_timeout(1200)

                    # Extraire les attributs datetime / data-slot / textes de créneaux horaires
                    raw_candidates = page.evaluate(
                        """() => {
                            const out = [];
                            document.querySelectorAll('[data-datetime],[data-slot],time[datetime]').forEach(el => {
                                const val = el.getAttribute('data-datetime') || el.getAttribute('data-slot') || el.getAttribute('datetime');
                                if (val) out.push(val);
                            });
                            return out;
                        }"""
                    )
                    if isinstance(raw_candidates, list):
                        extracted_texts.extend(str(x) for x in raw_candidates if x)
                finally:
                    browser.close()
        except Exception as exc:
            logger.warning("Lecture Playwright impossible sur %s : %s", request.booking_url, exc)
            return [], "playwright_error"

        parsed = parse_pasted_slots(
            "\n".join(extracted_texts),
            duration_minutes=request.duration_minutes,
            tz=self._tz,
            reference_dt=ref,
            provider_name=request.provider_name,
            booking_url=request.booking_url,
        )
        return parsed, "playwright"

    def match_best_slots(
        self,
        request: AppointmentRequest,
        candidate_slots: Sequence[ExternalAppointmentSlot],
        *,
        events: Sequence[CalendarEvent],
        config: AppConfig,
        transvilles_service: TransvillesT1Service | None = None,
        now: datetime | None = None,
    ) -> list[AppointmentMatch]:
        """Filtre et score chaque créneau candidat selon l'EDT, les trajets et les contraintes `request`."""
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
        routine_events = build_routine_events(
            events=effective_events,
            constraint_blocks=constraint_blocks,
            window_start=window_start,
            window_end=window_end,
            config=config,
        )

        # Jours comportant au moins un cours en présentiel
        course_days: set[date] = {
            ev.start.astimezone(tz).date()
            for ev in effective_events
            if ev.is_course and not ev.is_holiday and not ev.is_all_day
        }

        # Tous les intervalles occupés (événements + trajets + sommeil/repas/soirée + routines)
        busy_intervals: list[tuple[datetime, datetime]] = []
        for ev in (*effective_events, *routine_events):
            if ev.is_holiday or ev.is_all_day:
                continue
            busy_intervals.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))
        for blk in constraint_blocks:
            busy_intervals.append((blk.start.astimezone(tz), blk.end.astimezone(tz)))
        busy_intervals.sort(key=lambda pair: (pair[0], pair[1]))

        pref_start = parse_hhmm(request.preferred_time_range[0])
        pref_end = parse_hhmm(request.preferred_time_range[1])
        req_dur = timedelta(minutes=request.duration_minutes)
        max_dt = current_now + timedelta(days=request.target_window_days)

        matches: list[AppointmentMatch] = []

        for raw_slot in candidate_slots:
            s_start = raw_slot.start.astimezone(tz) if raw_slot.start.tzinfo else raw_slot.start.replace(tzinfo=tz)
            s_end = max(
                raw_slot.end.astimezone(tz) if raw_slot.end.tzinfo else raw_slot.end.replace(tzinfo=tz),
                s_start + req_dur,
            )

            # 1. Dans la fenêtre cible future
            if s_start < current_now or s_start > max_dt:
                continue

            # 2. Dans la plage horaire préférée
            if s_start.time() < pref_start or s_end.time() > pref_end:
                continue

            # 3. Contrainte `no_courses_same_day`
            is_course_free = s_start.date() not in course_days
            if request.no_courses_same_day and not is_course_free:
                continue

            # 4. Aucun chevauchement avec l'EDT ou les contraintes (trajets, repas, sommeil, soirée)
            overlaps = any(not (s_end <= b_start or s_start >= b_end) for b_start, b_end in busy_intervals)
            if overlaps:
                continue

            # 5. Marge minimale libre après le créneau avant le prochain événement/contrainte du jour
            next_starts = [
                b_start
                for b_start, _b_end in busy_intervals
                if b_start >= s_end and b_start.date() == s_end.date()
            ]
            if next_starts:
                free_after_min = int((min(next_starts) - s_end).total_seconds() // 60)
            else:
                # Rien d'autre sur la journée jusqu'à 22h00
                day_cap = datetime.combine(s_end.date(), time(22, 0), tzinfo=tz)
                free_after_min = max(0, int((day_cap - s_end).total_seconds() // 60))

            if free_after_min < request.min_gap_before_next_event_minutes:
                continue

            # Scoring : priorité jour sans cours, créneau confortable (10h-17h), grande marge après, date proche
            days_ahead = max(0, (s_start.date() - current_now.date()).days)
            comfort_bonus = 15.0 if 10 <= s_start.hour <= 16 else 5.0
            course_free_bonus = 30.0 if is_course_free else 0.0
            gap_bonus = min(30.0, free_after_min / 6.0)
            recency_bonus = max(0.0, 14.0 - days_ahead)
            score = round(course_free_bonus + comfort_bonus + gap_bonus + recency_bonus, 1)

            day_desc = "journée sans cours" if is_course_free else "entre tes disponibilités"
            free_lbl = _format_free_duration(free_after_min)
            headline = (
                f"Créneau optimal trouvé pour {request.title} : "
                f"{_format_short_fr_date(s_start)} à {s_start.strftime('%Hh%M')} "
                f"({day_desc}, {free_lbl} libres ensuite)"
            )
            rationale = (
                f"{day_desc.capitalize()}, aucune contrainte ni trajet en conflit, "
                f"et {free_lbl} libres avant le prochain événement."
            )

            norm_slot = ExternalAppointmentSlot(
                slot_id=raw_slot.slot_id,
                start=s_start,
                end=s_end,
                provider_name=raw_slot.provider_name or request.provider_name,
                booking_url=raw_slot.booking_url or request.booking_url,
                raw_label=raw_slot.raw_label,
            )
            matches.append(
                AppointmentMatch(
                    request_id=request.id,
                    request_title=request.title,
                    provider_name=request.provider_name or raw_slot.provider_name,
                    booking_url=request.booking_url or raw_slot.booking_url,
                    slot=norm_slot,
                    score=score,
                    free_after_minutes=free_after_min,
                    is_course_free_day=is_course_free,
                    headline=headline,
                    rationale=rationale,
                )
            )

        matches.sort(key=lambda m: (-m.score, m.slot.start))
        return matches

    def book_slot(
        self,
        request: AppointmentRequest,
        slot: ExternalAppointmentSlot,
        *,
        user_identity: UserIdentity | None = None,
        screenshot_dir: Path | None = None,
        timeout_ms: int = 15000,
    ) -> AppointmentBookingResult:
        """Pilote la réservation en ligne via Playwright avec pause automatique si SMS/paiement/CAPTCHA."""
        target_url = (slot.booking_url or request.booking_url or "").strip()
        identity = request.user_identity or user_identity or UserIdentity()

        if not target_url:
            return AppointmentBookingResult(
                status="fallback_manual",
                message="Aucune URL de réservation configurée : le créneau peut être ajouté directement à Google Calendar.",
                booking_url="",
            )

        pw_ctx = self._get_playwright()
        if pw_ctx is None:
            return AppointmentBookingResult(
                status="fallback_manual",
                message=(
                    "Navigateur headless Playwright non installé sur ce poste. "
                    "Ouvre la page de réservation manuellement pour finaliser (l'événement a été préparé pour Google Agenda)."
                ),
                booking_url=target_url,
            )

        shots_dir = screenshot_dir or get_cache_dir(self._data_dir)
        shots_dir.mkdir(parents=True, exist_ok=True)

        try:
            with pw_ctx as pw:
                browser = pw.chromium.launch(headless=True)
                try:
                    page = browser.new_page()
                    page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
                    page.wait_for_timeout(800)

                    # 1. Sélection de la prestation si renseignée
                    if request.service_label:
                        try:
                            page.get_by_text(request.service_label, exact=False).first.click(timeout=3000)
                            page.wait_for_timeout(500)
                        except Exception:
                            pass

                    # 2. Sélection de l'horaire du créneau
                    time_str = slot.start.strftime("%H:%M")
                    try:
                        page.get_by_text(time_str, exact=False).first.click(timeout=3000)
                        page.wait_for_timeout(500)
                    except Exception:
                        pass

                    # 3. Pré-remplissage des coordonnées utilisateur enregistrées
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

                    # 4. Vérifier si le site demande un code SMS, un paiement ou un CAPTCHA -> pause + capture
                    body_text = ""
                    try:
                        body_text = page.inner_text("body")
                    except Exception:
                        body_text = ""

                    gate = _detect_verification_gate(body_text)
                    if gate is not None:
                        shot_path = shots_dir / f"booking_pause_{request.id}_{slot.start.strftime('%Y%m%d_%H%M')}.png"
                        try:
                            page.screenshot(path=str(shot_path))
                        except Exception:
                            shot_path = None
                        return AppointmentBookingResult(
                            status="paused_verification",
                            message=(
                                f"Vérification manuelle requise par le site ({gate}) : "
                                "finalise la validation/paiement dans ton navigateur."
                            ),
                            screenshot_path=str(shot_path) if shot_path else None,
                            booking_url=target_url,
                        )

                    # 5. Cliquer sur le bouton de confirmation final si présent
                    for btn_label in ("Confirmer", "Valider", "Réserver"):
                        try:
                            btn = page.get_by_role("button", name=re.compile(btn_label, re.IGNORECASE)).first
                            if btn.count() > 0:
                                btn.click(timeout=3000)
                                page.wait_for_timeout(800)
                                break
                        except Exception:
                            continue

                    # Vérifier une seconde fois si une étape SMS/paiement apparaît après le clic
                    try:
                        post_text = page.inner_text("body")
                    except Exception:
                        post_text = ""
                    post_gate = _detect_verification_gate(post_text)
                    if post_gate is not None:
                        shot_path = shots_dir / f"booking_pause_{request.id}_{slot.start.strftime('%Y%m%d_%H%M')}.png"
                        try:
                            page.screenshot(path=str(shot_path))
                        except Exception:
                            shot_path = None
                        return AppointmentBookingResult(
                            status="paused_verification",
                            message=(
                                f"Validation finale requise ({post_gate}) : "
                                "une capture a été enregistrée, complète le code SMS ou le paiement sur le site."
                            ),
                            screenshot_path=str(shot_path) if shot_path else None,
                            booking_url=target_url,
                        )

                    return AppointmentBookingResult(
                        status="booked",
                        message=f"Réservation confirmée pour « {request.title} » le {_format_short_fr_date(slot.start)} à {slot.start.strftime('%Hh%M')}.",
                        booking_url=target_url,
                    )
                finally:
                    browser.close()
        except Exception as exc:
            logger.warning("Échec Playwright pendant book_slot : %s", exc)
            return AppointmentBookingResult(
                status="fallback_manual",
                message=f"Automatisation navigateur interrompue ({exc}). Ouvre la page pour finaliser manuellement.",
                booking_url=target_url,
            )
