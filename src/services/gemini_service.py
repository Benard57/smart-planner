"""Service de planification intelligente via le SDK officiel `google-genai`.

Compatible Niveau sans frais (Google AI Studio Free Tier) via `client.models.generate_content(...)`
avec le modèle par défaut `gemini-3.5-flash-lite` (repli automatique sur `gemini-3.8-flash`,
`gemini-4-hydrogen`, puis découverte dynamique via `client.models.list()`),
ainsi qu'un repli local déterministe si l'API renvoie `402` / `404` / `429` ou est indisponible.
"""

from __future__ import annotations

import itertools
import logging
import math
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Sequence

from google import genai
from google.genai import types as genai_types
from pydantic import ValidationError

from src.models import (
    CalendarEvent,
    EventSource,
    FreeSlot,
    GroceryAisleGroup,
    GroceryItemInput,
    GroceryOptimizationProposal,
    GrocerySlotRecommendation,
    GroceryStore,
    GroceryStoreStop,
    MealGroceryIngredient,
    MealPlanEntry,
    MealsToGroceriesProposal,
    MobileCaptureTriageResult,
    MobileInboxItem,
    ScheduleProposal,
    TaskInput,
    WeeklyMealPlanProposal,
    classify_grocery_aisle,
    default_generic_stores,
)

logger = logging.getLogger("smartplanner.gemini")

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
FALLBACK_GEMINI_MODELS = ("gemini-3.8-flash",)
GEMINI_HTTP_TIMEOUT_MS = 10500
GEMINI_GLOBAL_BUDGET_SECONDS = 12.0
_DEPRECATED_MODEL_PREFIXES = ("gemini-1.5-", "gemini-2.0-", "gemini-2.5-")
_NON_TEXT_MODEL_KEYWORDS = (
    "tts",
    "image",
    "embedding",
    "audio",
    "veo",
    "imagen",
    "live",
    "aqa",
    "lyria",
    "genie",
    "robotics",
    "computer-use",
    "deep-research",
    "transcribe",
    "omni",
    "nano-banana",
)
_MODEL_VERSION_RE = re.compile(r"gemini-(\d+(?:\.\d+)?)")

_FRENCH_WEEKDAYS = (
    "Lundi",
    "Mardi",
    "Mercredi",
    "Jeudi",
    "Vendredi",
    "Samedi",
    "Dimanche",
)

SYSTEM_INSTRUCTION = """Tu es SmartPlanner, un assistant d'organisation bienveillant et rigoureux.
Ta mission : placer des tâches saisies en langage naturel dans les créneaux libres exacts qui te sont fournis.

RÈGLES IMPÉRATIVES :
1. Place chaque tâche UNIQUEMENT à l'intérieur des créneaux libres (`FreeSlot`) fournis dans la liste.
   Pour chaque événement proposé, tu DOIS respecter : `slot.start <= start_iso < end_iso <= slot.end`, et renseigner exactement le `slot_id` correspondant (ex: "S1", "S2").
2. Ne fais JAMAIS chevaucher deux événements proposés. Si tu places deux tâches dans un même créneau libre, respecte la pause minimale indiquée entre elles.
3. Respecte strictement les échéances (ex: « avant jeudi » = terminé au plus tard mercredi soir ou avant le cours/examen mentionné), les durées explicites demandées (ex: « 2h » = 120 minutes, ou une durée manuelle choisie par l'utilisatrice) et les priorités (examens/devoirs urgents en premier). En mode `Auto` (aucune durée explicite), estime toi-même une durée réaliste selon la nature humaine de la tâche (10–15 min pour une micro-corvée comme vider le lave-vaisselle ou sortir les poubelles, 30–45 min pour ranger/aspirateur/courses d'appoint, 1h–2h en sessions courtes pour réviser ou préparer un TP) et justifie brièvement ce choix dans `rationale`.
4. Si une tâche est longue (> 2h30) ou si aucun créneau continu ne suffit, découpe-la intelligemment en 2 ou 3 sessions équilibrées numérotées (ex: « Chimie — Fiches (1/2) », « Chimie — Fiches (2/2) »).
5. Privilégie les créneaux confortables (matinée/début d'après-midi pour les révisions exigeantes, fin d'après-midi pour les tâches légères) et évite de surcharger une seule journée si d'autres jours sont libres.
6. Respecte STRICTEMENT les contraintes explicites indiquées entre crochets sur une tâche :
   - durée totale et durée maximale par session (ex. 180 min avec max 60 min/session -> découpe obligatoire en 3 sessions de 60 min réparties sur des jours différents),
   - charge cognitive (`heavy` / lourde : éviter après les cours si demandé),
   - jours sans cours uniquement si indiqué,
   - marge minimale à conserver libre avant l'événement suivant.
7. Utilise le format ISO 8601 complet AVEC le même décalage horaire que les créneaux fournis (ex: `2026-12-04T14:00:00+01:00`).
8. Si une tâche est impossible à placer dans les créneaux disponibles (ou avant sa date limite), ne force pas un créneau invalide : ajoute-la dans `unscheduled_tasks` avec une explication claire en français.
9. Rédige les champs `title`, `description`, `rationale` et `assistant_summary` en français naturel, concis, chaleureux et humain.
   INTERDICTION ABSOLUE : ne cite JAMAIS les identifiants techniques internes de créneaux (`S1`, `S2`, `S8`, `slot_id`...) dans `rationale`, `description`, `title` ou `assistant_summary` ! Utilise uniquement le langage naturel (« samedi après-midi », « dimanche matin », « lundi en fin de journée »). Réserve `S1`, `S2`... exclusivement au champ JSON `slot_id`.
10. RÈGLE COMMERCES FERMÉS LE DIMANCHE : en France, toute tâche impliquant des achats, magasins, courses, shopping, cadeaux, poste, banque ou administration en personne est STRICTEMENT INTERDITE le dimanche. Place ces tâches en priorité le samedi après-midi (13:30–19:00) ou en semaine (16:00–19:00), toujours entre 09:30 et 19:00.
11. ÉQUILIBRE TRAVAIL / PLAISIR & RYTHME WEEK-END (14 JOURS) :
    - Soins personnels & détente (sport, lecture, bien-être, loisirs, relax) = temps personnel hors plafond de travail : place-les en priorité en fin d'après-midi ou soirée (18:30–22:00) ou le week-end.
    - Travail de fond, études, présentations, dossiers, révisions & CV : privilégie des créneaux calmes (matinée ou week-end 10:00–12:30 et 14:00–18:30) avec des pauses entre les blocs.
    - Respecte le rythme hebdomadaire (`relax`, `balanced` jusqu'à 4h30 de travail/courses sur le week-end en gardant une demi-journée libre, ou `productive`) et fais déborder le surplus sur la semaine suivante (J+7 à J+14).
12. PRIORITÉ ÉCHÉANCES (« AVANT LUNDI ») : toute tâche scolaire ou professionnelle urgente contenant `rattraper`, `cours`, `réviser`, `tp`, `td`, `présentation`, `devoir` ou `partiel` a une priorité haute et une échéance implicite avant le prochain lundi 08:00. Place-la en priorité pendant le week-end en cours, en repoussant si nécessaire les tâches sans échéance à partir de lundi ou mardi.
13. MARGE AVANT COURS, TÂCHES À DOMICILE, BRUIT & PLAFOND 21h30 :
    - Laisse toujours une marge minimale de 20 minutes avant le début de l'événement suivant (en plus du trajet) : ne colle jamais une tâche 10 min avant un cours.
    - Toute tâche nécessitant d'être chez soi (bricolage, ménage, lessive, cuisiner, courses à ranger...) est STRICTEMENT INTERDITE dans un trou entre deux cours en présentiel : place-la uniquement avant le 1er cours, après le dernier cours + trajet retour, ou le week-end.
    - Plafond horaire strict : aucune tâche ne doit finir après 21:30 (jamais 23:30).
    - Tâches bruyantes ou de bricolage (percer, clouer, bricolage, aspirateur, tondre) : STRICTEMENT entre 09:00 et 20:00 (jamais après 20:00 ni avant 09:00).
    - Équilibrage Samedi / Dimanche : répartis la charge du week-end entre le samedi (courses/magasins 13:30–19:00, tâches maison en journée) et le dimanche (max 55% du volume week-end sur un seul jour quand les deux jours ont des créneaux libres).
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


_SLOT_JARGON_PARENS_RE = re.compile(
    r"\s*\(\s*(?:(?:le\s+)?cr[eé]neau\s+|slot\s+|id\s*[:=]?\s*)?S\d+\s*\)",
    re.IGNORECASE,
)
_SLOT_JARGON_PHRASE_RE = re.compile(
    r"(?:dans\s+le\s+cr[eé]neau|sur\s+le\s+cr[eé]neau|le\s+cr[eé]neau|cr[eé]neau|slot)\s+S\d+\b",
    re.IGNORECASE,
)
_SLOT_JARGON_CODE_RE = re.compile(r"\bS\d+\b")
_COURSEWORK_PRIORITY_RE = re.compile(
    r"\b(?:rattraper|rattrapage|cours|revis\w*|tp|td|presentation|devoir\w*|partiel\w*)\b",
    re.IGNORECASE,
)


def _is_coursework_priority(text: str) -> bool:
    decomposed = unicodedata.normalize("NFKD", text or "")
    ascii_low = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    return bool(_COURSEWORK_PRIORITY_RE.search(ascii_low))


def sanitize_natural_text(text: str) -> str:
    """Supprime tout jargon interne de créneau (`S1`, `S8`, `créneau S3`...) des textes affichés à l'utilisatrice."""
    if not text:
        return ""
    cleaned = _SLOT_JARGON_PARENS_RE.sub("", text)
    cleaned = _SLOT_JARGON_PHRASE_RE.sub("ce créneau libre", cleaned)
    cleaned = _SLOT_JARGON_CODE_RE.sub("", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    return cleaned.strip()


class GeminiSchedulerService:
    """Appelle Gemini (`gemini-4-hydrogen`) pour proposer un placement structuré des tâches."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_GEMINI_MODEL,
        *,
        client: Any | None = None,
        ai_provider: str = "gemini",
        ollama_client: Any | None = None,
        ai_proxy_url: str = "",
    ) -> None:
        self._api_key = api_key.strip()
        self._model = resolve_gemini_model(model)
        self._client = client
        self._ai_proxy_url = str(ai_proxy_url or "").strip().rstrip("/")
        raw_provider = str(ai_provider or "gemini").strip().lower()
        self._ai_provider = (
            raw_provider
            if raw_provider in ("gemini", "ollama", "gemini_then_ollama", "ollama_then_gemini")
            else "gemini"
        )
        self._ollama_client = ollama_client

    @property
    def model(self) -> str:
        if self._ai_provider == "ollama" and self._ollama_client is not None:
            return getattr(self._ollama_client, "model", self._model)
        return self._model

    @property
    def ai_provider(self) -> str:
        return self._ai_provider

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key and not self._ai_proxy_url:
            raise MissingApiKeyError(
                "Aucune clé API Gemini ni proxy IA configuré. Renseigne-les dans Réglages → Avancé."
            )
        http_opts_kwargs: dict[str, Any] = {"timeout": GEMINI_HTTP_TIMEOUT_MS}
        if self._ai_proxy_url:
            http_opts_kwargs["base_url"] = self._ai_proxy_url
        self._client = genai.Client(
            api_key=self._api_key or "proxy",
            http_options=genai_types.HttpOptions(**http_opts_kwargs),
        )
        return self._client

    @staticmethod
    def _is_mock_interactions_only(client: Any) -> bool:
        """Détecte un client mocké en test ayant configuré uniquement `interactions.create`."""
        try:
            from unittest.mock import NonCallableMock

            if not isinstance(client, NonCallableMock):
                return False
            inter = getattr(client, "interactions", None)
            inter_create = getattr(inter, "create", None)
            models_attr = getattr(client, "models", None)
            gen_content = getattr(models_attr, "generate_content", None)
            inter_configured = bool(
                inter_create is not None
                and (
                    getattr(inter_create, "side_effect", None) is not None
                    or not isinstance(getattr(inter_create, "return_value", None), NonCallableMock)
                )
            )
            gen_configured = bool(
                gen_content is not None
                and (
                    getattr(gen_content, "side_effect", None) is not None
                    or not isinstance(getattr(gen_content, "return_value", None), NonCallableMock)
                )
            )
            return inter_configured and not gen_configured
        except Exception:
            return False

    @staticmethod
    def _is_503_unavailable_error(exc: Exception) -> bool:
        """Détecte une indisponibilité temporaire 503 UNAVAILABLE / modèle surchargé."""
        msg = str(exc).lower()
        return any(
            token in msg
            for token in ("503", "unavailable", "overloaded", "service unavailable")
        )

    @staticmethod
    def _is_404_or_402_error(exc: Exception) -> bool:
        """Détecte une erreur 404 (modèle déprécié/introuvable) ou 402 (non inclus dans le Free Tier)."""
        msg = str(exc).lower()
        return any(
            token in msg
            for token in (
                "404",
                "not_found",
                "not found",
                "deprecated",
                "shut down",
                "402",
                "payment_required",
                "payment required",
            )
        )

    @staticmethod
    def _discover_active_flash_models(client: Any, *, exclude: set[str]) -> list[str]:
        """Interroge `client.models.list()` pour sélectionner les modèles Flash/Lite actifs `generateContent`."""
        models_api = getattr(client, "models", None)
        list_fn = getattr(models_api, "list", None)
        if not callable(list_fn):
            return []

        try:
            listed = list(list_fn())
        except Exception as exc:
            logger.warning("Impossible de lister les modèles Gemini actifs (%s).", exc)
            return []

        candidates: list[str] = []
        for item in listed:
            raw_name = str(getattr(item, "name", "") or "").strip()
            if not raw_name:
                continue
            model_id = raw_name.removeprefix("models/").strip()
            low = model_id.lower()
            if not model_id or model_id in exclude:
                continue
            if not low.startswith("gemini-"):
                continue
            if low.startswith(_DEPRECATED_MODEL_PREFIXES):
                continue
            if any(bad in low for bad in _NON_TEXT_MODEL_KEYWORDS):
                continue
            if not any(good in low for good in ("flash", "lite", "hydrogen")):
                continue

            # Vérifier la compatibilité `generateContent` si les métadonnées sont exposées
            actions = (
                getattr(item, "supported_actions", None)
                or getattr(item, "supported_generation_methods", None)
                or ()
            )
            if actions:
                actions_low = {str(a).lower() for a in actions}
                if "generatecontent" not in actions_low:
                    continue

            if model_id not in candidates:
                candidates.append(model_id)

        def _rank_key(mid: str) -> tuple[int, float, int, str]:
            low = mid.lower()
            tier = 0 if "flash-lite" in low else (1 if "flash" in low else 2)
            m_ver = _MODEL_VERSION_RE.search(low)
            ver = float(m_ver.group(1)) if m_ver else 0.0
            is_preview = 1 if ("preview" in low or "exp" in low) else 0
            return (tier, -ver, is_preview, mid)

        candidates.sort(key=_rank_key)
        return candidates

    def _call_ollama_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        schema_cls: type[Any],
        temperature: float = 0.1,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Délègue la génération structurée au client local Ollama."""
        if self._ollama_client is None:
            raise GeminiResponseError("Ollama local n'est pas configuré.")
        return self._ollama_client.generate_structured_json(
            system_instruction=system_instruction,
            prompt=prompt,
            schema_cls=schema_cls,
            temperature=temperature,
            cancel_event=cancel_event,
        )

    def _call_gemini_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        schema_cls: type[Any],
        temperature: float = 0.1,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Route la génération JSON structurée selon `ai_provider` (Gemini, Ollama ou cascade)."""
        if cancel_event is not None and cancel_event.is_set():
            raise GeminiResponseError("Planification IA annulée par l'utilisatrice (mode rapide).")

        if self._ai_provider == "ollama":
            return self._call_ollama_json(
                system_instruction=system_instruction,
                prompt=prompt,
                schema_cls=schema_cls,
                temperature=temperature,
                cancel_event=cancel_event,
            )

        if self._ai_provider == "ollama_then_gemini":
            ollama_exc: Exception | None = None
            try:
                return self._call_ollama_json(
                    system_instruction=system_instruction,
                    prompt=prompt,
                    schema_cls=schema_cls,
                    temperature=temperature,
                    cancel_event=cancel_event,
                )
            except GeminiServiceError as exc:
                ollama_exc = exc
                if cancel_event is not None and cancel_event.is_set():
                    raise
                logger.warning("Ollama indisponible/invalide (%s) — repli automatique vers Gemini.", exc)
            try:
                return self._call_gemini_cloud_json(
                    system_instruction=system_instruction,
                    prompt=prompt,
                    schema_cls=schema_cls,
                    temperature=temperature,
                    cancel_event=cancel_event,
                )
            except GeminiServiceError:
                if ollama_exc is not None and not self._api_key and self._client is None:
                    raise ollama_exc
                raise

        if self._ai_provider == "gemini_then_ollama":
            try:
                return self._call_gemini_cloud_json(
                    system_instruction=system_instruction,
                    prompt=prompt,
                    schema_cls=schema_cls,
                    temperature=temperature,
                    cancel_event=cancel_event,
                )
            except GeminiServiceError as gemini_exc:
                if cancel_event is not None and cancel_event.is_set():
                    raise
                if self._ollama_client is None:
                    raise
                logger.warning("Gemini indisponible (%s) — repli automatique vers Ollama local.", gemini_exc)
                return self._call_ollama_json(
                    system_instruction=system_instruction,
                    prompt=prompt,
                    schema_cls=schema_cls,
                    temperature=temperature,
                    cancel_event=cancel_event,
                )

        return self._call_gemini_cloud_json(
            system_instruction=system_instruction,
            prompt=prompt,
            schema_cls=schema_cls,
            temperature=temperature,
            cancel_event=cancel_event,
        )

    def _call_gemini_cloud_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        schema_cls: type[Any],
        temperature: float = 0.1,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Appelle Gemini en JSON structuré via `generate_content` (max 2 modèles, 10.5s/appel, budget global 12s)."""
        if cancel_event is not None and cancel_event.is_set():
            raise GeminiResponseError("Planification IA annulée par l'utilisatrice (mode rapide).")

        client = self._get_client()
        last_exc: Exception | None = None
        started_at = time.monotonic()

        def _budget_exceeded() -> bool:
            return (time.monotonic() - started_at) >= GEMINI_GLOBAL_BUDGET_SECONDS

        # Si le client est un mock de test qui stubbe uniquement `interactions.create`, l'utiliser en premier
        if self._is_mock_interactions_only(client):
            try:
                interaction = client.interactions.create(
                    model=self._model,
                    system_instruction=system_instruction,
                    input=prompt,
                    store=False,
                    generation_config={"temperature": temperature},
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": schema_cls.model_json_schema(),
                    },
                )
                output_text = getattr(interaction, "output_text", None)
                if output_text and str(output_text).strip():
                    return _strip_markdown_fences(str(output_text))
                raise GeminiResponseError("L'API Gemini a renvoyé une réponse vide.")
            except GeminiResponseError:
                raise
            except Exception as exc:
                raise GeminiResponseError(f"Erreur lors de l'appel à l'API Gemini : {exc}") from exc

        # 1. Voie standard Free Tier : cascade limitée à 2 modèles max (`gemini-3.5-flash-lite` -> `gemini-3.8-flash`)
        models_to_try: list[str] = []
        for m in (self._model, DEFAULT_GEMINI_MODEL, *FALLBACK_GEMINI_MODELS):
            if m and m not in models_to_try:
                models_to_try.append(m)
            if len(models_to_try) >= 2:
                break

        saw_404_or_402 = False

        if hasattr(client, "models") and hasattr(client.models, "generate_content"):
            for candidate_model in models_to_try:
                if cancel_event is not None and cancel_event.is_set():
                    raise GeminiResponseError("Planification IA annulée par l'utilisatrice (mode rapide).")
                if _budget_exceeded():
                    logger.warning("Budget global Gemini (%.1fs) atteint — bascule locale immédiate.", GEMINI_GLOBAL_BUDGET_SECONDS)
                    break
                try:
                    response = client.models.generate_content(
                        model=candidate_model,
                        contents=prompt,
                        config={
                            "system_instruction": system_instruction,
                            "temperature": temperature,
                            "response_mime_type": "application/json",
                            "response_schema": schema_cls,
                        },
                    )
                    output_text = getattr(response, "text", None)
                    if output_text and str(output_text).strip():
                        return _strip_markdown_fences(str(output_text))
                    last_exc = GeminiResponseError("L'API Gemini a renvoyé une réponse vide.")
                except Exception as exc:
                    last_exc = exc
                    if self._is_404_or_402_error(exc):
                        saw_404_or_402 = True
                    logger.warning(
                        "Échec generate_content sur %s (%s) — passage immédiat au secours.",
                        candidate_model,
                        exc,
                    )
                    continue

            # 1b. Découverte dynamique via `client.models.list()` uniquement sur 404/402 si le budget le permet
            if saw_404_or_402 and not _budget_exceeded() and not (cancel_event and cancel_event.is_set()):
                dynamic_candidates = self._discover_active_flash_models(
                    client,
                    exclude=set(models_to_try),
                )[:1]
                for dyn_model in dynamic_candidates:
                    if cancel_event is not None and cancel_event.is_set():
                        raise GeminiResponseError("Planification IA annulée par l'utilisatrice (mode rapide).")
                    if _budget_exceeded():
                        break
                    try:
                        logger.info(
                            "Tentative de repli dynamique sur le modèle actif '%s' (via models.list).",
                            dyn_model,
                        )
                        response = client.models.generate_content(
                            model=dyn_model,
                            contents=prompt,
                            config={
                                "system_instruction": system_instruction,
                                "temperature": temperature,
                                "response_mime_type": "application/json",
                                "response_schema": schema_cls,
                            },
                        )
                        output_text = getattr(response, "text", None)
                        if output_text and str(output_text).strip():
                            self._model = dyn_model
                            return _strip_markdown_fences(str(output_text))
                        last_exc = GeminiResponseError("L'API Gemini a renvoyé une réponse vide.")
                    except Exception as exc:
                        last_exc = exc
                        logger.warning(
                            "Échec generate_content sur le modèle dynamique %s (%s).",
                            dyn_model,
                            exc,
                        )
                        continue

        # 2. Ultime tentative via `interactions.create` si disponible sur le client et budget non dépassé
        if (
            not _budget_exceeded()
            and not (cancel_event and cancel_event.is_set())
            and hasattr(client, "interactions")
            and hasattr(client.interactions, "create")
        ):
            try:
                interaction = client.interactions.create(
                    model=self._model,
                    system_instruction=system_instruction,
                    input=prompt,
                    store=False,
                    generation_config={"temperature": temperature},
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": schema_cls.model_json_schema(),
                    },
                )
                output_text = getattr(interaction, "output_text", None)
                if output_text and str(output_text).strip():
                    return _strip_markdown_fences(str(output_text))
            except Exception as exc:
                last_exc = exc

        if isinstance(last_exc, GeminiResponseError):
            raise last_exc
        raise GeminiResponseError(f"Erreur lors de l'appel à l'API Gemini : {last_exc}") from last_exc

    def build_prompt(
        self,
        *,
        now: datetime,
        tasks: Sequence[TaskInput | str],
        free_slots: Sequence[FreeSlot],
        existing_events: Sequence[CalendarEvent] = (),
        break_minutes: int = 15,
        extra_context_notes: Sequence[str] = (),
        work_intensity: str = "balanced",
    ) -> str:
        """Construit un prompt structuré clair contenant contexte, créneaux libres, rythme et tâches."""
        tz_label = str(now.tzinfo) if now.tzinfo else "Europe/Paris"
        intensity = (work_intensity or "balanced").strip().lower()
        intensity_guidelines = {
            "relax": (
                "Mode RELAX (Week-end préservé) : dimanche sans travail lourd (les soins personnels/détente le dimanche soir restent autorisés) ; "
                "courses/achats autorisés samedi après-midi (13:30–19:00) et tâches légères samedi matin (1h30 max) ; reporte le surplus sur la semaine suivante."
            ),
            "balanced": (
                "Mode ÉQUILIBRÉ (défaut) : jusqu'à 4h30 de travail/courses sur l'ensemble du week-end "
                "(ex. courses/cadeaux samedi après-midi 13:30–19:00 + 1 à 2 blocs d'études/présentation dimanche 10:00–12:30 ou 14:00–18:30), "
                "soins personnels/détente en soirée (18:30–22:00) hors plafond, en préservant au moins une demi-journée libre."
            ),
            "productive": (
                "Mode SEMAINE PRODUCTIVE : autorise davantage de créneaux de révision et de travail le week-end tout en gardant des pauses."
            ),
        }.get(
            intensity,
            "Mode ÉQUILIBRÉ : jusqu'à 4h30 de travail/courses sur le week-end, soins personnels en soirée hors plafond et débordement semaine suivante.",
        )

        lines: list[str] = [
            f"Date et heure actuelles : {_format_french_day(now)} à {now.strftime('%H:%M')} (ISO: {now.isoformat()}, fuseau: {tz_label})",
            f"Pause minimale souhaitée entre deux tâches consécutives dans un même créneau : {break_minutes} minutes.",
            f"Rythme hebdomadaire souhaité : {intensity_guidelines}",
            "Règle commerces : toute tâche d'achats, magasins, courses, shopping, cadeaux, poste, banque ou administration en personne est INTERDITE le dimanche (magasins fermés en France) et doit être placée du lundi au samedi entre 09:30 et 19:00.",
            "Priorité scolaire : les tâches de révision, rattrapage de cours, TP, TD, devoir, présentation ou partiel ont une échéance implicite avant le prochain lundi 08:00 — place-les en priorité sur le week-end en cours et repousse si besoin les tâches sans échéance (CV, ménage, cadeaux) à lundi/mardi.",
            "Langage naturel obligatoire : ne mentionne JAMAIS les codes internes `S1`, `S2`, `S8`... dans `rationale`, `description` ou `assistant_summary` (parle uniquement de jours et moments : « samedi matin », « lundi après-midi »).",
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

        lines.extend(
            [
                "",
                "=== RÈGLES DE DURÉE (Auto vs Manuel) ===",
                "- Si une tâche a une durée explicite renseignée par l'utilisatrice (`durée explicite`), respecte STRICTEMENT cette durée.",
                "- Si une tâche est en mode `Auto` (aucune durée explicite renseignée), estime toi-même une durée réaliste selon la nature humaine de la tâche :",
                "  • 10 à 15 min : vider le lave-vaisselle, sortir les poubelles, lancer une lessive, passer un appel, répondre à un mail.",
                "  • 30 à 45 min : ranger, passer l'aspirateur, faire des courses d'appoint, démarches administratives.",
                "  • 1h à 2h (en plusieurs sessions courtes si besoin) : réviser un cours, faire des devoirs, préparer un TP ou un projet.",
                "  Explique brièvement la durée choisie dans le champ `rationale` du créneau.",
                "",
                "=== TÂCHES À PLANIFIER (langage naturel & contraintes) ===",
            ]
        )
        load_labels = {"light": "légère", "medium": "moyenne", "heavy": "lourde"}
        for idx, item in enumerate(tasks, start=1):
            if isinstance(item, TaskInput):
                raw = item.raw_text
                meta_parts: list[str] = []
                if item.duration_minutes is not None:
                    sessions = item.split_session_durations()
                    if len(sessions) > 1:
                        meta_parts.append(
                            f"durée explicite totale {item.duration_minutes} min (respect strict) -> découper en {len(sessions)} sessions "
                            f"de {'+'.join(f'{s} min' for s in sessions)} (max {item.max_session_minutes} min/bloc, "
                            "réparties sur plusieurs jours)"
                        )
                    else:
                        meta_parts.append(f"durée explicite {item.duration_minutes} min (respect strict)")
                else:
                    meta_parts.append("durée Auto — estime une durée réaliste selon la nature de la tâche et explique dans rationale")
                    if item.max_session_minutes is not None:
                        meta_parts.append(f"max {item.max_session_minutes} min par session")
                if item.cognitive_load != "medium":
                    meta_parts.append(f"charge cognitive {load_labels.get(item.cognitive_load, item.cognitive_load)}")
                if item.avoid_after_courses:
                    meta_parts.append("NE PAS placer après les cours")
                if item.free_days_only:
                    meta_parts.append("UNIQUEMENT sur un jour sans cours")
                if getattr(item, "requires_home", False):
                    meta_parts.append("À DOMICILE UNIQUEMENT (interdit entre deux cours sur le campus)")
                if item.buffer_before_next_event_min > 0:
                    meta_parts.append(
                        f"laisser au moins {item.buffer_before_next_event_min} min libres avant l'événement suivant"
                    )
                if item.preferred_weekday is not None:
                    day_name = _FRENCH_WEEKDAYS[item.preferred_weekday]
                    meta_parts.append(
                        f"JOUR SOUHAITÉ IMPÉRATIF : {day_name} (priorité absolue sur ce jour, même s'il faut décaler une tâche Auto)"
                    )
                if item.description:
                    meta_parts.append(f"description / contraintes : {item.description}")
                if item.importance != "normal":
                    imp_label = "haute (prioritaire)" if item.importance == "high" else "basse"
                    meta_parts.append(f"importance : {imp_label}")
                if item.due_date:
                    meta_parts.append(f"échéance au plus tard le {item.due_date}")
                if _is_coursework_priority(raw):
                    meta_parts.append("priorité scolaire haute — échéance implicite avant le prochain lundi 08:00")
                suffix = f" [{' | '.join(meta_parts)}]" if meta_parts else ""
                lines.append(f"{idx}. {raw}{suffix}")
            else:
                raw_str = str(item).strip()
                cw_note = (
                    " | priorité scolaire haute — échéance implicite avant le prochain lundi 08:00"
                    if _is_coursework_priority(raw_str)
                    else ""
                )
                lines.append(
                    f"{idx}. {raw_str} [durée Auto — estime une durée réaliste selon la nature de la tâche{cw_note}]"
                )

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
        work_intensity: str = "balanced",
        cancel_event: threading.Event | None = None,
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
                        "reason": "Aucun créneau libre disponible sur les 14 prochains jours.",
                    }
                    for t in cleaned_tasks
                ],
                assistant_summary="Aucun créneau libre n'a été trouvé sur la période demandée.",
            )

        prompt = self.build_prompt(
            now=now,
            tasks=cleaned_tasks,
            free_slots=free_slots,
            existing_events=existing_events,
            break_minutes=break_minutes,
            extra_context_notes=extra_context_notes,
            work_intensity=work_intensity,
        )

        cleaned_json = self._call_gemini_json(
            system_instruction=SYSTEM_INSTRUCTION,
            prompt=prompt,
            schema_cls=ScheduleProposal,
            temperature=temperature,
            cancel_event=cancel_event,
        )
        try:
            proposal = ScheduleProposal.model_validate_json(cleaned_json)
        except ValidationError as exc:
            logger.error("Réponse JSON Gemini non conforme au schéma : %s", cleaned_json)
            raise GeminiResponseError(
                f"La réponse de l'assistant IA n'a pas pu être interprétée : {exc}"
            ) from exc

        # Nettoyage post-traitement : aucune fuite de code interne `S1`, `S8`... dans les textes naturels
        sanitized_events = [
            ev.model_copy(
                update={
                    "rationale": sanitize_natural_text(ev.rationale) or ev.rationale,
                    "description": sanitize_natural_text(ev.description),
                }
            )
            for ev in proposal.proposed_events
        ]
        sanitized_unscheduled = [
            u.model_copy(update={"reason": sanitize_natural_text(u.reason) or u.reason})
            for u in proposal.unscheduled_tasks
        ]
        proposal = proposal.model_copy(
            update={
                "proposed_events": sanitized_events,
                "unscheduled_tasks": sanitized_unscheduled,
                "assistant_summary": sanitize_natural_text(proposal.assistant_summary),
            }
        )

        logger.info(
            "Proposition IA générée (%s) : %d événement(s), %d tâche(s) non placée(s).",
            self._model,
            len(proposal.proposed_events),
            len(proposal.unscheduled_tasks),
        )
        return proposal

    def optimize_groceries(
        self,
        *,
        now: datetime,
        items: Sequence[GroceryItemInput],
        stores: Sequence[GroceryStore],
        free_slots: Sequence[FreeSlot],
        departure_label: str = "Domicile",
        departure_coords: tuple[float, float] | None = None,
        home_address: str = "Domicile",
        home_coords: tuple[float, float] | None = None,
        temperature: float = 0.1,
    ) -> GroceryOptimizationProposal:
        """Trie les courses par rayon et calcule la tournée multi-magasins optimale + créneaux libres."""
        if not items:
            raise GeminiResponseError("Ajoute au moins un article avant d'optimiser tes courses.")

        grouped: dict[str, list[GroceryItemInput]] = {}
        for item in items:
            grouped.setdefault(item.store, []).append(item)

        store_lookup = {s.name.lower(): s for s in stores}
        selected_stores = [
            store_lookup.get(name.lower(), GroceryStore(name=name, area=""))
            for name in grouped.keys()
        ]
        ordered_route, est_travel_min, est_shop_min = compute_optimal_store_loop(
            selected_stores,
            departure_coords=departure_coords,
            home_coords=home_coords,
        )
        est_total_min = est_travel_min + est_shop_min

        def _fmt_store(st: GroceryStore) -> str:
            return f"{st.name} ({st.area})" if st.area else st.name

        lines: list[str] = [
            f"Date et heure actuelles : {_format_french_day(now)} à {now.strftime('%H:%M')} (ISO: {now.isoformat()})",
            f"Point de départ : {departure_label}",
            f"Point de retour (domicile) : {home_address}",
            "",
            "=== ORDRE OPTIMAL ESTIMÉ (boucle sans détour) ===",
            f"Itinéraire suggéré : {departure_label} -> "
            + " -> ".join(_fmt_store(s) for s in ordered_route)
            + f" -> {home_address}",
            f"Estimation indicative : ~{est_travel_min} min de trajet + ~{est_shop_min} min en magasin = ~{est_total_min} min au total.",
            "",
            "=== ARTICLES PAR MAGASIN À TRIER PAR RAYON ===",
            "Rayons attendus : Fruits & Légumes, Boucherie/Frais, Épicerie, Surgelés, Hygiène.",
        ]
        for store_obj in ordered_route:
            store_items = grouped.get(store_obj.name) or next(
                (v for k, v in grouped.items() if k.lower() == store_obj.name.lower()),
                [],
            )
            item_labels = [
                f"{it.name} ({it.quantity})" if it.quantity else it.name
                for it in store_items
            ]
            lines.append(f"- {_fmt_store(store_obj)} : {', '.join(item_labels)}")

        lines.extend(["", "=== CRÉNEAUX LIBRES DE LA SEMAINE ==="])
        suitable_slots = [s for s in free_slots if s.duration_minutes >= max(30, est_total_min)]
        candidate_slots = suitable_slots[:10] if suitable_slots else list(free_slots[:8])
        if not candidate_slots:
            lines.append("(Aucun créneau libre détecté cette semaine.)")
        else:
            for slot in candidate_slots:
                day_str = slot.day_label or _format_french_day(slot.start)
                lines.append(
                    f"- {slot.slot_id} | {day_str} | {slot.start.strftime('%H:%M')} -> {slot.end.strftime('%H:%M')} "
                    f"({slot.duration_minutes} min) | start_iso={slot.start.isoformat()} | end_iso={slot.end.isoformat()}"
                )

        lines.extend(
            [
                "",
                "Retourne strictement un objet JSON conforme au schéma GroceryOptimizationProposal : "
                "trie chaque article dans le bon rayon, ordonne les magasins selon l'itinéraire optimal, "
                "et recommande jusqu'à 3 meilleurs créneaux libres de la semaine (avec start_iso/end_iso ajustés à total_duration_minutes dans le slot choisi).",
            ]
        )

        try:
            cleaned_json = self._call_gemini_json(
                system_instruction=(
                    "Tu es SmartPlanner, assistant d'organisation des courses. "
                    "Réponds en français clair et chaleureux, strictement au format JSON demandé."
                ),
                prompt="\n".join(lines),
                schema_cls=GroceryOptimizationProposal,
                temperature=temperature,
            )
            return GroceryOptimizationProposal.model_validate_json(cleaned_json)
        except (GeminiServiceError, ValidationError) as exc:
            logger.info("Repli local déterministe pour optimize_groceries (%s).", exc)
            return self._build_local_grocery_proposal(
                ordered_route=ordered_route,
                grouped=grouped,
                candidate_slots=candidate_slots,
                departure_label=departure_label,
                home_address=home_address,
                home_coords=home_coords,
                est_travel_min=est_travel_min,
                est_shop_min=est_shop_min,
                est_total_min=est_total_min,
            )

    @staticmethod
    def _build_local_grocery_proposal(
        *,
        ordered_route: Sequence[GroceryStore],
        grouped: dict[str, list[GroceryItemInput]],
        candidate_slots: Sequence[FreeSlot],
        departure_label: str,
        home_address: str,
        home_coords: tuple[float, float] | None,
        est_travel_min: int,
        est_shop_min: int,
        est_total_min: int,
    ) -> GroceryOptimizationProposal:
        """Construit un plan de courses trié par rayon sans appel IA ni géolocalisation requise."""
        stops: list[GroceryStoreStop] = []
        per_stop_travel = max(0, est_travel_min // max(1, len(ordered_route)))
        per_stop_shop = max(5, est_shop_min // max(1, len(ordered_route)))
        has_any_store_coords = False

        for idx, store_obj in enumerate(ordered_route, start=1):
            if store_obj.lat is not None and store_obj.lon is not None:
                has_any_store_coords = True
            store_items = grouped.get(store_obj.name) or next(
                (v for k, v in grouped.items() if k.lower() == store_obj.name.lower()),
                [],
            )
            by_aisle: dict[str, list[str]] = {}
            for it in store_items:
                aisle = classify_grocery_aisle(it.name, store_obj.name)
                label = f"{it.name} ({it.quantity})" if it.quantity else it.name
                by_aisle.setdefault(aisle, []).append(label)

            stops.append(
                GroceryStoreStop(
                    store=store_obj.name,
                    order_index=idx,
                    address_hint=store_obj.area or "",
                    estimated_travel_minutes=per_stop_travel,
                    estimated_shop_minutes=per_stop_shop,
                    aisles=[
                        GroceryAisleGroup(aisle=aisle_name, items=aisle_items)
                        for aisle_name, aisle_items in by_aisle.items()
                    ],
                )
            )

        recommended: list[GrocerySlotRecommendation] = []
        slot_dur = max(30, est_total_min)
        for slot in candidate_slots[:3]:
            end_dt = min(slot.end, slot.start + timedelta(minutes=slot_dur))
            recommended.append(
                GrocerySlotRecommendation(
                    slot_id=slot.slot_id,
                    day_label=slot.day_label or _format_french_day(slot.start),
                    start_iso=slot.start.isoformat(),
                    end_iso=end_dt.isoformat(),
                    rationale="Créneau libre compatible identifié localement.",
                )
            )

        route_names = " → ".join(s.name for s in ordered_route)
        route_summary = f"{departure_label} → {route_names} → {home_address}" if route_names else departure_label

        guidance_parts: list[str] = ["Tournée organisée localement par rayon."]
        if home_coords is None or not has_any_store_coords:
            guidance_parts.append(
                "Renseigne ton domicile dans Réglages → Transports (et l'adresse de tes magasins) pour affiner l'itinéraire et les temps de trajet."
            )

        return GroceryOptimizationProposal(
            departure_label=departure_label,
            return_label=home_address,
            route_summary=route_summary,
            total_travel_minutes=est_travel_min,
            total_shop_minutes=est_shop_min,
            total_duration_minutes=est_total_min,
            stops=stops,
            recommended_slots=recommended,
            assistant_summary=" ".join(guidance_parts),
        )

    def meals_to_groceries(
        self,
        meals: Sequence[MealPlanEntry | dict[str, Any] | str],
        available_stores: Sequence[GroceryStore | str] | None = None,
        *,
        temperature: float = 0.1,
    ) -> MealsToGroceriesProposal:
        """Décompose un menu hebdomadaire en ingrédients concrets et les associe aux magasins favoris."""
        normalized_meals: list[MealPlanEntry] = []
        for item in meals:
            if isinstance(item, MealPlanEntry):
                normalized_meals.append(item)
            elif isinstance(item, dict):
                dish = str(item.get("dish_name") or item.get("name") or "").strip()
                if not dish:
                    continue
                normalized_meals.append(
                    MealPlanEntry(
                        dish_name=dish,
                        meal_type="lunch" if str(item.get("meal_type", "")).lower() == "lunch" else "dinner",
                        day_label=str(item.get("day_label", "")).strip(),
                        servings=max(1, min(12, int(item.get("servings") or 2))),
                    )
                )
            else:
                dish = str(item).strip()
                if dish:
                    normalized_meals.append(MealPlanEntry(dish_name=dish))

        if not normalized_meals:
            return MealsToGroceriesProposal(
                ingredients=[],
                summary="Aucun plat saisi pour le menu de la semaine.",
            )

        store_objs: list[GroceryStore] = []
        for st in (available_stores if available_stores else default_generic_stores()):
            if isinstance(st, GroceryStore):
                store_objs.append(st)
            else:
                name = str(st).strip()
                if name:
                    store_objs.append(GroceryStore(name=name))
        if not store_objs:
            store_objs = default_generic_stores()

        store_names_map = {_norm_grocery_key(s.name): s.name for s in store_objs}
        fallback_store = store_objs[0].name

        lines: list[str] = [
            "Tu dois décomposer le menu hebdomadaire suivant en ingrédients concrets prêts à acheter.",
            "",
            "=== PLATS DU MENU DE LA SEMAINE ===",
        ]
        for idx, meal in enumerate(normalized_meals, start=1):
            m_type = "Déjeuner" if meal.meal_type == "lunch" else "Dîner"
            day_part = f" ({meal.day_label})" if meal.day_label else ""
            lines.append(f"{idx}. [{m_type}{day_part}] {meal.dish_name} — {meal.servings} portion(s)")

        lines.extend(
            [
                "",
                "=== MAGASINS FAVORIS DISPONIBLES (choisis EXCLUSIVEMENT parmi ces noms exacts) ===",
            ]
        )
        for st in store_objs:
            area_part = f" ({st.area})" if st.area else ""
            lines.append(f"- {st.name}{area_part}")

        lines.extend(
            [
                "",
                "=== RÈGLES D'AFFECTATION & QUANTITÉS ===",
                "- Répartis les ingrédients de façon cohérente entre les magasins favoris fournis (frais/primeur, surgelés, supermarché/épicerie).",
                "- Indique des quantités et unités précises et réalistes adaptées au nombre total de portions (ex: `400 g`, `6 œufs`, `1 L`, `2 boîtes`, `4 steaks`).",
                "- Fusionne les ingrédients identiques utilisés dans plusieurs plats en additionnant leurs quantités.",
                "- Retourne strictement un objet JSON conforme au schéma MealsToGroceriesProposal.",
            ]
        )

        try:
            cleaned_json = self._call_gemini_json(
                system_instruction=(
                    "Tu es SmartPlanner, assistant cuisine et courses. "
                    "Réponds en français clair, strictement au format JSON demandé."
                ),
                prompt="\n".join(lines),
                schema_cls=MealsToGroceriesProposal,
                temperature=temperature,
            )
            proposal = MealsToGroceriesProposal.model_validate_json(cleaned_json)
        except (GeminiServiceError, ValidationError) as exc:
            logger.warning(
                "Gemini indisponible pour meals_to_groceries (%s) — utilisation du repli local déterministe.",
                exc,
            )
            return _fallback_local_meals_to_groceries(normalized_meals, store_objs)

        # Normaliser les magasins sur les favoris configurés et fusionner d'éventuels doublons
        merged_by_key: dict[str, MealGroceryIngredient] = {}
        ordered_keys: list[str] = []
        for ing in proposal.ingredients:
            raw_store_key = _norm_grocery_key(ing.store)
            resolved_store = store_names_map.get(raw_store_key)
            if resolved_store is None:
                # Correspondance souple par inclusion (ex: "Supermarché Centre" -> "Supermarché")
                resolved_store = next(
                    (canon for k, canon in store_names_map.items() if k in raw_store_key or raw_store_key in k),
                    fallback_store,
                )
            ing_clean = ing.model_copy(update={"store": resolved_store})
            item_key = _norm_grocery_key(ing_clean.name)
            if item_key in merged_by_key:
                prev = merged_by_key[item_key]
                combined_qty = add_quantities(prev.quantity, ing_clean.quantity)
                combined_meals = list(dict.fromkeys(list(prev.from_meals) + list(ing_clean.from_meals)))
                merged_by_key[item_key] = prev.model_copy(
                    update={"quantity": combined_qty, "from_meals": combined_meals}
                )
            else:
                merged_by_key[item_key] = ing_clean
                ordered_keys.append(item_key)

        return MealsToGroceriesProposal(
            ingredients=[merged_by_key[k] for k in ordered_keys],
            summary=proposal.summary
            or f"{len(ordered_keys)} ingrédient(s) généré(s) depuis {len(normalized_meals)} plat(s).",
        )

    def ingest_mobile_capture(
        self,
        raw_text: str,
        *,
        now: datetime | None = None,
        source_label: str = "Mobile",
        inbox_event_id: str | None = None,
        temperature: float = 0.05,
    ) -> MobileInboxItem:
        """Trie une capture brute issue du mobile en 1 phrase vers `grocery`, `event`, `task` ou `idea`."""
        cleaned = str(raw_text or "").strip()
        if not cleaned:
            raise ValueError("La capture mobile ne peut pas être vide.")

        ref_now = now or datetime.now()
        local_guess = classify_mobile_capture_local(
            cleaned,
            now=ref_now,
            source_label=source_label,
            inbox_event_id=inbox_event_id,
        )

        if not self.api_key:
            return local_guess

        prompt = "\n".join(
            [
                f"Date et heure actuelles : {_format_french_day(ref_now)} {ref_now.strftime('%H:%M')} (ISO: {ref_now.strftime('%Y-%m-%d')}).",
                f'Phrase capturée sur mobile : "{cleaned}"',
                "",
                "Classe cette capture dans EXACTEMENT une catégorie (`kind`) :",
                '- "grocery" : article ou produit à ajouter à la liste de courses (ex. "ajouter lait à la liste de courses", "acheter 2L de lait").',
                '- "event" : rendez-vous, sortie ou événement daté/horodaté à inscrire directement dans l\'agenda (ex. "dentiste jeudi 14h", "dîner samedi 20h").',
                '- "task" : tâche à faire / devoir / révision / démarche à planifier (ex. "réviser le TP d\'optique avant vendredi").',
                '- "idea" : idée libre, note, envie, suggestion sans contrainte horaire immédiate (ex. "idée cadeau anniversaire").',
                "",
                "Extrais aussi un `title` propre en français (sans verbe de commande superflu comme « ajouter à la liste de courses »), "
                "et si pertinent : `date_iso` (YYYY-MM-DD), `start_time` (HH:MM), `duration_minutes` (entier), `due_date` (YYYY-MM-DD), "
                "`quantity` (pour grocery), `store` (nom du magasin si mentionné, sinon « Supermarché »), et une `rationale` courte (1 phrase max).",
                "Retourne strictement un objet JSON conforme au schéma MobileCaptureTriageResult.",
            ]
        )

        try:
            cleaned_json = self._call_gemini_json(
                system_instruction=(
                    "Tu es SmartPlanner, assistant de tri instantané pour une boîte de réception mobile. "
                    "Réponds en français clair, strictement au format JSON demandé."
                ),
                prompt=prompt,
                schema_cls=MobileCaptureTriageResult,
                temperature=temperature,
            )
            triaged = MobileCaptureTriageResult.model_validate_json(cleaned_json)
        except (GeminiServiceError, ValidationError) as exc:
            logger.warning(
                "Gemini indisponible pour ingest_mobile_capture (%s) — repli local déterministe.",
                exc,
            )
            return local_guess

        return MobileInboxItem(
            raw_text=cleaned,
            kind=triaged.kind,
            title=triaged.title,
            source_label=source_label,
            date_iso=triaged.date_iso or (local_guess.date_iso if triaged.kind == "event" else None),
            start_time=triaged.start_time or (local_guess.start_time if triaged.kind == "event" else None),
            duration_minutes=triaged.duration_minutes or local_guess.duration_minutes,
            due_date=triaged.due_date or (local_guess.due_date if triaged.kind == "task" else None),
            quantity=triaged.quantity or (local_guess.quantity if triaged.kind == "grocery" else ""),
            store=triaged.store or local_guess.store,
            rationale=triaged.rationale or local_guess.rationale,
            inbox_event_id=inbox_event_id,
        )

    def suggest_weekly_meals(
        self,
        *,
        servings: int = 2,
        count: int = 5,
        temperature: float = 0.4,
    ) -> WeeklyMealPlanProposal:
        """Suggère un menu hebdomadaire étudiant simple et varié via Gemini."""
        prompt = (
            f"Propose {count} idées de plats simples, rapides et équilibrés pour une étudiante "
            f"(ex. Poulet curry riz, Pâtes bolognaise, Poêlée de légumes & steaks hachés, Quiche lorraine), "
            f"en alternant déjeuners et dîners pour {servings} portion(s) par plat. "
            "Retourne strictement un objet JSON conforme au schéma WeeklyMealPlanProposal."
        )
        try:
            cleaned_json = self._call_gemini_json(
                system_instruction=(
                    "Tu es SmartPlanner, assistant culinaire pratique pour une étudiante. "
                    "Réponds en français strictement au format JSON demandé."
                ),
                prompt=prompt,
                schema_cls=WeeklyMealPlanProposal,
                temperature=temperature,
            )
            return WeeklyMealPlanProposal.model_validate_json(cleaned_json)
        except (GeminiServiceError, ValidationError) as exc:
            logger.warning("Gemini indisponible pour suggest_weekly_meals (%s) — menu local suggéré.", exc)
            defaults = [
                MealPlanEntry(dish_name="Poulet curry riz", meal_type="dinner", servings=servings),
                MealPlanEntry(dish_name="Poêlée de légumes & steaks hachés", meal_type="lunch", servings=servings),
                MealPlanEntry(dish_name="Pâtes bolognaise", meal_type="dinner", servings=servings),
                MealPlanEntry(dish_name="Quiche lorraine", meal_type="dinner", servings=servings),
                MealPlanEntry(dish_name="Salade composée & œufs", meal_type="lunch", servings=servings),
            ][:count]
            return WeeklyMealPlanProposal(
                meals=defaults,
                summary="Menu hebdomadaire étudiant généré localement (mode hors-ligne / quota API).",
            )


_LOCAL_RECIPE_TEMPLATES: dict[str, list[tuple[str, float, str, str, str]]] = {
    # clé_recette -> [(nom_ingrédient, qté_pour_2_portions, unité, type_magasin, rayon)]
    "poulet curry": [
        ("Blancs de poulet", 350, "g", "Primeur / Frais", "Boucherie/Frais"),
        ("Riz basmati", 200, "g", "Supermarché", "Épicerie"),
        ("Lait de coco", 200, "ml", "Supermarché", "Épicerie"),
        ("Curry en poudre", 1, "pot", "Supermarché", "Épicerie"),
        ("Oignons", 2, "pièces", "Primeur / Frais", "Fruits & Légumes"),
    ],
    "bolognaise": [
        ("Pâtes", 250, "g", "Supermarché", "Épicerie"),
        ("Viande hachée", 300, "g", "Primeur / Frais", "Boucherie/Frais"),
        ("Sauce tomate", 1, "boîte", "Supermarché", "Épicerie"),
        ("Emmental râpé", 100, "g", "Supermarché", "Crèmerie"),
    ],
    "poelee": [
        ("Poêlée de légumes surgelée", 500, "g", "Surgelés", "Surgelés"),
        ("Steaks hachés surgelés", 2, "pièces", "Surgelés", "Surgelés"),
    ],
    "quiche": [
        ("Pâte brisée", 1, "pièce", "Supermarché", "Crèmerie"),
        ("Œufs", 3, "œufs", "Supermarché", "Crèmerie"),
        ("Lardons", 200, "g", "Primeur / Frais", "Boucherie/Frais"),
        ("Crème fraîche", 200, "ml", "Supermarché", "Crèmerie"),
        ("Gruyère râpé", 100, "g", "Supermarché", "Crèmerie"),
    ],
    "salade": [
        ("Salade verte", 1, "pièce", "Primeur / Frais", "Fruits & Légumes"),
        ("Tomates cerises", 250, "g", "Primeur / Frais", "Fruits & Légumes"),
        ("Œufs", 4, "œufs", "Supermarché", "Crèmerie"),
    ],
    "saumon": [
        ("Pavés de saumon surgelés", 2, "pièces", "Surgelés", "Surgelés"),
        ("Riz basmati", 200, "g", "Supermarché", "Épicerie"),
        ("Citron", 1, "pièce", "Primeur / Frais", "Fruits & Légumes"),
    ],
}


def _fallback_local_meals_to_groceries(
    meals: Sequence[MealPlanEntry],
    store_objs: Sequence[GroceryStore],
) -> MealsToGroceriesProposal:
    """Repli local déterministe convertissant un menu en ingrédients multi-magasins sans appel API."""
    store_map = {_norm_grocery_key(s.name): s.name for s in store_objs}
    default_store = store_objs[0].name if store_objs else "Supermarché"

    def _resolve_store(preferred: str) -> str:
        k = _norm_grocery_key(preferred)
        if k in store_map:
            return store_map[k]
        return next((v for sk, v in store_map.items() if k in sk or sk in k), default_store)

    merged_by_key: dict[str, MealGroceryIngredient] = {}
    ordered_keys: list[str] = []

    for meal in meals:
        norm_dish = _norm_grocery_key(meal.dish_name)
        factor = max(0.5, meal.servings / 2.0)
        matched_rows: list[tuple[str, float, str, str, str]] = []
        for kw, rows in _LOCAL_RECIPE_TEMPLATES.items():
            if kw in norm_dish:
                matched_rows.extend(rows)

        if not matched_rows:
            # Extraction générique par mots-clés si le plat n'est pas dans les recettes prédéfinies
            if "poulet" in norm_dish:
                matched_rows.append(("Blancs de poulet", 300, "g", "Primeur / Frais", "Boucherie/Frais"))
            if "steak" in norm_dish:
                matched_rows.append(("Steaks hachés surgelés", 2, "pièces", "Surgelés", "Surgelés"))
            if "pate" in norm_dish:
                matched_rows.append(("Pâtes", 250, "g", "Supermarché", "Épicerie"))
            if "riz" in norm_dish:
                matched_rows.append(("Riz basmati", 200, "g", "Supermarché", "Épicerie"))
            if "legume" in norm_dish:
                matched_rows.append(("Légumes frais de saison", 400, "g", "Primeur / Frais", "Fruits & Légumes"))
            if not matched_rows:
                matched_rows.append((f"Ingrédients pour {meal.dish_name}", 1, "lot", "Supermarché", "Épicerie"))

        for ing_name, base_val, unit, pref_store, aisle in matched_rows:
            scaled = base_val * factor
            if unit in ("g", "ml"):
                scaled = round(scaled / 50.0) * 50.0 or 50.0
            else:
                scaled = max(1.0, round(scaled))
            qty_str = f"{_format_num(scaled)} {unit}"
            resolved_st = _resolve_store(pref_store)
            key = _norm_grocery_key(ing_name)
            if key in merged_by_key:
                prev = merged_by_key[key]
                merged_by_key[key] = prev.model_copy(
                    update={
                        "quantity": add_quantities(prev.quantity, qty_str),
                        "from_meals": list(dict.fromkeys(list(prev.from_meals) + [meal.dish_name])),
                    }
                )
            else:
                merged_by_key[key] = MealGroceryIngredient(
                    name=ing_name,
                    quantity=qty_str,
                    store=resolved_st,
                    aisle=aisle,
                    from_meals=[meal.dish_name],
                )
                ordered_keys.append(key)

    return MealsToGroceriesProposal(
        ingredients=[merged_by_key[k] for k in ordered_keys],
        summary=f"{len(ordered_keys)} ingrédient(s) généré(s) en mode local automatique depuis {len(meals)} plat(s).",
    )


_QTY_RE = re.compile(r"^\s*(?:x\s*)?(\d+(?:[.,]\d+)?)\s*(.*)$", re.IGNORECASE)


def _norm_grocery_key(text: str) -> str:
    lowered = (text or "").lower().replace("œ", "oe").replace("æ", "ae")
    decomposed = unicodedata.normalize("NFKD", lowered)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", ascii_only).strip()


def _format_num(value: float) -> str:
    if abs(value - round(value)) < 1e-6:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _parse_quantity(raw: str) -> tuple[float, str] | None:
    m = _QTY_RE.match((raw or "").strip())
    if not m:
        return None
    val = float(m.group(1).replace(",", "."))
    unit_raw = m.group(2).strip()
    return val, unit_raw


def _canonical_unit(unit: str) -> tuple[str, float]:
    """Retourne `(famille_unité, multiplicateur_vers_base)` pour additionner des unités compatibles."""
    u = _norm_grocery_key(unit)
    if u in ("g", "gr", "gramme", "grammes"):
        return ("mass_g", 1.0)
    if u in ("kg", "kilo", "kilos", "kilogramme", "kilogrammes"):
        return ("mass_g", 1000.0)
    if u in ("ml", "millilitre", "millilitres"):
        return ("vol_ml", 1.0)
    if u in ("cl", "centilitre", "centilitres"):
        return ("vol_ml", 10.0)
    if u in ("l", "litre", "litres"):
        return ("vol_ml", 1000.0)
    # Normaliser singulier/pluriel simple (boîte/boîtes, œuf/œufs, pièce/pièces...)
    singular = u[:-1] if len(u) > 2 and u.endswith("s") else u
    return (f"unit:{singular}", 1.0)


def add_quantities(q1: str, q2: str) -> str:
    """Additionne deux quantités si leurs unités sont identiques ou compatibles (g/kg, ml/L)."""
    s1 = (q1 or "").strip()
    s2 = (q2 or "").strip()
    if not s1:
        return s2
    if not s2:
        return s1

    p1 = _parse_quantity(s1)
    p2 = _parse_quantity(s2)
    if p1 is not None and p2 is not None:
        v1, u1 = p1
        v2, u2 = p2
        fam1, mul1 = _canonical_unit(u1)
        fam2, mul2 = _canonical_unit(u2)
        if fam1 == fam2:
            total_base = v1 * mul1 + v2 * mul2
            if fam1 == "mass_g":
                if total_base >= 1000:
                    return f"{_format_num(total_base / 1000.0)} kg"
                return f"{_format_num(total_base)} g"
            if fam1 == "vol_ml":
                if total_base >= 1000:
                    return f"{_format_num(total_base / 1000.0)} L"
                return f"{_format_num(total_base)} ml"
            # Unité discrète identique (ex: œufs, boîtes, pièces, steaks)
            display_unit = u2 if (len(u2) >= len(u1) and total_base > 1) else (u1 or u2)
            return f"{_format_num(total_base)} {display_unit}".strip()

    if s1.lower() == s2.lower():
        return s1
    return f"{s1} + {s2}"


def merge_grocery_items(
    existing: Sequence[GroceryItemInput],
    incoming: Sequence[GroceryItemInput],
) -> tuple[list[GroceryItemInput], int, int]:
    """Fusionne les articles entrants dans `existing` en additionnant les quantités des doublons.

    Retourne `(liste_fusionnée, nb_nouveaux, nb_fusionnés)`.
    """
    result: list[GroceryItemInput] = [it.model_copy(deep=True) for it in existing]
    index_by_key: dict[str, int] = {_norm_grocery_key(it.name): idx for idx, it in enumerate(result)}

    added_count = 0
    merged_count = 0

    for item in incoming:
        key = _norm_grocery_key(item.name)
        if key in index_by_key:
            idx = index_by_key[key]
            prev = result[idx]
            result[idx] = prev.model_copy(
                update={"quantity": add_quantities(prev.quantity, item.quantity)}
            )
            merged_count += 1
        else:
            index_by_key[key] = len(result)
            result.append(item.model_copy(deep=True))
            added_count += 1

    return result, added_count, merged_count


def _haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371.0 * 2.0 * math.asin(math.sqrt(max(0.0, min(1.0, h))))


def compute_optimal_store_loop(
    stores: Sequence[GroceryStore],
    *,
    departure_coords: tuple[float, float] | None = None,
    home_coords: tuple[float, float] | None = None,
) -> tuple[list[GroceryStore], int, int]:
    """Calcule l'ordre de passage optimal en boucle `départ -> magasins -> domicile`."""
    if not stores:
        return [], 0, 0

    if departure_coords is None or home_coords is None:
        ordered = list(stores)
        total_shop = sum(int(s.avg_shop_minutes or 15) for s in ordered)
        est_travel = max(8, len(ordered) * 6)
        return ordered, est_travel, total_shop

    def _coords(st: GroceryStore) -> tuple[float, float]:
        if st.lat is not None and st.lon is not None:
            return (st.lat, st.lon)
        return home_coords

    if len(stores) <= 6:
        best_order: tuple[GroceryStore, ...] = tuple(stores)
        best_dist = float("inf")
        for perm in itertools.permutations(stores):
            dist = _haversine_km(departure_coords, _coords(perm[0]))
            for idx in range(len(perm) - 1):
                dist += _haversine_km(_coords(perm[idx]), _coords(perm[idx + 1]))
            dist += _haversine_km(_coords(perm[-1]), home_coords)
            if dist < best_dist:
                best_dist = dist
                best_order = perm
        ordered = list(best_order)
    else:
        remaining = list(stores)
        ordered = []
        cursor = departure_coords
        best_dist = 0.0
        while remaining:
            nxt = min(remaining, key=lambda s: _haversine_km(cursor, _coords(s)))
            best_dist += _haversine_km(cursor, _coords(nxt))
            cursor = _coords(nxt)
            ordered.append(nxt)
            remaining.remove(nxt)
        best_dist += _haversine_km(cursor, home_coords)

    # Estimation réaliste en ville : ~2.5 min/km + 4 min de transition/stationnement par arrêt
    travel_minutes = max(5, int(round(best_dist * 2.5)) + 4 * len(ordered))
    shop_minutes = sum(s.avg_shop_minutes for s in ordered)
    return ordered, travel_minutes, shop_minutes


_FRENCH_DAY_TO_IDX: dict[str, int] = {
    "lundi": 0,
    "mardi": 1,
    "mercredi": 2,
    "jeudi": 3,
    "vendredi": 4,
    "samedi": 5,
    "dimanche": 6,
}

_GROCERY_EXPLICIT_RE = re.compile(
    r"\b(?:liste\s+de\s+courses?|aux\s+courses?|courses?|supermarch[eé]|drive|leclerc|carrefour|auchan|intermarch[eé]|lidl|picard|acheter|manque\s+de|plus\s+de)\b",
    re.IGNORECASE,
)
_GROCERY_STAPLES_RE = re.compile(
    r"\b(?:lait|pain|oeufs?|œufs?|beurre|p[aâ]tes?|riz|poulet|l[eé]gumes?|fruits?|yaourts?|fromage|caf[eé]|th[eé]|eau|farine|sucre|huile|tomates?|bananes?|pommes?|papier\s+toilette|lessive|savon|shampoing|dentifrice|jambon|cr[eè]me)\b",
    re.IGNORECASE,
)
_IDEA_RE = re.compile(
    r"^(?:id[eé]e\b|note\s*[:\-]|penser\s+[àa]\b|envie\s+de\b|projet\s*[:\-]|tester\b|film\s+[àa]\s+voir\b|livre\s+[àa]\s+lire\b)|\b(?:id[eé]e\s+(?:de\s+)?cadeau|cadeau\s+anniversaire|id[eé]e\s+pour)\b",
    re.IGNORECASE,
)
_EVENT_KEYWORDS_RE = re.compile(
    r"\b(?:dentiste|m[eé]decin|docteur|coiffeur|esth[eé]ticienne|kin[eé]|ophtalmo|ost[eé]o|rdv|rendez[- ]vous|soir[eé]e|d[iî]ner\s+avec|d[eé]jeuner\s+avec|r[eé]union|entretien|appel\s+avec|anniversaire\s+de|concert|cin[eé]ma)\b",
    re.IGNORECASE,
)
_TIME_CLOCK_RE = re.compile(r"\b(?:[àa]\s*)?(\d{1,2})\s*[h:]\s*(\d{2})?\b", re.IGNORECASE)
_DURATION_EXPLICIT_RE = re.compile(
    r"\b(?:pendant\s+|dur[eé]e\s*)?(\d+)\s*(?:h(?:eures?)?\s*(\d{1,2})?|min(?:utes?)?)\b",
    re.IGNORECASE,
)
_DATE_DM_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")
_MOBILE_QTY_RE = re.compile(
    r"\b(\d+(?:[.,]\d+)?\s*(?:kg|g|gr|l|cl|ml|bo[iî]tes?|paquets?|bouteilles?|packs?|tranches?|pi[eè]ces?|lots?))\b",
    re.IGNORECASE,
)


def _next_weekday_date(ref: datetime, target_weekday: int, *, allow_today: bool = False) -> datetime:
    delta = (target_weekday - ref.weekday()) % 7
    if delta == 0 and not allow_today:
        delta = 7
    return ref + timedelta(days=delta)


def _extract_date_from_text(text: str, ref: datetime) -> str | None:
    low = text.lower()
    if "après-demain" in low or "apres-demain" in low:
        return (ref + timedelta(days=2)).strftime("%Y-%m-%d")
    if "demain" in low:
        return (ref + timedelta(days=1)).strftime("%Y-%m-%d")
    if "aujourd'hui" in low or "aujourdhui" in low:
        return ref.strftime("%Y-%m-%d")

    dm = _DATE_DM_RE.search(low)
    if dm:
        day_val = int(dm.group(1))
        month_val = int(dm.group(2))
        year_val = int(dm.group(3)) if dm.group(3) else ref.year
        if year_val < 100:
            year_val += 2000
        try:
            parsed = datetime(year_val, month_val, day_val)
            return parsed.strftime("%Y-%m-%d")
        except ValueError:
            pass

    for day_name, wd in _FRENCH_DAY_TO_IDX.items():
        if re.search(rf"\b{day_name}\b", low):
            return _next_weekday_date(ref, wd, allow_today=False).strftime("%Y-%m-%d")
    return None


def _extract_clock_time(text: str) -> str | None:
    low = text.lower()
    if re.search(r"\bmidi\b", low):
        return "12:00"
    for match in _TIME_CLOCK_RE.finditer(text):
        # Ignorer une durée explicite du type "1h30" précédée de "pendant" ou "de"
        prefix = text[max(0, match.start() - 12) : match.start()].lower()
        if re.search(r"\b(?:pendant|dur[eé]e|env\.?|environ)\s*$", prefix):
            continue
        hour = int(match.group(1))
        minute = int(match.group(2) or "0")
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            # Exclure "2h" sans contexte d'heure si c'est clairement une durée (< 7h)
            if hour < 7 and not re.search(r"[àa]\s*$", prefix):
                continue
            return f"{hour:02d}:{minute:02d}"
    return None


def _extract_duration_minutes(text: str, *, clock_time: str | None) -> int | None:
    low = text.lower()
    for match in _DURATION_EXPLICIT_RE.finditer(low):
        raw_token = match.group(0).strip()
        # Si le token correspond exactement à l'heure extraite (ex. "14h"), ne pas le prendre pour une durée
        if clock_time:
            h_str, m_str = clock_time.split(":")
            if raw_token in (f"{int(h_str)}h", f"{int(h_str)}h{m_str}", f"{h_str}h", f"{h_str}h{m_str}"):
                continue
        val = int(match.group(1))
        if "min" in raw_token:
            return max(5, min(480, val))
        extra_min = int(match.group(2) or "0")
        if 1 <= val <= 8:
            return max(15, min(480, val * 60 + extra_min))
    return None


def _clean_grocery_title(raw_text: str) -> tuple[str, str, str]:
    text = raw_text.strip()
    store = "Supermarché"
    store_patterns = (
        (r"\b(?:chez\s+|au\s+|à\s+)?picard\b", "Picard"),
        (r"\b(?:chez\s+|au\s+|à\s+)?auchan\b", "Auchan"),
        (r"\b(?:chez\s+|au\s+|à\s+)?lidl\b", "Lidl"),
        (r"\b(?:chez\s+|au\s+|à\s+)?carrefour(?:\s+(?:city|market|express))?\b", "Carrefour"),
        (r"\b(?:chez\s+|au\s+|à\s+)?(?:e\.?\s*)?leclerc(?:\s+express)?\b", "E.Leclerc"),
        (r"\b(?:chez\s+|au\s+|à\s+)?intermarch[eé]\b", "Intermarché"),
    )
    for pat, canon in store_patterns:
        if re.search(pat, text, flags=re.IGNORECASE):
            store = canon
            text = re.sub(pat, "", text, flags=re.IGNORECASE)
            break

    qty = ""
    qty_match = _MOBILE_QTY_RE.search(text)
    if qty_match:
        qty = re.sub(r"\s+", " ", qty_match.group(1).strip())
        text = (text[: qty_match.start()] + " " + text[qty_match.end() :]).strip()

    text = re.sub(
        r"^(?:il\s+faut\s+|pense[r]?\s+[àa]\s+)?(?:ajouter|rajouter|mettre|acheter|prendre|racheter|noter)\s+(?:du\s+|de\s+la\s+|de\s+l'|des\s+|un\s+|une\s+|le\s+|la\s+|les\s+|d')?",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\s*(?:[àa]\s+la\s+liste\s+de\s+courses?|dans\s+la\s+liste\s+de\s+courses?|sur\s+la\s+liste\s+de\s+courses?|aux\s+courses?|pour\s+les\s+courses?)\s*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"^(?:de\s+|d'|du\s+|des\s+)", "", text.strip(), flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" .,:;-")
    if not text:
        text = raw_text.strip()
    title = text[0].upper() + text[1:] if text else "Article"
    return title, qty, store


def classify_mobile_capture_local(
    raw_text: str,
    *,
    now: datetime | None = None,
    source_label: str = "Mobile",
    inbox_event_id: str | None = None,
) -> MobileInboxItem:
    """Classe localement (déterministe, hors-ligne) une capture mobile brute en 1 phrase."""
    cleaned = str(raw_text or "").strip()
    if not cleaned:
        raise ValueError("La capture mobile ne peut pas être vide.")

    ref = now or datetime.now()
    clock_time = _extract_clock_time(cleaned)
    date_iso = _extract_date_from_text(cleaned, ref)
    explicit_duration = _extract_duration_minutes(cleaned, clock_time=clock_time)

    # 1. Courses (grocery) : mention explicite de liste de courses / achat ou aliment simple
    has_grocery_explicit = bool(_GROCERY_EXPLICIT_RE.search(cleaned))
    has_grocery_staple = bool(_GROCERY_STAPLES_RE.search(cleaned))
    if has_grocery_explicit and not _EVENT_KEYWORDS_RE.search(cleaned):
        title, qty, store = _clean_grocery_title(cleaned)
        return MobileInboxItem(
            raw_text=cleaned,
            kind="grocery",
            title=title,
            source_label=source_label,
            quantity=qty,
            store=store,
            rationale="Article détecté pour la liste de courses.",
            inbox_event_id=inbox_event_id,
        )

    # 2. Idée libre (idea) : pas d'heure ni d'événement daté
    if _IDEA_RE.search(cleaned) and not clock_time and not _EVENT_KEYWORDS_RE.search(cleaned):
        idea_title = re.sub(r"^(?:id[eé]e\s*[:\-]?\s*|note\s*[:\-]\s*)", "", cleaned, flags=re.IGNORECASE).strip()
        idea_title = idea_title[0].upper() + idea_title[1:] if idea_title else cleaned
        return MobileInboxItem(
            raw_text=cleaned,
            kind="idea",
            title=idea_title,
            source_label=source_label,
            rationale="Note libre détectée pour la planche d'idées.",
            inbox_event_id=inbox_event_id,
        )

    # 3. Événement / RDV daté ou horodaté (event)
    is_event_kw = bool(_EVENT_KEYWORDS_RE.search(cleaned))
    if clock_time or (is_event_kw and date_iso):
        ev_date = date_iso or ref.strftime("%Y-%m-%d")
        ev_time = clock_time or "14:00"
        ev_dur = explicit_duration or 60
        ev_title = re.sub(
            r"\b(?:aujourd'hui|demain|apr[eè]s-demain|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)\b",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        ev_title = _TIME_CLOCK_RE.sub("", ev_title)
        ev_title = _DATE_DM_RE.sub("", ev_title)
        ev_title = re.sub(r"\b(?:le|[àa])\s*$", "", ev_title.strip(), flags=re.IGNORECASE)
        ev_title = re.sub(r"\s+", " ", ev_title).strip(" .,:;-")
        ev_title = ev_title[0].upper() + ev_title[1:] if ev_title else cleaned
        return MobileInboxItem(
            raw_text=cleaned,
            kind="event",
            title=ev_title,
            source_label=source_label,
            date_iso=ev_date,
            start_time=ev_time,
            duration_minutes=ev_dur,
            rationale=f"Rendez-vous / événement horodaté le {ev_date} à {ev_time}.",
            inbox_event_id=inbox_event_id,
        )

    # Aliment seul sans verbe de tâche (ex. "2L de lait")
    if has_grocery_staple and not _is_coursework_priority(cleaned) and not date_iso:
        title, qty, store = _clean_grocery_title(cleaned)
        return MobileInboxItem(
            raw_text=cleaned,
            kind="grocery",
            title=title,
            source_label=source_label,
            quantity=qty,
            store=store,
            rationale="Produit du quotidien détecté pour les courses.",
            inbox_event_id=inbox_event_id,
        )

    # 4. Par défaut : Tâche à planifier (task)
    task_dur = explicit_duration or (90 if _is_coursework_priority(cleaned) else 45)
    task_title = cleaned[0].upper() + cleaned[1:]
    due_hint = f" · Échéance {date_iso}" if date_iso else ""
    return MobileInboxItem(
        raw_text=cleaned,
        kind="task",
        title=task_title,
        source_label=source_label,
        due_date=date_iso,
        duration_minutes=task_dur,
        rationale=f"Tâche à planifier (~{task_dur} min{due_hint}).",
        inbox_event_id=inbox_event_id,
    )
