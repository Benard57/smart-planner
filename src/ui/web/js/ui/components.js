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

  /**
   * Calcule la prochaine valeur bornée d'un champ numérique (utilisé par le stepper DA et le clavier).
   */
  function stepNumberValue(rawValue, direction, opts = {}) {
    const dir = direction < 0 ? -1 : 1;
    const baseStep = Number(opts.step);
    const step = Number.isFinite(baseStep) && baseStep > 0 ? baseStep : 1;
    const effectiveStep = opts.shift ? step * 5 : step;
    const min = opts.min !== undefined && opts.min !== "" && opts.min !== null ? Number(opts.min) : -Infinity;
    const max = opts.max !== undefined && opts.max !== "" && opts.max !== null ? Number(opts.max) : Infinity;

    const str = String(rawValue ?? "").trim();
    let current = str === "" ? NaN : Number(str);
    if (!Number.isFinite(current)) {
      if (Number.isFinite(min)) {
        current = dir > 0 ? min : min;
      } else {
        current = 0;
      }
      return Math.min(max, Math.max(min, current));
    }

    const nextRaw = current + dir * effectiveStep;
    const clamped = Math.min(max, Math.max(min, nextRaw));
    // Évite les artefacts flottants (ex: 0.30000000000000004)
    const decimals = String(effectiveStep).includes(".")
      ? String(effectiveStep).split(".")[1].length
      : 0;
    return decimals > 0 ? Number(clamped.toFixed(decimals)) : Math.round(clamped);
  }

  function _syncSingleNumberStepper(inputEl) {
    if (!inputEl || !inputEl.parentElement) return;
    const wrap = inputEl.parentElement;
    if (!wrap.classList.contains("sp-num-stepper")) return;
    const decBtn = wrap.querySelector('[data-sp-step="-1"]');
    const incBtn = wrap.querySelector('[data-sp-step="1"]');
    const disabled = Boolean(inputEl.disabled || inputEl.readOnly);
    wrap.classList.toggle("is-disabled", disabled);

    const min = inputEl.min !== "" ? Number(inputEl.min) : -Infinity;
    const max = inputEl.max !== "" ? Number(inputEl.max) : Infinity;
    const val = inputEl.value.trim() === "" ? NaN : Number(inputEl.value);

    if (decBtn) {
      decBtn.disabled = disabled || (Number.isFinite(val) && val <= min);
    }
    if (incBtn) {
      incBtn.disabled = disabled || (Number.isFinite(val) && val >= max);
    }
  }

  function syncNumberSteppers(rootEl = null) {
    const scope = rootEl || (typeof document !== "undefined" ? document : null);
    if (!scope || typeof scope.querySelectorAll !== "function") return;
    scope.querySelectorAll('input[type="number"][data-sp-num-enhanced="1"]').forEach(_syncSingleNumberStepper);
  }

  function _attachHoldRepeat(btn, onTrigger) {
    let delayTimer = null;
    let repeatTimer = null;
    const clearTimers = () => {
      if (delayTimer) {
        clearTimeout(delayTimer);
        delayTimer = null;
      }
      if (repeatTimer) {
        clearInterval(repeatTimer);
        repeatTimer = null;
      }
    };
    btn.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0 || btn.disabled) return;
      ev.preventDefault();
      onTrigger(ev.shiftKey);
      clearTimers();
      delayTimer = setTimeout(() => {
        repeatTimer = setInterval(() => {
          if (btn.disabled) {
            clearTimers();
            return;
          }
          onTrigger(false);
        }, 80);
      }, 380);
    });
    ["pointerup", "pointerleave", "pointercancel", "blur"].forEach((evtName) => {
      btn.addEventListener(evtName, clearTimers);
    });
  }

  /**
   * Transforme progressivement chaque `<input type="number">` en stepper sur mesure intégré à la DA.
   * Conserve l'élément `<input>` original (même `id`, listeners, validation) sans flèches natives blanches.
   */
  function enhanceNumberInputs(rootEl = null) {
    const scope = rootEl || (typeof document !== "undefined" ? document : null);
    if (!scope || typeof scope.querySelectorAll !== "function") return 0;

    const inputs = scope.querySelectorAll('input[type="number"]:not([data-sp-num-enhanced="1"])');
    let count = 0;

    inputs.forEach((inp) => {
      if (!inp.parentElement) return;
      inp.dataset.spNumEnhanced = "1";
      if (!inp.getAttribute("inputmode")) {
        inp.setAttribute("inputmode", "numeric");
      }

      const wrap = document.createElement("div");
      wrap.className = "sp-num-stepper";
      if (inp.classList.contains("input-compact")) {
        wrap.classList.add("is-compact");
      }
      if (inp.classList.contains("settings-routine-dur")) {
        wrap.classList.add("settings-routine-dur");
      }

      inp.parentElement.insertBefore(wrap, inp);
      wrap.appendChild(inp);

      const unit = (inp.dataset.unit || "").trim();
      if (unit) {
        const unitSpan = document.createElement("span");
        unitSpan.className = "sp-num-unit";
        unitSpan.textContent = unit;
        unitSpan.setAttribute("aria-hidden", "true");
        wrap.appendChild(unitSpan);
      }

      const controls = document.createElement("div");
      controls.className = "sp-num-controls";

      const decBtn = document.createElement("button");
      decBtn.type = "button";
      decBtn.className = "sp-num-btn";
      decBtn.dataset.spStep = "-1";
      decBtn.tabIndex = -1;
      decBtn.setAttribute("aria-label", "Diminuer");
      decBtn.title = "Diminuer (Shift pour ×5)";
      decBtn.innerHTML =
        '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M2.5 6h7"/></svg>';

      const incBtn = document.createElement("button");
      incBtn.type = "button";
      incBtn.className = "sp-num-btn";
      incBtn.dataset.spStep = "1";
      incBtn.tabIndex = -1;
      incBtn.setAttribute("aria-label", "Augmenter");
      incBtn.title = "Augmenter (Shift pour ×5)";
      incBtn.innerHTML =
        '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 2.5v7M2.5 6h7"/></svg>';

      controls.appendChild(decBtn);
      controls.appendChild(incBtn);
      wrap.appendChild(controls);

      const applyStep = (dir, shiftKey = false) => {
        if (inp.disabled || inp.readOnly) return;
        const nextVal = stepNumberValue(inp.value, dir, {
          min: inp.min,
          max: inp.max,
          step: inp.step,
          shift: shiftKey,
        });
        const strVal = String(nextVal);
        if (inp.value !== strVal) {
          inp.value = strVal;
          inp.dispatchEvent(new Event("input", { bubbles: true }));
          inp.dispatchEvent(new Event("change", { bubbles: true }));
        }
        _syncSingleNumberStepper(inp);
      };

      _attachHoldRepeat(decBtn, (shiftKey) => applyStep(-1, shiftKey));
      _attachHoldRepeat(incBtn, (shiftKey) => applyStep(1, shiftKey));

      // Navigation clavier fluide : Flèches Haut/Bas (+ Shift pour pas ×5) sans animation superflue
      inp.addEventListener("keydown", (ev) => {
        if (ev.key === "ArrowUp") {
          ev.preventDefault();
          applyStep(1, ev.shiftKey);
        } else if (ev.key === "ArrowDown") {
          ev.preventDefault();
          applyStep(-1, ev.shiftKey);
        }
      });

      // Empêche le scroll accidentel de modifier un champ numérique au survol/focus
      inp.addEventListener(
        "wheel",
        (ev) => {
          if (document.activeElement === inp) {
            ev.preventDefault();
          }
        },
        { passive: false }
      );

      inp.addEventListener("input", () => _syncSingleNumberStepper(inp));
      inp.addEventListener("change", () => _syncSingleNumberStepper(inp));
      _syncSingleNumberStepper(inp);
      count += 1;
    });

    return count;
  }

  const componentsModule = {
    prefersReducedMotion,
    showToast,
    fillSelect,
    applyExclusivePaneState,
    syncDeadlinePillElement,
    renderEmptyState,
    applyThemeAndColors,
    stepNumberValue,
    enhanceNumberInputs,
    syncNumberSteppers,
  };

  sp.components = componentsModule;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = componentsModule;
  }
})(typeof window !== "undefined" ? window : globalThis);
