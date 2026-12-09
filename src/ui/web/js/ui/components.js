/**
 * SmartPlanner — Composants UI transverses (`window.SmartPlanner.components`).
 * Toasts, états vides guidés, selects, panneaux exclusifs, pastilles deadline et moteur de thèmes.
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const fmt = sp.formatters || {};
  const stateMod = sp.state || {};
  const bridgeMod = sp.bridge || {};

  const escapeHtml = fmt.escapeHtml || ((s) => String(s ?? ""));
  const getDeadlineUrgencyInfo = fmt.getDeadlineUrgencyInfo || (() => null);
  const hexToRgb = fmt.hexToRgb || (() => [101, 25, 38]);
  const tintHex = fmt.tintHex || ((h) => h);
  const shadeHex = fmt.shadeHex || ((h) => h);
  const CATEGORY_TO_CSS_PREFIX = stateMod.CATEGORY_TO_CSS_PREFIX || {
    cours: "course",
    cours_particulier: "dynamic",
    perso: "personal",
    trajet: "commute",
    courses: "courses",
    ia_proposal: "ai",
    routine: "routine",
    soiree: "party",
  };

  function prefersReducedMotion() {
    try {
      return Boolean(root.matchMedia && root.matchMedia("(prefers-reduced-motion: reduce)").matches);
    } catch (_e) {
      return false;
    }
  }

  function showToast(message, kind = "info", durationMs = 4200, actionOpt = null) {
    const container = typeof document !== "undefined" ? document.getElementById("toast-container") : null;
    if (!container) return;
    const toast = document.createElement("div");
    toast.className = `toast ${kind}`;
    toast.textContent = message;
    if (actionOpt && actionOpt.label && typeof actionOpt.onClick === "function") {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "toast-action-link";
      btn.textContent = actionOpt.label;
      btn.addEventListener("click", () => {
        actionOpt.onClick();
        toast.remove();
      });
      toast.appendChild(btn);
    }
    container.appendChild(toast);

    setTimeout(() => {
      const reduced = prefersReducedMotion();
      toast.style.opacity = "0";
      if (!reduced) {
        toast.style.transform = "translateY(8px)";
        toast.style.transition = "opacity 160ms ease, transform 160ms ease";
      } else {
        toast.style.transition = "opacity 120ms ease";
      }
      setTimeout(() => toast.remove(), reduced ? 130 : 180);
    }, durationMs);
  }

  function fillSelect(selectEl, options, selectedValue) {
    if (!selectEl) return;
    const list = options.includes(selectedValue) ? options : [selectedValue, ...options];
    selectEl.innerHTML = list
      .filter(Boolean)
      .map((val) => `<option value="${escapeHtml(val)}">${escapeHtml(val)}</option>`)
      .join("");
    if (selectedValue) {
      selectEl.value = selectedValue;
    }
  }

  function applyExclusivePaneState(paneEl, isActive) {
    if (!paneEl) return;
    paneEl.classList.toggle("active", isActive);
    paneEl.hidden = !isActive;
    paneEl.style.display = isActive ? "flex" : "none";
  }

  function syncDeadlinePillElement(inputEl, labelEl, clearEl, pillBtnEl, baseNow = null) {
    if (!inputEl || !labelEl || !pillBtnEl) return;
    const val = (inputEl.value || "").trim();
    if (!val) {
      labelEl.textContent = "Pour le…";
      pillBtnEl.classList.remove("has-date");
      if (clearEl) clearEl.classList.add("hidden");
      return;
    }
    const info = getDeadlineUrgencyInfo(val, baseNow);
    labelEl.textContent = info ? info.label : `Pour le ${val}`;
    pillBtnEl.classList.add("has-date");
    if (clearEl) clearEl.classList.remove("hidden");
  }

  /**
   * Rend un état vide guidé, lisible et actionnable (zéro cul-de-sac).
   * Utilise exclusivement les classes et variables de thème existantes.
   */
  function renderEmptyState(opts = {}) {
    const title = String(opts.title || "").trim();
    const description = String(opts.description || "").trim();
    const actions = [];

    if (opts.actionLabel && opts.actionAttr && opts.actionValue) {
      const cls = opts.actionClass || "btn btn-secondary btn-sm";
      actions.push(
        `<button class="${escapeHtml(cls)}" type="button" ${escapeHtml(opts.actionAttr)}="${escapeHtml(opts.actionValue)}">${escapeHtml(opts.actionLabel)}</button>`
      );
    }
    if (opts.secondaryLabel && opts.secondaryAttr && opts.secondaryValue) {
      const cls2 = opts.secondaryClass || "btn btn-ghost btn-sm";
      actions.push(
        `<button class="${escapeHtml(cls2)}" type="button" ${escapeHtml(opts.secondaryAttr)}="${escapeHtml(opts.secondaryValue)}">${escapeHtml(opts.secondaryLabel)}</button>`
      );
    }

    const titleHtml = title ? `<p class="empty-state-title">${escapeHtml(title)}</p>` : "";
    const descHtml = description ? `<p class="empty-state-desc">${escapeHtml(description)}</p>` : "";
    const actionsHtml = actions.length > 0 ? `<div class="empty-state-actions">${actions.join("")}</div>` : "";
    return `<div class="empty-state">${titleHtml}${descHtml}${actionsHtml}</div>`;
  }

  function applyThemeAndColors(presetKey, categoryColors, themePresets = null) {
    if (typeof document === "undefined") return;
    const rootEl = document.documentElement;
    const presets = themePresets || (stateMod.state && stateMod.state.themePresets) || {};
    const validKey = presets[presetKey] ? presetKey : "night-bordeaux";
    const preset = presets[validKey] || null;
    const isLight = Boolean(preset && preset.mode === "light");

    rootEl.setAttribute("data-theme", validKey);
    if (bridgeMod.persistThemePreference) {
      bridgeMod.persistThemePreference(validKey);
    }

    rootEl.style.removeProperty("--accent");
    rootEl.style.removeProperty("--accent-hover");
    rootEl.style.removeProperty("--accent-soft");
    rootEl.style.removeProperty("--accent-text");

    if (preset) {
      const badge = document.getElementById("settings-preset-badge");
      if (badge) badge.textContent = preset.label || validKey;
    }

    document.querySelectorAll("#theme-presets-grid .preset-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.preset === validKey);
    });

    const colors = categoryColors || (preset && preset.category_colors) || {};
    Object.entries(CATEGORY_TO_CSS_PREFIX).forEach(([catKey, cssPrefix]) => {
      const hex = colors[catKey];
      if (!hex) return;
      const [r, g, b] = hexToRgb(hex);
      const bgAlpha = 0.16;
      const borderAlpha = isLight ? 0.42 : 0.38;
      rootEl.style.setProperty(`--${cssPrefix}`, hex);
      rootEl.style.setProperty(`--${cssPrefix}-bg`, `rgba(${r}, ${g}, ${b}, ${bgAlpha})`);
      rootEl.style.setProperty(`--${cssPrefix}-border`, `rgba(${r}, ${g}, ${b}, ${borderAlpha})`);
      rootEl.style.setProperty(`--${cssPrefix}-text`, isLight ? shadeHex(hex, 0.34) : tintHex(hex, 0.56));

      const picker = document.querySelector(`.color-picker-input[data-cat-key="${catKey}"]`);
      if (picker && picker.value.toLowerCase() !== hex.toLowerCase()) {
        picker.value = hex;
      }
    });
  }

  const componentsModule = {
    prefersReducedMotion,
    showToast,
    fillSelect,
    applyExclusivePaneState,
    syncDeadlinePillElement,
    renderEmptyState,
    applyThemeAndColors,
  };

  sp.components = componentsModule;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = componentsModule;
  }
})(typeof window !== "undefined" ? window : globalThis);
