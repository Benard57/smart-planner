"""Tests d'intégrité de l'architecture modulaire frontend (`src/ui/web/js/` + `app.js`)."""

from __future__ import annotations

import inspect
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from src.ui.app import get_web_index_path
from src.ui.bridge import SmartPlannerBridge

WEB_DIR = get_web_index_path().parent

EXPECTED_MODULE_ORDER = [
    "js/state.js",
    "js/bridge.js",
    "js/formatters.js",
    "js/ui/components.js",
    "js/ui/places_picker.js",
    "js/ui/places_map.js",
    "js/navigation.js",
    "js/profile.js",
    "js/views/tasks.js",
    "js/views/overview.js",
    "js/views/week.js",
    "js/views/groceries.js",
    "js/views/settings.js",
    "js/ui/quick_modal.js",
    "app.js",
]


def _all_web_js_files() -> list[Path]:
    return sorted(WEB_DIR.rglob("*.js"))


def test_modular_scripts_exist_and_load_in_dependency_order() -> None:
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    positions: list[int] = []
    for rel_src in EXPECTED_MODULE_ORDER:
        assert (WEB_DIR / rel_src).is_file(), f"Module manquant : {rel_src}"
        tag = f'<script src="{rel_src}"></script>'
        pos = html.find(tag)
        assert pos != -1, f"Balise script absente dans index.html : {tag}"
        positions.append(pos)

    assert positions == sorted(positions), "Ordre de chargement des modules JS incorrect dans index.html"


def test_all_web_js_dom_ids_and_bridge_calls_are_valid() -> None:
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    html_ids = set(re.findall(r'id="([^"]+)"', html))
    bridge_methods = {
        name
        for name, _ in inspect.getmembers(SmartPlannerBridge, predicate=inspect.isfunction)
        if not name.startswith("_")
    }

    for js_file in _all_web_js_files():
        content = js_file.read_text(encoding="utf-8")
        dom_ids = set(re.findall(r'\$\("([^"]+)"\)', content))
        missing_ids = dom_ids - html_ids
        assert not missing_ids, f"IDs DOM introuvables dans {js_file.name} : {sorted(missing_ids)}"

        api_calls = set(re.findall(r'callApi\("([^"]+)"', content))
        missing_methods = api_calls - bridge_methods
        assert not missing_methods, f"Méthodes Bridge inconnues dans {js_file.name} : {sorted(missing_methods)}"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js requis pour la vérification syntaxique JS")
def test_all_web_js_files_pass_node_syntax_check() -> None:
    js_files = _all_web_js_files()
    assert len(js_files) >= len(EXPECTED_MODULE_ORDER)
    for js_file in js_files:
        res = subprocess.run(
            ["node", "--check", str(js_file)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert res.returncode == 0, f"Erreur syntaxique JS dans {js_file}: {res.stderr}"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js requis pour les tests unitaires JS")
def test_js_foundation_modules_behavior_in_node() -> None:
    script = r"""
const path = require("path");
const webDir = process.argv[1];
const stateMod = require(path.join(webDir, "js", "state.js"));
const bridgeMod = require(path.join(webDir, "js", "bridge.js"));
const fmtMod = require(path.join(webDir, "js", "formatters.js"));
const uiMod = require(path.join(webDir, "js", "ui", "components.js"));

// 1. Isolation d'état lors d'un changement de profil
const s = stateMod.createInitialState();
s.tasks = [{ id: "t-1", raw_text: "Test" }];
s.proposals = [{ id: "p-1" }];
s.routines = [{ id: "r-1" }];
s.dismissedInboxIds.add("v-1");
stateMod.resetProfileScopedState(s);

// 2. Clé d'historique courses isolée par profil
const keyDefault = bridgeMod.getGroceryHistoryKey("default");
const keyMatteo = bridgeMod.getGroceryHistoryKey("matteo");

// 3. Règles pures : train Lorraine TGV jamais classé comme trajet tram
const trainIsCommute = fmtMod.isCommuteEvent({ category: "train", title: "TGV INOUI Lorraine TGV" });
const trainTextIsCommute = fmtMod.isCommuteEvent({ title: "Lille Europe - Lorraine TGV" });
const tramIsCommute = fmtMod.isCommuteEvent({ category: "commute", title: "Tram T1 Chemin Vert" });

// 4. État vide guidé + échappement XSS
const emptyHtml = uiMod.renderEmptyState({
  title: "Rien <script>alert(1)</script>",
  description: "Ajoute une tâche.",
  actionLabel: "+ Ajouter",
  actionAttr: "data-empty-focus",
  actionValue: "task-input",
});

console.log(JSON.stringify({
  resetTasksLen: s.tasks.length,
  resetProposalsLen: s.proposals.length,
  resetRoutinesLen: s.routines.length,
  resetDismissedSize: s.dismissedInboxIds.size,
  keyDefault,
  keyMatteo,
  trainIsCommute,
  trainTextIsCommute,
  tramIsCommute,
  dur90: fmtMod.formatDurationCompact(90),
  aislePicard: fmtMod.classifyGroceryAisle("Poêlée", "Picard"),
  fixedEvent: fmtMod.isFixedEventTitle("Dentiste jeudi à 14h30"),
  deadlineTask: fmtMod.isFixedEventTitle("Finir TP avant jeudi 14h30"),
  emptyHtml,
}));
"""
    res = subprocess.run(
        ["node", "-e", script, str(WEB_DIR)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    out = json.loads(res.stdout)
    assert out["resetTasksLen"] == 0
    assert out["resetProposalsLen"] == 0
    assert out["resetRoutinesLen"] == 0
    assert out["resetDismissedSize"] == 0
    assert out["keyDefault"] != out["keyMatteo"]
    assert out["keyMatteo"].endswith("_matteo")
    assert out["trainIsCommute"] is False
    assert out["trainTextIsCommute"] is False
    assert out["tramIsCommute"] is True
    assert out["dur90"] == "1h30"
    assert out["aislePicard"] == "Frais" or out["aislePicard"] == "Autre"
    assert out["fixedEvent"] is True
    assert out["deadlineTask"] is False
    assert "<script>" not in out["emptyHtml"]
    assert "empty-state-title" in out["emptyHtml"]
    assert 'data-empty-focus="task-input"' in out["emptyHtml"]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js requis pour les tests unitaires JS")
def test_js_navigation_and_profile_modules_behavior_in_node() -> None:
    script = r"""
const path = require("path");
const webDir = process.argv[1];
require(path.join(webDir, "js", "state.js"));
require(path.join(webDir, "js", "bridge.js"));
require(path.join(webDir, "js", "formatters.js"));
require(path.join(webDir, "js", "ui", "components.js"));
const navMod = require(path.join(webDir, "js", "navigation.js"));
const profMod = require(path.join(webDir, "js", "profile.js"));

// 1. Navigation : Drive masqué pour Mattéo, autorisé pour Chloé, alias appointments
const matteoDrive = navMod.resolveGroceriesSubtab("drive", false);
const chloeDrive = navMod.resolveGroceriesSubtab("drive", true);
const apptTarget = navMod.resolveNavigationTarget("appointments");

// 2. Résumé transports générique (à pied vs transports en commun)
const walkVm = profMod.computeTransportSummaryViewModel(
  {
    transport: {
      home_address: "10 Rue Exemple, Lyon",
      nearest_tram_stop: "Bellecour",
      walk_to_tram_minutes: 3,
      tram_ride_minutes: 8,
      commute_mode: "walk",
      walk_minutes_by_destination: { default: 12 },
      main_train_route: "Lyon – Paris",
    },
    constraints: { noisy_task_start: "09:00", noisy_task_end: "22:00" },
  },
  { profile_id: "alex" }
);

const transitVm = profMod.computeTransportSummaryViewModel(
  {
    transport: {
      home_address: "20 Avenue Exemple, Bordeaux",
      nearest_tram_stop: "Quinconces",
      walk_to_tram_minutes: 6,
      tram_ride_minutes: 10,
      campus_walk_minutes: 4,
      commute_mode: "transit",
    },
    constraints: { noisy_task_start: "09:00", noisy_task_end: "20:00" },
  },
  { profile_id: "camille" }
);

const emptyTransitVm = profMod.computeTransportSummaryViewModel(
  {
    transport: {
      home_address: "5 Rue des Lilas, Metz",
      nearest_tram_stop: "",
      commute_mode: "transit",
    },
    constraints: {},
  },
  { profile_id: "test" }
);

const carVm = profMod.computeTransportSummaryViewModel(
  {
    transport: {
      home_address: "5 Rue des Lilas, Metz",
      commute_mode: "drive",
    },
    constraints: { commute_minutes: 18 },
  },
  { profile_id: "test" }
);

// 3. Activité souple avec trajets aller/retour
const flexSlot = profMod.selectIdealFlexibleSlot(
  { id: "sport", title: "Sport", duration_minutes: 70, commute_minutes: 27 },
  [
    { start_iso: "2026-12-09T10:00:00+01:00", end_iso: "2026-12-09T11:30:00+01:00", duration_minutes: 90 },
    { start_iso: "2026-12-09T14:00:00+01:00", end_iso: "2026-12-09T16:15:00+01:00", duration_minutes: 135 },
  ]
);

console.log(JSON.stringify({
  matteoDrive,
  chloeDrive,
  apptTarget,
  walkVm,
  transitVm,
  emptyTransitVm,
  carVm,
  flexSlotStart: flexSlot ? flexSlot.start_iso : null,
}));
"""
    res = subprocess.run(
        ["node", "-e", script, str(WEB_DIR)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    out = json.loads(res.stdout)
    assert out["matteoDrive"] == "list"
    assert out["chloeDrive"] == "drive"
    assert out["apptTarget"] == {"view": "groceries", "subtab": "appointments"}

    w = out["walkVm"]
    assert "À pied (12 min estimé)" in w["commutePillText"]
    assert w["isDirectMode"] is True
    assert w["noisyStart"] == "09:00" and w["noisyEnd"] == "22:00"
    assert w["showTrainStationMargin"] is True

    t = out["transitVm"]
    assert "20 min porte-à-porte" in t["commutePillText"]
    assert t["hasDetectedStop"] is True
    assert t["noisyStart"] == "09:00" and t["noisyEnd"] == "20:00"
    assert t["showTrainStationMargin"] is False

    et = out["emptyTransitVm"]
    assert et["hasDetectedStop"] is False
    assert et["stopName"] == ""
    assert "non détecté" in et["commutePillText"].lower()
    assert "Arrêt proche" not in et["commutePillText"]

    cv = out["carVm"]
    assert cv["isCar"] is True
    assert cv["isDirectMode"] is True
    assert "En voiture (18 min estimé)" in cv["commutePillText"]

    assert out["flexSlotStart"] == "2026-12-09T14:00:00+01:00"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js requis pour les tests unitaires JS")
def test_js_view_modules_load_and_export_clean_interfaces_in_node() -> None:
    script = r"""
const path = require("path");
const webDir = process.argv[1];
const stateMod = require(path.join(webDir, "js", "state.js"));
require(path.join(webDir, "js", "bridge.js"));
require(path.join(webDir, "js", "formatters.js"));
require(path.join(webDir, "js", "ui", "components.js"));
require(path.join(webDir, "js", "navigation.js"));
require(path.join(webDir, "js", "profile.js"));
const tasksView = require(path.join(webDir, "js", "views", "tasks.js"));
const overviewView = require(path.join(webDir, "js", "views", "overview.js"));
const weekView = require(path.join(webDir, "js", "views", "week.js"));

// Vérifie formatFreeGapLabel + renderEventPillHtml (train sans "Annuler ce cours") + getTaskRemainingDuration
const gapLabel = weekView.formatFreeGapLabel({
  start_iso: "2026-12-09T14:00:00+01:00",
  end_iso: "2026-12-09T16:00:00+01:00",
  duration_minutes: 120,
});
const trainPillHtml = weekView.renderEventPillHtml({
  id: "train-1",
  title: "TGV INOUI Lille Europe → Lorraine TGV",
  category: "train",
  time_label: "16:30 – 19:15",
  can_dismiss: false,
});
const remaining = tasksView.getTaskRemainingDuration({ duration_minutes: 90, remaining_minutes: 45 });

// Vérifie findCompatibleFreeSlotForTask sur overview
stateMod.state.upcomingFreeSlots = [
  { start_iso: "2026-12-09T10:00:00+01:00", end_iso: "2026-12-09T10:30:00+01:00", duration_minutes: 30 },
  { start_iso: "2026-12-09T14:00:00+01:00", end_iso: "2026-12-09T15:30:00+01:00", duration_minutes: 90 },
];
overviewView.configure({ getTaskRemainingDuration: tasksView.getTaskRemainingDuration });
const compat = overviewView.findCompatibleFreeSlotForTask({ duration_minutes: 60 });

console.log(JSON.stringify({
  gapLabel,
  trainHasCancelBtn: trainPillHtml.includes("Annuler ce cours"),
  trainHasCatClass: trainPillHtml.includes("cat-train"),
  remaining,
  compatStart: compat ? compat.start_iso : null,
}));
"""
    res = subprocess.run(
        ["node", "-e", script, str(WEB_DIR)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    out = json.loads(res.stdout)
    assert out["gapLabel"] == "14:00–16:00 · 2h"
    assert out["trainHasCancelBtn"] is False
    assert out["trainHasCatClass"] is True
    assert out["remaining"] == 45
    assert out["compatStart"] == "2026-12-09T14:00:00+01:00"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js requis pour les tests unitaires JS")
def test_js_brique4_modules_load_and_export_clean_interfaces_in_node() -> None:
    script = r"""
const path = require("path");
const webDir = process.argv[1];
require(path.join(webDir, "js", "state.js"));
require(path.join(webDir, "js", "bridge.js"));
require(path.join(webDir, "js", "formatters.js"));
require(path.join(webDir, "js", "ui", "components.js"));
require(path.join(webDir, "js", "navigation.js"));
require(path.join(webDir, "js", "profile.js"));
const groceriesView = require(path.join(webDir, "js", "views", "groceries.js"));
const settingsView = require(path.join(webDir, "js", "views", "settings.js"));
const quickModal = require(path.join(webDir, "js", "ui", "quick_modal.js"));

const storeNames = groceriesView.STORE_PRESETS.map((s) => s.name);
const id1 = groceriesView.nextGroceryId();
const id2 = groceriesView.nextGroceryId();

console.log(JSON.stringify({
  storeNames,
  id1,
  id2,
  hasSaveSettings: typeof settingsView.handleSaveSettings === "function",
  hasRefreshAgenda: typeof settingsView.refreshAgenda === "function",
  hasDismissCourse: typeof settingsView.handleDismissIcsCourse === "function",
  hasOpenQuickModal: typeof quickModal.openQuickModal === "function",
  hasCloseQuickModal: typeof quickModal.closeQuickModal === "function",
}));
"""
    res = subprocess.run(
        ["node", "-e", script, str(WEB_DIR)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    out = json.loads(res.stdout)
    assert "Supermarché" in out["storeNames"]
    assert "Primeur / Frais" in out["storeNames"]
    assert "Surgelés" in out["storeNames"]
    assert out["id1"] == "g-1" and out["id2"] == "g-2"
    assert out["hasSaveSettings"] is True
    assert out["hasRefreshAgenda"] is True
    assert out["hasDismissCourse"] is True
    assert out["hasOpenQuickModal"] is True
    assert out["hasCloseQuickModal"] is True


def test_apple_design_css_craft_accessibility_and_zero_hardcoded_colors() -> None:
    css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")

    # 1. Classes & variables de thème existantes strictement conservées
    for token in (".btn-primary", ".btn-secondary", ".btn-ghost", ".tab", "--ease-out", "font-optical-sizing: auto"):
        assert token in css, f"Token CSS manquant : {token}"

    # 2. Zéro `transition: all` (Emil Kowalski / performance GPU)
    assert re.search(r"transition\s*:\s*all\b", css) is None

    # 3. Stabilité layout & accessibilité Apple Design
    assert "scrollbar-gutter: stable;" in css
    assert "color-scheme: light;" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert "@media (prefers-reduced-transparency: reduce)" in css
    assert "@media (prefers-contrast: more)" in css
    assert "transform-origin: top right;" in css
    assert "transform-origin: top left;" in css

    # 4. Zéro couleur en dur dans toute la section Apple Design & États vides guidés
    marker = "/* États vides guidés & actions claires sur Tâches"
    idx = css.find(marker)
    assert idx != -1
    tail_css = css[idx:]
    assert re.search(r"#[0-9a-fA-F]{3,8}\b", tail_css) is None, "Couleur hex en dur détectée dans la section Apple Design !"
    assert re.search(r"\brgba?\s*\(", tail_css) is None, "Couleur rgb/rgba en dur détectée dans la section Apple Design !"


def test_v041_universal_ux_and_depersonalization_guards() -> None:
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    settings_js = (WEB_DIR / "js" / "views" / "settings.js").read_text(encoding="utf-8")
    quick_modal_js = (WEB_DIR / "js" / "ui" / "quick_modal.js").read_text(encoding="utf-8")
    groceries_js = (WEB_DIR / "js" / "views" / "groceries.js").read_text(encoding="utf-8")

    # UX-2 : Onglet Récurrents dédié séparé de Profil
    assert 'data-settings-subtab="recurring"' in html
    assert 'id="settings-pane-recurring"' in html

    # UX-3 : 4 accordéons distincts dans Avancé (IA, Ollama, Webhook/API tâches, OTA)
    for acc_id in ("advanced-accordion-ai", "card-ai-provider", "card-tasks-api", "card-ota-manifest-url"):
        assert f'<details class="advanced-sub-accordion" id="{acc_id}">' in html

    # UX-5 : Sélecteurs d'heure <input type="time"> au lieu de champs texte bruts
    assert 'type="time" id="input-dyn-fallback"' in html
    assert 'type="time" id="qm-rec-fallback"' in quick_modal_js

    # UX-5 / T49 : Message d'état vide sur Agendas Google personnels + suppression du libellé ambigu "emploi du temps Android"
    assert "emploi du temps Android" not in settings_js
    assert "emploi du temps Android" not in html
    assert 'id="settings-personal-calendars"><span class="hint-text">' in html
    assert "agendas personnels" in settings_js.lower()

    # UX-5 : Dédoublonnage des boutons "+ Ajouter" concurrents
    assert ">+ Ajout rapide</button>" in html
    assert ">+ Ajouter</button>" not in html
    assert ">+ Ajouter</button>" not in groceries_js

    # Dépersonnalisation universelle : zéro Picnic, tonus, Benard57, btn-restore-key dans l'UI
    for forbidden in ("picnic", "tonus", "benard57", "btn-restore-key"):
        assert forbidden not in html.lower(), f"Occurrence indésirable dans index.html : {forbidden}"
    assert "picnic" not in groceries_js.lower()
