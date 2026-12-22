/**
 * SmartPlanner — Module Navigation & Sous-onglets (`window.SmartPlanner.navigation`).
 * Gère les 5 vues principales, les sous-onglets exclusifs (Tâches, Courses & RDV, Réglages)
 * et le tiroir latéral de la vue Semaine, tout en respectant les règles par profil.
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const stateMod = sp.state || {};
  const bridgeMod = sp.bridge || {};
  const uiMod = sp.components || {};

  const state = stateMod.state || {};
  const saveSubtabSession = bridgeMod.saveSubtabSession || (() => {});
  const restoreSubtabSession = bridgeMod.restoreSubtabSession || ((_g, fb) => fb);
  const applyExclusivePaneState = uiMod.applyExclusivePaneState || (() => {});

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

  function resolveTasksSubtab(tabKey) {
    return tabKey === "ideas" ? "ideas" : "todo";
  }

  function resolveGroceriesSubtab(tabKey, showDriveTab = true) {
    const valid = showDriveTab
      ? { list: 1, drive: 1, appointments: 1 }
      : { list: 1, appointments: 1 };
    return valid[tabKey] ? tabKey : "list";
  }

  function resolveSettingsSubtab(tabKey) {
    const aliases = {
      profile: "profile",
      daily: "profile",
      recurring: "recurring",
      routines: "recurring",
      rules: "recurring",
      transport: "transport",
      agenda: "transport",
      appearance: "appearance",
      ai: "appearance",
    };
    return aliases[tabKey] || "profile";
  }

  function resolveNavigationTarget(viewKey, subtab = null) {
    if (viewKey === "appointments") {
      return { view: "groceries", subtab: "appointments" };
    }
    return { view: viewKey, subtab };
  }

  function setTasksSubtab(tabKey) {
    const key = resolveTasksSubtab(tabKey);
    state.tasksSubtab = key;
    saveSubtabSession("tasks", key);
    if (typeof document !== "undefined") {
      document.querySelectorAll("#tasks-subtabs .subtab-btn").forEach((b) => {
        const active = b.dataset.tasksSubtab === key;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", active ? "true" : "false");
      });
    }
    applyExclusivePaneState($("tasks-pane-todo"), key === "todo");
    applyExclusivePaneState($("tasks-pane-ideas"), key === "ideas");
    return key;
  }

  function setGroceriesSubtab(tabKey) {
    const showDriveTab = !(state.profileUi && state.profileUi.show_drive_auto_tab === false);
    const key = resolveGroceriesSubtab(tabKey, showDriveTab);
    state.groceriesSubtab = key;
    saveSubtabSession("groceries", key);
    if (typeof document !== "undefined") {
      document.querySelectorAll("#groceries-subtabs .subtab-btn").forEach((b) => {
        const active = b.dataset.groceriesSubtab === key;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", active ? "true" : "false");
      });
    }
    applyExclusivePaneState($("groceries-pane-list"), key === "list");
    applyExclusivePaneState($("groceries-pane-drive"), showDriveTab && key === "drive");
    applyExclusivePaneState($("view-appointments"), key === "appointments");
    return key;
  }

  function setSettingsSubtab(tabKey) {
    const key = resolveSettingsSubtab(tabKey);
    state.settingsSubtab = key;
    saveSubtabSession("settings", key);
    if (typeof document !== "undefined") {
      document.querySelectorAll("#settings-subtabs .subtab-btn").forEach((b) => {
        const active = b.dataset.settingsSubtab === key;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", active ? "true" : "false");
      });
    }
    const panes = {
      profile: $("settings-pane-profile"),
      recurring: $("settings-pane-recurring"),
      transport: $("settings-pane-transport"),
      appearance: $("settings-pane-appearance"),
    };
    Object.keys(panes).forEach((k) => {
      applyExclusivePaneState(panes[k], k === key);
    });
    if (typeof document !== "undefined") {
      const scroller = document.querySelector("#view-settings .settings-scroll");
      if (scroller) scroller.scrollTop = 0;
    }
    return key;
  }

  function setWeekDrawerOpen(open, userAction = false) {
    if (userAction) state.weekDrawerUserToggled = true;
    const drawer = $("planning-side-drawer");
    const btn = $("btn-toggle-week-drawer");
    if (drawer) drawer.classList.toggle("hidden", !open);
    if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
  }

  function navigate(viewKey, subtab = null) {
    const target = resolveNavigationTarget(viewKey, subtab);
    if (state.activeView !== target.view) {
      state.activeView = target.view;
      if (typeof document !== "undefined") {
        document.querySelectorAll(".nav-item").forEach((btn) => {
          btn.classList.toggle("active", btn.dataset.view === target.view);
        });
        document.querySelectorAll(".view").forEach((sec) => {
          sec.classList.toggle("active", sec.id === `view-${target.view}`);
        });
      }
    }
    if (target.view === "tasks" && target.subtab) {
      setTasksSubtab(target.subtab);
    } else if (target.view === "groceries" && target.subtab) {
      setGroceriesSubtab(target.subtab);
    } else if (target.view === "settings" && target.subtab) {
      setSettingsSubtab(target.subtab);
    }
  }

  function restoreAllSubtabs() {
    setTasksSubtab(restoreSubtabSession("tasks", "todo"));
    setGroceriesSubtab(restoreSubtabSession("groceries", "list"));
    setSettingsSubtab(restoreSubtabSession("settings", "profile"));
  }

  const navigationModule = {
    resolveTasksSubtab,
    resolveGroceriesSubtab,
    resolveSettingsSubtab,
    resolveNavigationTarget,
    setTasksSubtab,
    setGroceriesSubtab,
    setSettingsSubtab,
    setWeekDrawerOpen,
    navigate,
    restoreAllSubtabs,
  };

  sp.navigation = navigationModule;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = navigationModule;
  }
})(typeof window !== "undefined" ? window : globalThis);
