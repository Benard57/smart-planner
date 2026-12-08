"""Profils locaux isolés (Chloé par défaut vs Mattéo) pour SmartPlanner.

Permet d'adapter l'application à la machine locale (adresses, trajets tram/marche,
magasins prioritaires, suggestions, synchronisation Google Calendar / Apple Calendar,
raccourcis souples) sans jamais écraser le profil par défaut ni casser les tests.
"""

from __future__ import annotations

from typing import Any

from src.models import (
    AppConfig,
    ConstraintsConfig,
    DEFAULT_UI_THEME,
    GroceryStore,
    RoutineHabit,
    TransportConfig,
    default_valenciennes_stores,
)
from src.paths import normalize_profile_id


def default_matteo_stores() -> list[GroceryStore]:
    """Magasins prioritaires pour Mattéo : E.Leclerc (12 rue Michel Moriamé, en bas de chez lui), Auchan, Picard."""
    return [
        GroceryStore(
            name="E.Leclerc",
            area="12 rue Michel Moriamé, 59300 Aulnoy-lez-Valenciennes (Auto-clé / Drive, en bas de chez moi)",
            lat=50.334,
            lon=3.520,
            avg_shop_minutes=12,
        ),
        GroceryStore(
            name="Auchan",
            area="Petite-Forêt (C.C. Aushopping)",
            lat=50.371,
            lon=3.479,
            avg_shop_minutes=20,
        ),
        GroceryStore(
            name="Picard",
            area="Zone Chemin Vert / Aulnoy-lez-Valenciennes (Arrêt Tram T1 Chemin Vert)",
            lat=50.332,
            lon=3.518,
            avg_shop_minutes=10,
        ),
        GroceryStore(
            name="Otera",
            area="Aulnoy-lez-Valenciennes (Zone Mont Houy)",
            lat=50.324,
            lon=3.516,
            avg_shop_minutes=15,
        ),
        GroceryStore(
            name="Carrefour City",
            area="Valenciennes Centre (Place d'Armes)",
            lat=50.357,
            lon=3.523,
            avg_shop_minutes=12,
        ),
        GroceryStore(
            name="Lidl",
            area="Valenciennes / Saint-Waast (Rue Ernest Macarez)",
            lat=50.359,
            lon=3.503,
            avg_shop_minutes=15,
        ),
    ]


def build_profile_config(profile_id: str | None = None) -> AppConfig:
    """Construit la configuration initiale isolée correspondant au profil demandé."""
    norm = normalize_profile_id(profile_id)
    if norm == "matteo":
        return AppConfig(
            profile_id="matteo",
            profile_label="Mattéo",
            ui_theme=DEFAULT_UI_THEME,
            theme_preset=DEFAULT_UI_THEME,
            auto_sync_to_google=True,
            auto_sync_ics_to_google=True,
            google_ics_sync_calendar_id="primary",
            show_dismissed_courses=True,
            constraints=ConstraintsConfig(commute_minutes=11),
            transport=TransportConfig(
                enabled=True,
                home_address="14 rue Michel Moriamé, 59300 Aulnoy-lez-Valenciennes",
                tram_line="T1",
                nearest_tram_stop="Chemin Vert",
                campus_stop="Campus Mont Houy",
                walk_to_tram_minutes=3,
                campus_walk_minutes=4,
                tram_ride_minutes=2,
                commute_mode="auto",
                destination_modes={
                    "carpeaux": "walk",
                    "claudin_lejeune": "tram",
                },
                walk_minutes_by_destination={
                    "carpeaux": 11,
                    "claudin_lejeune": 16,
                    "default": 12,
                },
                parents_home_address="4 rue Saint-Rémy, 54700 Maidières",
                main_train_route="Lille Europe – Lorraine TGV",
                home_lat=50.334,
                home_lon=3.520,
            ),
            favorite_stores=default_matteo_stores(),
            last_drive_provider="E.Leclerc Drive",
            routines=[
                RoutineHabit(
                    id="matteo-clarinette",
                    title="Clarinette (banda)",
                    time_slot="evening",
                    duration_minutes=30,
                    target_days=[0, 1, 2, 3, 4, 5, 6],
                    auto_schedule=False,
                    preferred_time="18:30",
                    enabled=True,
                ),
            ],
        )

    return AppConfig(
        profile_id="default",
        profile_label="",
        favorite_stores=default_valenciennes_stores(),
    )


def get_profile_ui_metadata(profile_id: str | None = None) -> dict[str, Any]:
    """Retourne les libellés, exemples et raccourcis souples adaptés au profil actif."""
    norm = normalize_profile_id(profile_id)
    if norm == "matteo":
        return {
            "profile_id": "matteo",
            "profile_label": "Mattéo",
            "task_placeholder": "Ex : Réviser le partiel 2h avant jeudi, séance gaming 1h30 ce soir ou session MOO entre potes",
            "task_examples": [
                "Réviser le partiel 2h avant jeudi",
                "Séance gaming 1h30 ce soir",
                "Session MOO entre potes 2h vendredi soir",
            ],
            "flexible_activities": [
                {
                    "id": "basic-fit",
                    "label": "Basic-Fit (Avenue Villars)",
                    "title": "Basic-Fit (Avenue Villars)",
                    "duration_minutes": 75,
                    "location": "Basic-Fit, Avenue Villars, Valenciennes",
                    "hint": "Raccourci souple à placer à la main quand tu veux",
                },
                {
                    "id": "clarinette",
                    "label": "Clarinette (banda)",
                    "title": "Clarinette (banda)",
                    "duration_minutes": 45,
                    "location": "",
                    "hint": "Pratique libre ou répétition",
                },
                {
                    "id": "moo",
                    "label": "Session MOO entre potes",
                    "title": "Session MOO entre potes",
                    "duration_minutes": 120,
                    "location": "",
                    "hint": "À placer sur un créneau libre",
                },
            ],
            "recurring_preset": {
                "button_label": "+ Clarinette / Répétition banda",
                "title": "Clarinette (répétition banda)",
                "days_of_week": [4],
                "duration_minutes": 120,
                "anchor_mode": "fixed_time",
                "offset_minutes": 0,
                "fallback_start_time": "19:30",
                "location": "Banda",
                "description": "Répétition banda à garder sous la main",
            },
            "recurring_desc": "Créneaux permanents ancrés sur ton EDT ou à heure fixe (ex. répétition banda / clarinette) et habitudes.",
            "recurring_title_placeholder": "Ex : Clarinette (répétition banda)",
            "quick_recurring_sub": "Créneau permanent (ex. Clarinette / banda)",
            "planning_permanent_btn_label": "Créneaux permanents (ex. Clarinette / banda)",
            "routine_placeholder": "Ex : Clarinette (banda), Lire 15 min...",
            "grocery_default_store": "E.Leclerc",
            "grocery_placeholder": "Article ou action (ex : Poulet, Pâtes, Drive E.Leclerc en bas…)",
            "minimal_appointments": True,
            "show_estheticienne_preset": False,
            "appointment_placeholder": "Ex : Coiffeur, Dentiste, Médecin...",
            "appointment_provider_placeholder": "Ex : Cabinet / Coiffeur Valenciennes",
            "default_drive_provider": "E.Leclerc Drive",
            "apple_calendar_hint": "Les événements et cours synchronisés sur ton Google Calendar remontent automatiquement sur ton iPhone / Calendrier Apple.",
        }

    return {
        "profile_id": "default",
        "profile_label": "Défaut",
        "task_placeholder": "Ex : Finir le compte-rendu de TP 1h30 avant jeudi et faire les courses 1h demain",
        "task_examples": [
            "Finir le compte-rendu de TP 1h30 avant jeudi",
            "Faire les courses 1h demain en fin d'aprèm",
            "Préparer ma présentation 2h avant vendredi",
        ],
        "flexible_activities": [],
        "recurring_preset": {
            "button_label": "+ Cours Complétude avec Louanne (Lun +30m)",
            "title": "Cours Complétude avec Louanne",
            "days_of_week": [0],
            "duration_minutes": 60,
            "anchor_mode": "after_last_course",
            "offset_minutes": 30,
            "fallback_start_time": "17:30",
            "location": "",
            "description": "Chaque lundi après le dernier cours ENT (+30 min de trajet)",
        },
        "recurring_desc": "Cours permanents ancrés sur ton EDT (ex. Cours Complétude avec Louanne chaque lundi après le dernier cours) et habitudes récurrentes.",
        "recurring_title_placeholder": "Ex : Cours Complétude avec Louanne",
        "quick_recurring_sub": "Créneau permanent (ex. Louanne le lundi)",
        "planning_permanent_btn_label": "Cours & Tâches permanents (ex. Louanne le lundi)",
        "routine_placeholder": "Ex : 5 min de planche, Lire 15 min...",
        "grocery_default_store": "Otera",
        "grocery_placeholder": "Article ou action (ex : Poulet, Récupérer colis, Acheter piles…)",
        "minimal_appointments": False,
        "show_estheticienne_preset": True,
        "appointment_placeholder": "Ex : RDV Épilation, Coiffeur, Dentiste...",
        "appointment_provider_placeholder": "Ex : Institut Valenciennes",
        "default_drive_provider": "Picnic",
        "apple_calendar_hint": "",
    }
