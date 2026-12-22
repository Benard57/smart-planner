"""Tests unitaires : Planificateur de repas hebdomadaire -> Liste de courses multi-magasins."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.config_manager import ConfigManager
from src.models import (
    GroceryItemInput,
    GroceryStore,
    MealPlanEntry,
)
from src.services.gemini_service import (
    GeminiSchedulerService,
    add_quantities,
    merge_grocery_items,
)
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge


def test_add_quantities_and_merge_grocery_items() -> None:
    """Vérifie l'addition intelligente des quantités (g/kg, ml/L, unités discrètes) et la fusion de doublons."""
    assert add_quantities("400 g", "600 g") == "1 kg"
    assert add_quantities("500g", "250 g") == "750 g"
    assert add_quantities("500 ml", "500 ml") == "1 L"
    assert add_quantities("6 œufs", "4 œufs") == "10 œufs"
    assert add_quantities("1 boîte", "2 boîtes") == "3 boîtes"
    assert add_quantities("1 paquet", "500 g") == "1 paquet + 500 g"

    existing = [
        GroceryItemInput(name="Blancs de poulet", store="Otera", quantity="300 g"),
        GroceryItemInput(name="Oeufs", store="E.Leclerc Express", quantity="6 œufs"),
    ]
    incoming = [
        GroceryItemInput(name="Blancs de poulet", store="Otera", quantity="400 g"),
        GroceryItemInput(name="Steaks hachés surgelés", store="Picard", quantity="4 pièces"),
        GroceryItemInput(name="Œufs", store="Auchan", quantity="6 œufs"),
    ]
    merged, added_count, merged_count = merge_grocery_items(existing, incoming)
    assert added_count == 1  # Steaks hachés surgelés
    assert merged_count == 2  # Blancs de poulet (300 g + 400 g) et Oeufs/Œufs (6 + 6 = 12 œufs)
    by_name = {it.name: it for it in merged}
    assert by_name["Blancs de poulet"].quantity == "700 g"
    assert by_name["Oeufs"].quantity == "12 œufs"
    assert by_name["Steaks hachés surgelés"].store == "Picard"


def test_meals_to_groceries_extracts_categorized_store_items_and_merges_duplicates() -> None:
    """Convertit un menu hebdomadaire en ingrédients typés avec magasin favori et quantité/unité."""
    fake_client = MagicMock()
    fake_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(
            {
                "ingredients": [
                    {
                        "name": "Blancs de poulet",
                        "quantity": "400 g",
                        "store": "Otera",
                        "aisle": "Boucherie/Frais",
                        "from_meals": ["Poulet curry riz"],
                    },
                    {
                        "name": "Poêlée de légumes surgelée",
                        "quantity": "600 g",
                        "store": "Picard Chemin Vert",
                        "aisle": "Surgelés",
                        "from_meals": ["Poêlée de légumes & steaks hachés"],
                    },
                    {
                        "name": "Steaks hachés surgelés",
                        "quantity": "4 pièces",
                        "store": "Picard",
                        "aisle": "Surgelés",
                        "from_meals": ["Poêlée de légumes & steaks hachés"],
                    },
                    {
                        "name": "Crème fraîche",
                        "quantity": "200 ml",
                        "store": "E.Leclerc Express",
                        "aisle": "Crèmerie",
                        "from_meals": ["Poulet curry riz"],
                    },
                    {
                        "name": "Crème fraîche",
                        "quantity": "200 ml",
                        "store": "E.Leclerc Express",
                        "aisle": "Crèmerie",
                        "from_meals": ["Quiche lorraine"],
                    },
                    {
                        "name": "Œufs",
                        "quantity": "6 œufs",
                        "store": "Auchan",
                        "aisle": "Crèmerie",
                        "from_meals": ["Quiche lorraine"],
                    },
                ],
                "summary": "6 ingrédients répartis entre Otera, Picard, E.Leclerc Express et Auchan.",
            },
            ensure_ascii=False,
        )
    )
    gemini = GeminiSchedulerService(api_key="AIza-test", client=fake_client)
    meals = [
        MealPlanEntry(dish_name="Poulet curry riz", meal_type="dinner", servings=2),
        MealPlanEntry(dish_name="Poêlée de légumes & steaks hachés", meal_type="lunch", servings=2),
        MealPlanEntry(dish_name="Quiche lorraine", meal_type="dinner", servings=4),
    ]

    sample_stores = [
        GroceryStore(name="Otera"),
        GroceryStore(name="Picard"),
        GroceryStore(name="E.Leclerc Express"),
        GroceryStore(name="Auchan"),
    ]
    proposal = gemini.meals_to_groceries(meals, available_stores=sample_stores)

    # Les 2 entrées "Crème fraîche" (200 ml + 200 ml) sont fusionnées en 400 ml !
    assert len(proposal.ingredients) == 5
    by_name = {ing.name: ing for ing in proposal.ingredients}

    assert by_name["Blancs de poulet"].store == "Otera"
    assert by_name["Blancs de poulet"].quantity == "400 g"
    # "Picard Chemin Vert" est normalisé sur le nom exact du magasin favori "Picard"
    assert by_name["Poêlée de légumes surgelée"].store == "Picard"
    assert by_name["Steaks hachés surgelés"].store == "Picard"
    assert by_name["Crème fraîche"].store == "E.Leclerc Express"
    assert by_name["Crème fraîche"].quantity == "400 ml"
    assert set(by_name["Crème fraîche"].from_meals) == {"Poulet curry riz", "Quiche lorraine"}
    assert by_name["Œufs"].store == "Auchan"
    assert by_name["Œufs"].quantity == "6 œufs"


def test_bridge_meal_plan_preview_and_apply_merges_with_existing_groceries(tmp_path: Path) -> None:
    """Workflow complet Bridge : aperçu avec détection de fusion puis confirmation dans config.json."""
    data_dir = tmp_path / "appdata"
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    cfg = cfg_manager.load()
    cfg.grocery_items = [
        GroceryItemInput(name="Blancs de poulet", store="Otera", quantity="500 g"),
    ]
    cfg_manager.save(cfg)

    fake_client = MagicMock()
    fake_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(
            {
                "ingredients": [
                    {
                        "name": "Blancs de poulet",
                        "quantity": "500 g",
                        "store": "Otera",
                        "aisle": "Boucherie/Frais",
                        "from_meals": ["Poulet curry riz"],
                    },
                    {
                        "name": "Riz basmati",
                        "quantity": "500 g",
                        "store": "E.Leclerc Express",
                        "aisle": "Épicerie",
                        "from_meals": ["Poulet curry riz"],
                    },
                ],
                "summary": "2 ingrédients extraits pour Poulet curry riz.",
            },
            ensure_ascii=False,
        )
    )
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_manager,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
        gemini_service=GeminiSchedulerService(api_key="AIza-test", client=fake_client),
    )

    # 1. Génération de l'aperçu (détecte la fusion 500 g + 500 g -> 1 kg pour Blancs de poulet)
    preview_resp = bridge.generate_groceries_from_meals(
        [{"dish_name": "Poulet curry riz", "meal_type": "dinner", "servings": 2}]
    )
    assert preview_resp["ok"] is True
    preview_items = preview_resp["data"]["ingredients"]
    assert len(preview_items) == 2

    chicken_prev = next(it for it in preview_items if it["name"] == "Blancs de poulet")
    assert chicken_prev["will_merge"] is True
    assert chicken_prev["merged_quantity"] == "1 kg"

    rice_prev = next(it for it in preview_items if it["name"] == "Riz basmati")
    assert rice_prev["will_merge"] is False
    assert rice_prev["store"] == "Supermarché"

    # 2. Confirmation et fusion dans la liste de courses persistée
    apply_resp = bridge.apply_meal_groceries(preview_items)
    assert apply_resp["ok"] is True
    assert apply_resp["data"]["added_count"] == 1
    assert apply_resp["data"]["merged_count"] == 1

    reloaded = cfg_manager.load(force_reload=True)
    assert len(reloaded.meal_plan) == 1
    assert reloaded.meal_plan[0].dish_name == "Poulet curry riz"
    by_name = {it.name: it for it in reloaded.grocery_items}
    assert by_name["Blancs de poulet"].quantity == "1 kg"
    assert by_name["Riz basmati"].store == "Supermarché"
    assert by_name["Riz basmati"].quantity == "500 g"


def test_meals_to_groceries_local_fallback_on_402_or_429() -> None:
    """Vérifie le repli local déterministe de `meals_to_groceries` si Gemini renvoie 402 ou 429."""

    class FailingModels:
        def generate_content(self, *, model: str, contents: str, config: dict):
            raise RuntimeError("429 RESOURCE_EXHAUSTED: Free Tier quota exceeded")

    fake_client = SimpleNamespace(models=FailingModels())
    gemini = GeminiSchedulerService(api_key="AIza-test", client=fake_client)
    meals = [
        MealPlanEntry(dish_name="Poulet curry riz", meal_type="dinner", servings=2),
        MealPlanEntry(dish_name="Poêlée de légumes & steaks hachés", meal_type="lunch", servings=2),
    ]

    sample_stores = [
        GroceryStore(name="Otera"),
        GroceryStore(name="Picard"),
        GroceryStore(name="E.Leclerc Express"),
        GroceryStore(name="Auchan"),
    ]
    proposal = gemini.meals_to_groceries(meals, available_stores=sample_stores)
    assert len(proposal.ingredients) >= 4
    assert "hors-ligne" in proposal.summary.lower() or "local" in proposal.summary.lower()
    stores_used = {ing.store for ing in proposal.ingredients}
    assert stores_used <= {"Otera", "Picard", "E.Leclerc Express", "Auchan"}
    assert all(ing.quantity.strip() for ing in proposal.ingredients)
