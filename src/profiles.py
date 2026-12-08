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

MATTEO_HOME_ADDRESS = "14 Rue Michel Moriamez, Aulnoy-lez-Valenciennes"
MATTEO_PARENTS_ADDRESS = "4 rue Saint-Rémy, 54700 Maidières"
MATTEO_TRAIN_ROUTE = "Lille Europe – Lorraine TGV"


def get_available_profiles() -> list[dict[str, str]]:
    """Retourne les profils sélectionnables au lancement et depuis la barre latérale."""
    return [
        {
            "id": "matteo",
            "label": "Mattéo",
            "subtitle": "14 Rue Michel Moriamez · Chemin Vert (tram ou à pied)",
        },
        {
            "id": "default",
            "label": "Chloé",
            "subtitle": "14 rue Jean Bernier · Nungesser (Tram T1/T2)",
        },
    ]


def default_matteo_stores() -> list[GroceryStore]:
    """Magasins correspondant uniquement à l'usage de Mattéo : E.Leclerc, Auchan, Picard."""
    return [
        GroceryStore(
            name="E.Leclerc",
            area="12 Rue Michel Moriamez, Aulnoy-lez-Valenciennes (Auto-clé / Drive, en bas de chez moi)",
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
            course_start_grace_minutes=8,
            show_dismissed_courses=True,
            constraints=ConstraintsConfig(
                commute_minutes=8,
                noisy_task_start="09:00",
                noisy_task_end="23:00",
            ),
            transport=TransportConfig(
                enabled=True,
                home_address=MATTEO_HOME_ADDRESS,
                tram_line="T1",
                nearest_tram_stop="Chemin Vert",
                campus_stop="Campus Mont Houy",
                walk_to_tram_minutes=2,
                campus_walk_minutes=3,
                tram_ride_minutes=2,
                commute_mode="auto",
                destination_modes={
                    "carpeaux": "walk",
                    "claudin_lejeune": "tram",
                },
                walk_minutes_by_destination={
                    "carpeaux": 8,
                    "claudin_lejeune": 15,
                    "default": 10,
                },
                parents_home_address=MATTEO_PARENTS_ADDRESS,
                main_train_route=MATTEO_TRAIN_ROUTE,
                home_lat=50.334,
                home_lon=3.520,
            ),
            favorite_stores=default_matteo_stores(),
            last_drive_provider="E.Leclerc Drive",
            recurring_grocery_reminder_enabled=False,
            dynamic_rules=[],
            recurring_dynamic_events=[],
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
            "show_permanent_recurring_rules": False,
            "show_drive_auto_tab": False,
            "task_placeholder": "Ex : Réviser le partiel 2h avant jeudi, séance gaming 1h30 ce soir ou session MOO entre potes",
            "task_examples": [
                "Réviser le partiel 2h avant jeudi",
                "Séance gaming 1h30 ce soir",
                "Session MOO entre potes 2h vendredi soir",
            ],
            "flexible_activities": [
                {
                    "id": "basic-fit",
                    "label": "Basic-Fit (70 min + trajets)",
                    "title": "Basic-Fit (Avenue Villars)",
                    "duration_minutes": 70,
                    "commute_minutes": 27,
                    "supports_hevy_note": True,
                    "location": "Basic-Fit, Avenue Villars, Valenciennes",
                    "hint": "Séance 70 min + 27 min aller/retour (Chemin Vert ↔ Porte de Paris + 15 min à pied) · note Hevy optionnelle",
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
            "recurring_card_title": "Habitudes récurrentes",
            "recurring_desc": "Suivi quotidien de tes habitudes (ex. Clarinette / banda), sans créneaux permanents imposés.",
            "routine_placeholder": "Ex : Clarinette (banda), Lire 15 min...",
            "grocery_default_store": "E.Leclerc",
            "grocery_placeholder": "Article ou action (ex : Poulet, Pâtes, Drive E.Leclerc en bas…)",
            "minimal_appointments": True,
            "show_estheticienne_preset": False,
            "appointment_placeholder": "Ex : Coiffeur, Dentiste, Médecin...",
            "appointment_provider_placeholder": "Ex : Cabinet / Coiffeur Valenciennes",
            "default_drive_provider": "E.Leclerc Drive",
            "apple_calendar_hint": "Les événements et cours synchronisés sur ton Google Calendar remontent automatiquement sur ton iPhone / Calendrier Apple.",
            "transit_desc": "Trajets depuis le 14 Rue Michel Moriamez : arrêt Chemin Vert à 2 min à pied (Tram T1/T2), ou à pied (8 min Carpeaux, 15 min Claudin Lejeune).",
        }

    return {
        "profile_id": "default",
        "profile_label": "Chloé",
        "show_permanent_recurring_rules": True,
        "show_drive_auto_tab": True,
        "task_placeholder": "Ex : Finir le compte-rendu de TP 1h30 avant jeudi et faire les courses 1h demain",
        "task_examples": [
            "Finir le compte-rendu de TP 1h30 avant jeudi",
            "Faire les courses 1h demain en fin d'aprèm",
            "Préparer ma présentation 2h avant vendredi",
        ],
        "flexible_activities": [],
        "recurring_card_title": "Récurrents",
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
        "transit_desc": "Choisit le dernier tram T1 ou T2 (prolongé Université) à Nungesser avant tes cours à l'INSA Mont Houy, puis le premier tram retour.",
    }
