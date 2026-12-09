/**
 * SmartPlanner — Module Bridge Python & Persistance navigateur (`window.SmartPlanner.bridge`).
 * Point de jonction unique vers `window.pywebview.api`, `sessionStorage` et `localStorage`.
 */
(function (root) {
  "use strict";

  const stateMod = (root.SmartPlanner && root.SmartPlanner.state) || {};
  const SUBTAB_STORAGE = stateMod.SUBTAB_STORAGE || {
    tasks: "sp_subtab_tasks",
    groceries: "sp_subtab_groceries",
    settings: "sp_subtab_settings",
  };
  const GROCERY_HISTORY_KEY = stateMod.GROCERY_HISTORY_KEY || "smartplanner_grocery_history_v1";

  async function callApi(method, ...args) {
    const api = root.pywebview && root.pywebview.api;
    if (!api || typeof api[method] !== "function") {
      throw new Error("Pont Python indisponible.");
    }
    const resp = await api[method](...args);
    if (!resp || resp.ok !== true) {
      throw new Error((resp && resp.error) || "Une erreur inattendue est survenue.");
    }
    return resp.data;
  }

  function saveSubtabSession(group, key) {
    try {
      if (typeof sessionStorage !== "undefined" && SUBTAB_STORAGE[group]) {
        sessionStorage.setItem(SUBTAB_STORAGE[group], key);
      }
    } catch (_e) {
      // Ignore storage errors
    }
  }

  function restoreSubtabSession(group, fallback) {
    try {
      if (typeof sessionStorage !== "undefined" && SUBTAB_STORAGE[group]) {
        return sessionStorage.getItem(SUBTAB_STORAGE[group]) || fallback;
      }
      return fallback;
    } catch (_e) {
      return fallback;
    }
  }

  function persistThemePreference(themeKey) {
    try {
      if (root.localStorage) {
        root.localStorage.setItem("smartplanner_theme", themeKey);
      }
    } catch (_e) {
      // Ignore storage errors
    }
  }

  function getGroceryHistoryKey(profileId) {
    const pid = String(profileId || "").trim();
    return pid && pid !== "default" ? `${GROCERY_HISTORY_KEY}_${pid}` : GROCERY_HISTORY_KEY;
  }

  function loadGroceryHistory(profileId) {
    try {
      if (!root.localStorage) return [];
      const raw = root.localStorage.getItem(getGroceryHistoryKey(profileId));
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.filter((x) => x && x.name) : [];
    } catch (_e) {
      return [];
    }
  }

  function recordGroceryHistory(name, store, quantity = "", profileId = "default") {
    const cleanName = String(name || "").trim();
    const cleanStore = String(store || "").trim();
    const cleanQty = String(quantity || "").trim();
    if (!cleanName) return [];
    const key = `${cleanName.toLowerCase()}|${cleanStore.toLowerCase()}`;
    const list = loadGroceryHistory(profileId);
    const existing = list.find((it) => it.key === key);
    if (existing) {
      existing.count = Number(existing.count || 1) + 1;
      existing.lastUsed = Date.now();
      if (cleanQty) existing.quantity = cleanQty;
    } else {
      list.push({
        key,
        name: cleanName,
        store: cleanStore,
        quantity: cleanQty,
        count: 1,
        lastUsed: Date.now(),
      });
    }
    const trimmed = list
      .sort((a, b) => (Number(b.count || 0) - Number(a.count || 0)) || (Number(b.lastUsed || 0) - Number(a.lastUsed || 0)))
      .slice(0, 20);
    try {
      if (root.localStorage) {
        root.localStorage.setItem(getGroceryHistoryKey(profileId), JSON.stringify(trimmed));
      }
    } catch (_e) {
      // Ignore storage quota errors
    }
    return trimmed;
  }

  const bridgeModule = {
    callApi,
    saveSubtabSession,
    restoreSubtabSession,
    persistThemePreference,
    getGroceryHistoryKey,
    loadGroceryHistory,
    recordGroceryHistory,
  };

  root.SmartPlanner = root.SmartPlanner || {};
  root.SmartPlanner.bridge = bridgeModule;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = bridgeModule;
  }
})(typeof window !== "undefined" ? window : globalThis);
