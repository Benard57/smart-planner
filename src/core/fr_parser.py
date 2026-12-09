"""Parseur déterministe français pour événements à heure fixe et deadlines strictes.

Exécuté systématiquement AVANT l'appel Gemini et utilisé par le moteur local de secours :
- Détecte jours de semaine (`lundi`..`dimanche`, `demain`, `aujourd'hui`, `ce week-end`),
  dates (`15/12`), heures simples (`à 18h45`, `14h`), plages horaires (`17h-18h30`, `13h30-17h`)
  et moments (`vendredi soir` -> `20:00–23:00`).
- Règle stricte événement fixe : dès qu'une plage horaire explicite OU (jour + heure/soirée)
  est détecté, retourne `is_fixed_event=True` avec `start` et `end` exacts.
- Règle stricte deadline : détecte `avant jeudi`, `d'ici vendredi`, `pour lundi` et calcule
  la borne maximale stricte (ex. *avant jeudi* = mercredi 21:30).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

MATTEO_GYM_DEFAULT_DURATION_MINUTES = 70
MATTEO_GYM_COMMUTE_MINUTES = 27
MATTEO_GYM_TOTAL_BLOCK_MINUTES = MATTEO_GYM_DEFAULT_DURATION_MINUTES + (2 * MATTEO_GYM_COMMUTE_MINUTES)  # 124 min

_MATTEO_GYM_SYNONYMS_RE = re.compile(
    r"\b(?:"
    r"basic[\s\-]?fit"
    r"|(?:aller\s+a\s+la\s+)?salle\s+de\s+sport"
    r"|aller\s+a\s+la\s+salle"
    r"|muscu(?:lation)?"
    r"|seance\s+(?:de\s+)?sport"
    r")\b",
    re.IGNORECASE,
)

_EXPLICIT_TASK_DURATION_RE = re.compile(
    r"\b(?:\d+\s*h\s*\d{2}|\d+\s*h(?:\b|\s)|(?:\d+\s*(?:min|mn|minutes?|heures?)))\b",
    re.IGNORECASE,
)


def is_matteo_gym_text(text: str | None) -> bool:
    """Reconnaît Basic-Fit et ses équivalents salle de sport/muscu (profil Mattéo)."""
    if not text:
        return False
    norm = "".join(
        ch for ch in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(ch)
    ).lower()
    return bool(_MATTEO_GYM_SYNONYMS_RE.search(norm))


def _has_explicit_duration_hint(text: str) -> bool:
    """Retourne True si une durée explicite (ex. '45 min', '1h30', '2h') est précisée dans le texte."""
    cleaned = _TIME_RANGE_RE.sub("", text)
    cleaned = _TIME_WITH_A_RE.sub("", cleaned)
    return bool(_EXPLICIT_TASK_DURATION_RE.search(cleaned))

_FRENCH_WEEKDAYS: dict[str, int] = {
    "lundi": 0,
    "mardi": 1,
    "mercredi": 2,
    "jeudi": 3,
    "vendredi": 4,
    "samedi": 5,
    "dimanche": 6,
}

# Plages horaires explicites : "17h-18h30", "13h30-17h", "14:00 - 16:30", "de 17h à 18h30"
_TIME_RANGE_RE = re.compile(
    r"\b(?:de\s+)?(\d{1,2})\s*[h:]\s*(\d{2})?\s*(?:-|–|—|[àa])\s*(\d{1,2})\s*[h:]\s*(\d{2})?\b",
    re.IGNORECASE,
)

# Heure simple avec "à" : "à 18h45", "à 14h", "a 9h30", "à 14:30"
_TIME_WITH_A_RE = re.compile(
    r"\b[àa]\s*(\d{1,2})\s*[h:]\s*(\d{2})?\b",
    re.IGNORECASE,
)

# Heure simple sans "à" : "18h45", "14h", "10h30", "14:30" (heure >= 7 pour ne pas confondre avec une durée "1h30" / "2h")
_TIME_BARE_RE = re.compile(
    r"\b(\d{1,2})\s*[h:]\s*(\d{2})?\b",
    re.IGNORECASE,
)

# Date numérique : "15/12" ou "15/12/2026"
_DATE_DM_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")

# Deadline : "avant jeudi", "d'ici vendredi", "pour lundi", "avant le 15/12", "avant demain"
_DEADLINE_RE = re.compile(
    r"\b(avant|d'ici|pour|au\s+plus\s+tard(?:\s+le)?)\s+(?:le\s+)?(aujourd'hui|aujourdhui|demain|apr[eè]s-demain|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\b",
    re.IGNORECASE,
)

# Soirée / moment du soir
_EVENING_WORD_RE = re.compile(
    r"\b(?:soir[eé]e|soir|repas\s+de\s+no[eë]l|d[iî]ner|ap[eé]ro|bar|bo[iî]te|gala|tonus|f[eê]te)\b",
    re.IGNORECASE,
)

_WEEKDAY_RE = re.compile(
    r"\b(lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedFrenchInput:
    """Résultat déterministe du parseur français."""

    raw_text: str
    title: str
    is_fixed_event: bool = False
    start: datetime | None = None
    end: datetime | None = None
    duration_minutes: int | None = None
    is_evening_party: bool = False
    deadline: datetime | None = None
    deadline_date_iso: str | None = None


def _next_weekday(ref_date: date, target_wd: int, *, allow_today: bool = True) -> date:
    delta = (target_wd - ref_date.weekday()) % 7
    if delta == 0 and not allow_today:
        delta = 7
    return ref_date + timedelta(days=delta)


def _resolve_day_token(token: str, ref_date: date, *, allow_today: bool = True) -> date | None:
    low = token.strip().lower()
    if low in ("aujourd'hui", "aujourdhui"):
        return ref_date
    if low == "demain":
        return ref_date + timedelta(days=1)
    if low in ("après-demain", "apres-demain"):
        return ref_date + timedelta(days=2)
    if low in _FRENCH_WEEKDAYS:
        return _next_weekday(ref_date, _FRENCH_WEEKDAYS[low], allow_today=allow_today)
    dm = _DATE_DM_RE.match(low)
    if dm:
        day_v = int(dm.group(1))
        month_v = int(dm.group(2))
        year_v = int(dm.group(3)) if dm.group(3) else ref_date.year
        if year_v < 100:
            year_v += 2000
        try:
            candidate = date(year_v, month_v, day_v)
            if not dm.group(3) and candidate < ref_date - timedelta(days=1):
                candidate = date(year_v + 1, month_v, day_v)
            return candidate
        except ValueError:
            return None
    return None


def _extract_day_date(text: str, ref_date: date) -> tuple[date | None, str]:
    low = text.lower()
    if re.search(r"\bapr[eè]s-demain\b", low):
        return ref_date + timedelta(days=2), "après-demain"
    if re.search(r"\bdemain\b", low):
        return ref_date + timedelta(days=1), "demain"
    if re.search(r"\baujourd'?hui\b", low):
        return ref_date, "aujourd'hui"
    if re.search(r"\bce\s+week-?end\b", low):
        return _next_weekday(ref_date, 5, allow_today=True), "ce week-end"

    dm = _DATE_DM_RE.search(low)
    if dm:
        resolved = _resolve_day_token(dm.group(0), ref_date)
        if resolved is not None:
            return resolved, dm.group(0)

    wd = _WEEKDAY_RE.search(low)
    if wd:
        day_name = wd.group(1).lower()
        return _next_weekday(ref_date, _FRENCH_WEEKDAYS[day_name], allow_today=True), day_name

    return None, ""


def _clean_event_title(raw_text: str) -> str:
    cleaned = _TIME_RANGE_RE.sub("", raw_text)
    cleaned = _TIME_WITH_A_RE.sub("", cleaned)
    cleaned = _DATE_DM_RE.sub("", cleaned)
    cleaned = re.sub(
        r"\b(?:aujourd'?hui|demain|apr[eè]s-demain|ce\s+week-?end|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\b(?:le|du|de|[àa])\s*$", "", cleaned.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,:;-")
    if not cleaned:
        cleaned = raw_text.strip()
    return cleaned[0].upper() + cleaned[1:] if cleaned else raw_text.strip()


def parse_french_datetime(
    raw_text: str,
    *,
    now: datetime,
    profile_id: str = "default",
) -> ParsedFrenchInput:
    """Analyse déterministe d'une saisie française (événement fixe vs tâche avec deadline)."""
    text = str(raw_text or "").strip()
    if not text:
        return ParsedFrenchInput(raw_text="", title="")

    tz = now.tzinfo or ZoneInfo("Europe/Paris")
    ref_date = now.date()
    is_matteo_gym = profile_id == "matteo" and is_matteo_gym_text(text)
    matteo_gym_default_dur = (
        MATTEO_GYM_DEFAULT_DURATION_MINUTES
        if (is_matteo_gym and not _has_explicit_duration_hint(text))
        else None
    )

    # 1. Vérifier d'abord une deadline explicite ("avant jeudi", "d'ici vendredi", "pour lundi")
    dl_match = _DEADLINE_RE.search(text)
    if dl_match:
        prep = dl_match.group(1).strip().lower()
        day_tok = dl_match.group(2).strip().lower()
        target_day = _resolve_day_token(day_tok, ref_date, allow_today=(day_tok in ("aujourd'hui", "aujourdhui")))
        if target_day is not None:
            # "avant jeudi" / "d'ici jeudi" / "pour lundi" -> strictement la veille 21:30
            if prep in ("avant", "pour") and target_day > ref_date:
                bound_day = target_day - timedelta(days=1)
            elif prep == "d'ici" and target_day > ref_date:
                bound_day = target_day - timedelta(days=1)
            else:
                bound_day = target_day
            deadline_dt = datetime.combine(bound_day, time(21, 30), tzinfo=tz)
            return ParsedFrenchInput(
                raw_text=text,
                title=text[0].upper() + text[1:],
                is_fixed_event=False,
                duration_minutes=matteo_gym_default_dur,
                deadline=deadline_dt,
                deadline_date_iso=bound_day.isoformat(),
            )

    # 2. Plage horaire explicite ("17h-18h30", "13h30-17h") -> TOUJOURS un événement fixe
    range_match = _TIME_RANGE_RE.search(text)
    if range_match:
        sh, sm = int(range_match.group(1)), int(range_match.group(2) or "0")
        eh, em = int(range_match.group(3)), int(range_match.group(4) or "0")
        if 0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59:
            ev_day, _ = _extract_day_date(text, ref_date)
            if ev_day is None:
                candidate_start = datetime.combine(ref_date, time(sh, sm), tzinfo=tz)
                ev_day = ref_date if candidate_start >= now else (ref_date + timedelta(days=1))
            start_dt = datetime.combine(ev_day, time(sh, sm), tzinfo=tz)
            end_dt = datetime.combine(ev_day, time(eh, em), tzinfo=tz)
            if end_dt <= start_dt:
                end_dt += timedelta(days=1)
            dur = int((end_dt - start_dt).total_seconds() // 60)
            return ParsedFrenchInput(
                raw_text=text,
                title=_clean_event_title(text),
                is_fixed_event=True,
                start=start_dt,
                end=end_dt,
                duration_minutes=dur,
                is_evening_party=bool(_EVENING_WORD_RE.search(text)) and sh >= 19,
            )

    # 3. Jour détecté + heure simple ("jeudi à 18h45", "jeudi 14h") -> événement fixe (60 min par défaut)
    ev_day, _ = _extract_day_date(text, ref_date)
    if ev_day is not None:
        clock_h: int | None = None
        clock_m: int = 0

        a_match = _TIME_WITH_A_RE.search(text)
        if a_match:
            h_v, m_v = int(a_match.group(1)), int(a_match.group(2) or "0")
            if 0 <= h_v <= 23 and 0 <= m_v <= 59:
                clock_h, clock_m = h_v, m_v
        else:
            for m in _TIME_BARE_RE.finditer(text):
                prefix = text[max(0, m.start() - 12) : m.start()].lower()
                if re.search(r"\b(?:pendant|dur[eé]e|env\.?)\s*$", prefix):
                    continue
                h_v, m_v = int(m.group(1)), int(m.group(2) or "0")
                if 7 <= h_v <= 23 and 0 <= m_v <= 59:
                    clock_h, clock_m = h_v, m_v
                    break

        if clock_h is not None:
            fixed_dur = matteo_gym_default_dur or 60
            start_dt = datetime.combine(ev_day, time(clock_h, clock_m), tzinfo=tz)
            end_dt = start_dt + timedelta(minutes=fixed_dur)
            return ParsedFrenchInput(
                raw_text=text,
                title=_clean_event_title(text),
                is_fixed_event=True,
                start=start_dt,
                end=end_dt,
                duration_minutes=fixed_dur,
                is_evening_party=bool(_EVENING_WORD_RE.search(text)) and clock_h >= 19,
            )

        # 4. Jour + moment du soir / soirée ("soirée repas de Noel vendredi", "vendredi soir") -> 20:00–23:00
        if _EVENING_WORD_RE.search(text):
            start_dt = datetime.combine(ev_day, time(20, 0), tzinfo=tz)
            end_dt = datetime.combine(ev_day, time(23, 0), tzinfo=tz)
            return ParsedFrenchInput(
                raw_text=text,
                title=_clean_event_title(text),
                is_fixed_event=True,
                start=start_dt,
                end=end_dt,
                duration_minutes=180,
                is_evening_party=True,
            )

    return ParsedFrenchInput(
        raw_text=text,
        title=text[0].upper() + text[1:],
        is_fixed_event=False,
        duration_minutes=matteo_gym_default_dur,
    )


def classify_gemini_fallback_reason(error_or_reason: str | Exception) -> str:
    """Transforme une erreur Gemini/Ollama brute en diagnostic court et transparent pour l'utilisatrice."""
    raw = str(error_or_reason or "").strip()
    low = raw.lower()
    if not raw or low in ("mode_instantane", "annule"):
        return "Mode rapide local demandé"
    if "ollama" in low:
        if any(k in low for k in ("timeout", "timed out", "délai", "delai")):
            return "Ollama trop lent (timeout) — placement local utilisé"
        if any(k in low for k in ("introuvable", "not found", "404")):
            return "Modèle Ollama introuvable — lancez ollama pull"
        if any(k in low for k in ("mal form", "non conforme", "json", "vide")):
            return "Réponse Ollama invalide — placement local utilisé"
        return "Ollama indisponible (service local arrêté)"
    if any(k in low for k in ("api_key", "api key", "clé api", "cle api", "missingapikey", "401", "403", "invalid_argument", "permission_denied")):
        return "Clé API manquante ou invalide"
    if any(k in low for k in ("429", "quota", "resource_exhausted", "rate limit", "too many requests")):
        return "Quota dépassé (429)"
    if any(k in low for k in ("404", "not found", "modèle", "model")):
        return "Modèle introuvable"
    if any(k in low for k in ("503", "unavailable", "overloaded")):
        return "Service Gemini indisponible (503)"
    if any(k in low for k in ("402", "payment")):
        return "Crédits API épuisés (402)"
    if any(k in low for k in ("timeout", "timed out", "connection", "network", "dns", "ssl", "socket", "réseau")):
        return "Erreur réseau"
    return raw[:140]
