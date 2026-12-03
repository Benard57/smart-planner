"""Service de planification intelligente via le SDK officiel `google-genai`.

Utilise l'API moderne `client.interactions.create(...)` avec le modèle
`gemini-4-hydrogen` et une sortie JSON strictement contrainte par le schéma
Pydantic `ScheduleProposal`.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Sequence

from google import genai
from pydantic import ValidationError

from src.models import CalendarEvent, EventSource, FreeSlot, ScheduleProposal, TaskInput

logger = logging.getLogger("smartplanner.gemini")

DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
_DEPRECATED_MODEL_PREFIXES = ("gemini-2.5-", "gemini-2.0-", "gemini-1.5-")

_FRENCH_WEEKDAYS = (
    "Lundi",
    "Mardi",
    "Mercredi",
    "Jeudi",
    "Vendredi",
    "Samedi",
    "Dimanche",
)

SYSTEM_INSTRUCTION = """Tu es SmartPlanner, un assistant d'organisation bienveillant et rigoureux pour une étudiante universitaire.
Ta mission : placer des tâches saisies en langage naturel dans les créneaux libres exacts qui te sont fournis.

RÈGLES IMPÉRATIVES :
1. Place chaque tâche UNIQUEMENT à l'intérieur des créneaux libres (`FreeSlot`) fournis dans la liste.
   Pour chaque événement proposé, tu DOIS respecter : `slot.start <= start_iso < end_iso <= slot.end`, et renseigner exactement le `slot_id` correspondant (ex: "S1", "S2").
2. Ne fais JAMAIS chevaucher deux événements proposés. Si tu places deux tâches dans un même créneau libre, respecte la pause minimale indiquée entre elles.
3. Respecte strictement les échéances (ex: « avant jeudi » = terminé au plus tard mercredi soir ou avant le cours/examen mentionné), les durées demandées (ex: « 2h » = 120 minutes) et les priorités (examens/devoirs urgents en premier).
4. Si une tâche est longue (> 2h30) ou si aucun créneau continu ne suffit, découpe-la intelligemment en 2 ou 3 sessions équilibrées numérotées (ex: « Chimie — Fiches (1/2) », « Chimie — Fiches (2/2) »).
5. Privilégie les créneaux confortables (matinée/début d'après-midi pour les révisions exigeantes, fin d'après-midi pour les tâches légères) et évite de surcharger une seule journée si d'autres jours sont libres.
6. Utilise le format ISO 8601 complet AVEC le même décalage horaire que les créneaux fournis (ex: `2026-12-04T14:00:00+01:00`).
7. Si une tâche est impossible à placer dans les créneaux disponibles (ou avant sa date limite), ne force pas un créneau invalide : ajoute-la dans `unscheduled_tasks` avec une explication claire en français.
8. Rédige les champs `title`, `description`, `rationale` et `assistant_summary` en français naturel, concis et encourageant.
"""


class GeminiServiceError(Exception):
    """Erreur générale du service Gemini."""


class MissingApiKeyError(GeminiServiceError):
    """Levée lorsqu'aucune clé API Gemini n'est configurée."""


class GeminiResponseError(GeminiServiceError):
    """Levée lorsque la réponse Gemini est vide, invalide ou échoue."""


def resolve_gemini_model(model_name: str | None) -> str:
    """Garantit l'utilisation d'un modèle Gemini actif (substitue les modèles dépréciés)."""
    cleaned = (model_name or "").strip()
    if not cleaned:
        return DEFAULT_GEMINI_MODEL
    if cleaned.startswith(_DEPRECATED_MODEL_PREFIXES):
        logger.warning(
            "Modèle déprécié '%s' détecté ; bascule automatique vers '%s'.",
            cleaned,
            DEFAULT_GEMINI_MODEL,
        )
        return DEFAULT_GEMINI_MODEL
    return cleaned


def _format_french_day(dt: datetime) -> str:
    weekday = _FRENCH_WEEKDAYS[dt.weekday()]
    return f"{weekday} {dt.strftime('%d/%m/%Y')}"


def _strip_markdown_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


class GeminiSchedulerService:
    """Appelle Gemini (`gemini-4-hydrogen`) pour proposer un placement structuré des tâches."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_GEMINI_MODEL,
        *,
        client: Any | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._model = resolve_gemini_model(model)
        self._client = client

    @property
    def model(self) -> str:
        return self._model

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise MissingApiKeyError(
                "Aucune clé API Gemini n'est configurée. Renseignez-la dans l'onglet Réglages."
            )
        self._client = genai.Client(api_key=self._api_key)
        return self._client

    def build_prompt(
        self,
        *,
        now: datetime,
        tasks: Sequence[TaskInput | str],
        free_slots: Sequence[FreeSlot],
        existing_events: Sequence[CalendarEvent] = (),
        break_minutes: int = 15,
        extra_context_notes: Sequence[str] = (),
    ) -> str:
        """Construit un prompt structuré clair contenant contexte, créneaux libres et tâches."""
        tz_label = str(now.tzinfo) if now.tzinfo else "Europe/Paris"
        lines: list[str] = [
            f"Date et heure actuelles : {_format_french_day(now)} à {now.strftime('%H:%M')} (ISO: {now.isoformat()}, fuseau: {tz_label})",
            f"Pause minimale souhaitée entre deux tâches consécutives dans un même créneau : {break_minutes} minutes.",
            "",
            "=== CRÉNEAUX LIBRES DISPONIBLES (seuls créneaux autorisés) ===",
        ]

        if not free_slots:
            lines.append("(Aucun créneau libre disponible sur la période.)")
        else:
            for slot in free_slots:
                day_str = slot.day_label or _format_french_day(slot.start)
                lines.append(
                    f"- {slot.slot_id} | {day_str} | "
                    f"{slot.start.strftime('%H:%M')} -> {slot.end.strftime('%H:%M')} "
                    f"({slot.duration_minutes} min) | "
                    f"start_iso={slot.start.isoformat()} | end_iso={slot.end.isoformat()}"
                )

        if extra_context_notes:
            lines.extend(["", "=== INDICATIONS IMPORTANTES DE RYTHME & BIEN-ÊTRE ==="])
            for note in extra_context_notes:
                cleaned_note = note.strip()
                if cleaned_note:
                    lines.append(f"- {cleaned_note}")

        if existing_events:
            lines.extend(["", "=== CONTEXTE DU PLANNING EXISTANT (cours & événements déjà pris) ==="])
            for ev in existing_events:
                if ev.is_holiday:
                    tag = "Vacances/Pause"
                elif ev.is_course:
                    tag = f"Cours {ev.course_type.value}" if ev.course_type else "Cours"
                elif ev.source == EventSource.DYNAMIC_RULE:
                    tag = "Récurrent"
                else:
                    tag = "Perso"
                loc_part = f" @ {ev.campus or ev.location}" if (ev.campus or ev.location) else ""
                lines.append(
                    f"- [{tag}] {_format_french_day(ev.start)} "
                    f"{ev.start.strftime('%H:%M')}-{ev.end.strftime('%H:%M')} : {ev.title}{loc_part}"
                )

        lines.extend(["", "=== TÂCHES À PLANIFIER (langage naturel) ==="])
        for idx, item in enumerate(tasks, start=1):
            raw = item.raw_text if isinstance(item, TaskInput) else str(item).strip()
            lines.append(f"{idx}. {raw}")

        lines.extend(
            [
                "",
                "Retourne strictement un objet JSON conforme au schéma ScheduleProposal.",
            ]
        )
        return "\n".join(lines)

    def propose_schedule(
        self,
        *,
        now: datetime,
        tasks: Sequence[TaskInput | str],
        free_slots: Sequence[FreeSlot],
        existing_events: Sequence[CalendarEvent] = (),
        break_minutes: int = 15,
        temperature: float = 0.1,
        extra_context_notes: Sequence[str] = (),
    ) -> ScheduleProposal:
        """Interroge Gemini en sortie JSON structurée pour placer les tâches dans `free_slots`."""
        cleaned_tasks = [
            item if isinstance(item, TaskInput) else TaskInput(raw_text=str(item))
            for item in tasks
            if (item.raw_text.strip() if isinstance(item, TaskInput) else str(item).strip())
        ]
        if not cleaned_tasks:
            return ScheduleProposal(
                proposed_events=[],
                unscheduled_tasks=[],
                assistant_summary="Aucune tâche à planifier.",
            )

        if not free_slots:
            return ScheduleProposal(
                proposed_events=[],
                unscheduled_tasks=[
                    {
                        "task": t.raw_text,
                        "reason": "Aucun créneau libre disponible sur les 7 prochains jours.",
                    }
                    for t in cleaned_tasks
                ],
                assistant_summary="Aucun créneau libre n'a été trouvé sur la période demandée.",
            )

        client = self._get_client()
        prompt = self.build_prompt(
            now=now,
            tasks=cleaned_tasks,
            free_slots=free_slots,
            existing_events=existing_events,
            break_minutes=break_minutes,
            extra_context_notes=extra_context_notes,
        )

        try:
            interaction = client.interactions.create(
                model=self._model,
                system_instruction=SYSTEM_INSTRUCTION,
                input=prompt,
                store=False,
                generation_config={"temperature": temperature},
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": ScheduleProposal.model_json_schema(),
                },
            )
        except Exception as exc:
            raise GeminiResponseError(f"Erreur lors de l'appel à l'API Gemini : {exc}") from exc

        output_text = getattr(interaction, "output_text", None)
        if not output_text or not str(output_text).strip():
            raise GeminiResponseError("L'API Gemini a renvoyé une réponse vide.")

        cleaned_json = _strip_markdown_fences(str(output_text))
        try:
            proposal = ScheduleProposal.model_validate_json(cleaned_json)
        except ValidationError as exc:
            logger.error("Réponse JSON Gemini non conforme au schéma : %s", cleaned_json)
            raise GeminiResponseError(
                f"La réponse de l'assistant IA n'a pas pu être interprétée : {exc}"
            ) from exc

        logger.info(
            "Proposition IA générée (%s) : %d événement(s), %d tâche(s) non placée(s).",
            self._model,
            len(proposal.proposed_events),
            len(proposal.unscheduled_tasks),
        )
        return proposal
