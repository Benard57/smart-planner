/**
 * SmartPlanner — Sélecteur de lieux guidé (`window.SmartPlanner.placesPicker`).
 * Recherche multi-sources (BAN + Photon/Nominatim), désambiguïsation claire,
 * badge d'état immédiat (`Vérifié`, `À confirmer`, `Saisie manuelle`),
 * navigation clavier complète et sortie manuelle explicite.
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const bridgeMod = sp.bridge || {};
  const fmt = sp.formatters || {};

  const callApi = bridgeMod.callApi;
  const escapeHtml = fmt.escapeHtml || ((s) => String(s ?? ""));

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

  function _toFiniteOrNull(val) {
    if (val === null || val === undefined || val === "") return null;
    const n = Number(val);
    return Number.isFinite(n) ? n : null;
  }

  /**
   * Normalise un objet lieu (`PlaceLocation` ou chaîne) en structure cohérente.
   */
  function normalizePlaceDraft(raw) {
    if (!raw) {
      return {
        label: "",
        address: "",
        city: "",
        postcode: "",
        lat: null,
        lon: null,
        status: "empty",
        source: "",
      };
    }
    if (typeof raw === "string") {
      const cleaned = raw.trim();
      return {
        label: "",
        address: cleaned,
        city: "",
        postcode: "",
        lat: null,
        lon: null,
        status: cleaned ? "unverified" : "empty",
        source: "",
      };
    }
    const label = String(raw.label || "").trim();
    const address = String(raw.address || "").trim();
    const city = String(raw.city || "").trim();
    const postcode = String(raw.postcode || "").trim();
    const lat = _toFiniteOrNull(raw.lat);
    const lon = _toFiniteOrNull(raw.lon);
    const source = String(raw.source || "").trim();
    let status = String(raw.status || "").trim().toLowerCase();
    const hasCoords = lat !== null && lon !== null;
    const hasText = Boolean(label || address || city);

    if (hasCoords && status !== "manual") {
      status = "verified";
    } else if (!hasText) {
      status = "empty";
    } else if (status === "manual") {
      status = "manual";
    } else {
      status = "unverified";
    }

    return {
      label,
      address,
      city,
      postcode,
      lat: status === "manual" ? null : lat,
      lon: status === "manual" ? null : lon,
      status,
      source: status === "manual" ? "manual" : source,
    };
  }

  function formatPlaceDisplayText(place) {
    const p = normalizePlaceDraft(place);
    if (p.label && p.address && !p.address.toLowerCase().includes(p.label.toLowerCase())) {
      return `${p.label}, ${p.address}`;
    }
    if (p.address && p.city && !p.address.toLowerCase().includes(p.city.toLowerCase())) {
      return `${p.address}, ${p.city}`;
    }
    return p.address || p.label || p.city || "";
  }

  /**
   * Calcule le libellé et le style du badge d'état d'un lieu pour l'UI.
   */
  function computePlaceStatusMeta(rawPlace) {
    const p = normalizePlaceDraft(rawPlace);
    if (p.status === "verified") {
      const locParts = [p.postcode, p.city].filter(Boolean).join(" ").trim();
      const coordsTxt = `${Number(p.lat).toFixed(4)}, ${Number(p.lon).toFixed(4)}`;
      return {
        status: "verified",
        badgeText: "Vérifié ✓",
        badgeClass: "is-verified",
        detailText: locParts || coordsTxt,
      };
    }
    if (p.status === "manual") {
      return {
        status: "manual",
        badgeText: "Saisie manuelle",
        badgeClass: "is-manual",
        detailText: "Non géolocalisé (modifiable à tout moment)",
      };
    }
    if (p.status === "unverified") {
      return {
        status: "unverified",
        badgeText: "À confirmer",
        badgeClass: "is-unverified",
        detailText: "Choisis une proposition ou confirme en saisie manuelle",
      };
    }
    return {
      status: "empty",
      badgeText: "",
      badgeClass: "is-empty",
      detailText: "",
    };
  }

  function _formatDistanceKm(km) {
    if (typeof km !== "number" || !Number.isFinite(km)) return "";
    if (km < 1) {
      return `${Math.max(50, Math.round((km * 1000) / 50) * 50)} m`;
    }
    return `${km.toFixed(1).replace(".", ",")} km`;
  }

  /**
   * Attache un sélecteur de lieu guidé (suggestions multi-sources + badge d'état + mode manuel)
   * sur un champ texte existant.
   */
  function createPlacePicker(opts = {}) {
    const input = typeof opts.input === "string" ? $(opts.input) : opts.input;
    const list = typeof opts.list === "string" ? $(opts.list) : opts.list;
    const statusEl = typeof opts.status === "string" ? $(opts.status) : opts.status;
    const kind = opts.kind || "any";
    const getBiasCoords = typeof opts.getBiasCoords === "function" ? opts.getBiasCoords : () => null;
    const onChange = typeof opts.onChange === "function" ? opts.onChange : () => {};

    let currentPlace = normalizePlaceDraft(null);
    let currentSuggestions = [];
    let isSearching = false;
    let isOffline = false;
    let lastError = "";
    let activeIdx = -1;
    let debounceTimer = null;
    let requestSeq = 0;
    let isDropdownOpen = false;

    function _renderStatus() {
      if (!statusEl) return;
      if (isSearching) {
        statusEl.innerHTML = `<span class="place-status-pill is-searching">Recherche en cours…</span>`;
        statusEl.classList.remove("hidden");
        return;
      }
      const meta = computePlaceStatusMeta(currentPlace);
      if (meta.status === "empty") {
        statusEl.innerHTML = "";
        statusEl.classList.add("hidden");
        return;
      }
      let actionsHtml = "";
      if (meta.status === "unverified") {
        actionsHtml = `
          <span class="place-status-actions">
            <button type="button" class="place-status-link" data-place-action="search">Propositions</button>
            <button type="button" class="place-status-link" data-place-action="manual">Garder en manuel</button>
          </span>
        `;
      } else if (meta.status === "manual") {
        actionsHtml = `
          <span class="place-status-actions">
            <button type="button" class="place-status-link" data-place-action="search">Localiser</button>
            <button type="button" class="place-status-link" data-place-action="clear" title="Effacer">Effacer</button>
          </span>
        `;
      } else if (meta.status === "verified") {
        actionsHtml = `
          <span class="place-status-actions">
            <button type="button" class="place-status-link" data-place-action="clear" title="Effacer ce lieu">Effacer</button>
          </span>
        `;
      }
      const detail = meta.detailText
        ? `<span class="place-status-detail">${escapeHtml(meta.detailText)}</span>`
        : "";
      statusEl.innerHTML = `
        <span class="place-status-pill ${meta.badgeClass}">${escapeHtml(meta.badgeText)}</span>
        ${detail}
        ${actionsHtml}
      `;
      statusEl.classList.remove("hidden");
    }

    function _closeDropdown() {
      isDropdownOpen = false;
      activeIdx = -1;
      if (list) {
        list.classList.add("hidden");
      }
      if (input) {
        input.setAttribute("aria-expanded", "false");
        input.removeAttribute("aria-activedescendant");
      }
    }

    function _updateActiveOption() {
      if (!list) return;
      const buttons = Array.from(list.querySelectorAll(".place-option-btn"));
      buttons.forEach((btn, idx) => {
        const isActive = idx === activeIdx;
        btn.classList.toggle("is-highlighted", isActive);
        btn.setAttribute("aria-selected", isActive ? "true" : "false");
        if (isActive && btn.id && input) {
          input.setAttribute("aria-activedescendant", btn.id);
          if (typeof btn.scrollIntoView === "function") {
            btn.scrollIntoView({ block: "nearest" });
          }
        }
      });
      if (activeIdx < 0 && input) {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function _renderDropdown(queryText) {
      if (!list) return;
      const q = String(queryText || "").trim();
      if (!q) {
        _closeDropdown();
        return;
      }

      const items = currentSuggestions;
      const parts = [];

      if (items.length > 1) {
        parts.push(
          `<div class="place-dropdown-head">${items.length} lieux trouvés — choisis le bon emplacement</div>`
        );
      } else if (items.length === 1) {
        parts.push(`<div class="place-dropdown-head">1 proposition trouvée — clique pour confirmer</div>`);
      }

      if (isOffline) {
        parts.push(
          `<div class="place-dropdown-notice">${escapeHtml(lastError || "Hors ligne — recherche indisponible. Utilise la saisie manuelle ci-dessous.")}</div>`
        );
      } else if (items.length === 0) {
        parts.push(
          `<div class="place-dropdown-notice">Aucun lieu exact trouvé pour « ${escapeHtml(q)} ». Précise la ville ou confirme la saisie manuelle.</div>`
        );
      }

      items.forEach((item, idx) => {
        const optId = `${list.id || "place-list"}-opt-${idx}`;
        const title = item.name || item.label || item.address;
        const sub = item.secondary_label || (item.address && item.address !== title ? item.address : "");
        const distTxt = _formatDistanceKm(item.distance_km);
        const catTxt = item.category || "";
        const metaChips = [
          catTxt ? `<span class="place-opt-chip">${escapeHtml(catTxt)}</span>` : "",
          distTxt ? `<span class="place-opt-chip is-dist">${escapeHtml(distTxt)}</span>` : "",
        ]
          .filter(Boolean)
          .join("");

        parts.push(`
          <button
            type="button"
            role="option"
            id="${escapeHtml(optId)}"
            class="ban-suggestion-item place-option-btn"
            data-place-idx="${idx}"
            aria-selected="false"
          >
            <span class="place-opt-top">
              <span class="place-opt-title">${escapeHtml(title)}</span>
              ${metaChips ? `<span class="place-opt-meta">${metaChips}</span>` : ""}
            </span>
            ${sub ? `<span class="place-opt-sub">${escapeHtml(sub)}</span>` : ""}
          </button>
        `);
      });

      const manualOptId = `${list.id || "place-list"}-opt-manual`;
      parts.push(`
        <button
          type="button"
          role="option"
          id="${escapeHtml(manualOptId)}"
          class="ban-suggestion-item place-option-btn place-option-manual"
          data-place-manual="1"
          aria-selected="false"
        >
          <span class="place-opt-title">Utiliser « ${escapeHtml(q)} » en saisie manuelle</span>
          <span class="place-opt-sub">Enregistre le texte tel quel sans rattachement automatique</span>
        </button>
      `);

      list.innerHTML = parts.join("");
      list.classList.remove("hidden");
      isDropdownOpen = true;
      activeIdx = items.length > 0 ? 0 : 0;
      if (input) input.setAttribute("aria-expanded", "true");
      _updateActiveOption();
    }

    function _selectSuggestion(item) {
      if (!item) return;
      const nextDisplay = item.label || item.address || item.name || "";
      currentPlace = normalizePlaceDraft({
        label: item.name || "",
        address: item.address || item.label || "",
        city: item.city || "",
        postcode: item.postcode || "",
        lat: item.lat,
        lon: item.lon,
        status: "verified",
        source: item.source || "ban",
      });
      if (input) {
        input.value = nextDisplay;
      }
      _closeDropdown();
      _renderStatus();
      onChange(getPlace(), { reason: "verified", suggestion: item });
    }

    function _acceptManual(rawText = null) {
      const txt = String(rawText !== null ? rawText : (input ? input.value : "")).trim();
      if (!txt) {
        clear();
        return;
      }
      currentPlace = normalizePlaceDraft({
        label: "",
        address: txt,
        city: "",
        postcode: "",
        lat: null,
        lon: null,
        status: "manual",
        source: "manual",
      });
      if (input) input.value = txt;
      _closeDropdown();
      _renderStatus();
      onChange(getPlace(), { reason: "manual" });
    }

    function clear(silent = false) {
      currentPlace = normalizePlaceDraft(null);
      currentSuggestions = [];
      isSearching = false;
      isOffline = false;
      lastError = "";
      if (input) input.value = "";
      _closeDropdown();
      _renderStatus();
      if (!silent) {
        onChange(getPlace(), { reason: "clear" });
      }
    }

    async function triggerSearch(forceOpen = false) {
      if (!input) return;
      const q = input.value.trim();
      if (q.length < 3) {
        currentSuggestions = [];
        isSearching = false;
        isOffline = false;
        lastError = "";
        if (forceOpen && q.length > 0) {
          _renderDropdown(q);
        } else {
          _closeDropdown();
        }
        _renderStatus();
        return;
      }

      const mySeq = ++requestSeq;
      isSearching = true;
      _renderStatus();

      try {
        const bias = getBiasCoords();
        const nearLat = bias && Number.isFinite(Number(bias.lat)) ? Number(bias.lat) : null;
        const nearLon = bias && Number.isFinite(Number(bias.lon)) ? Number(bias.lon) : null;
        const res = await callApi("search_places", q, kind, nearLat, nearLon);
        if (mySeq !== requestSeq) return;
        currentSuggestions = res && Array.isArray(res.suggestions) ? res.suggestions : [];
        isOffline = Boolean(res && res.offline);
        lastError = (res && res.error) || "";
      } catch (_err) {
        if (mySeq !== requestSeq) return;
        currentSuggestions = [];
        isOffline = true;
        lastError = "Recherche indisponible (hors ligne). Tu peux utiliser la saisie manuelle.";
      } finally {
        if (mySeq === requestSeq) {
          isSearching = false;
          _renderStatus();
          if (document.activeElement === input || forceOpen) {
            _renderDropdown(q);
          }
        }
      }
    }

    function setPlace(rawPlace, optsSet = {}) {
      currentPlace = normalizePlaceDraft(rawPlace);
      currentSuggestions = [];
      isSearching = false;
      isOffline = false;
      lastError = "";
      if (input) {
        input.value = formatPlaceDisplayText(currentPlace);
      }
      _closeDropdown();
      _renderStatus();
      if (optsSet.notify) {
        onChange(getPlace(), { reason: "hydrate" });
      }
    }

    function getPlace() {
      const typed = input ? input.value.trim() : currentPlace.address;
      if (!typed) {
        return normalizePlaceDraft(null);
      }
      const expectedText = formatPlaceDisplayText(currentPlace);
      if (typed !== expectedText && typed !== currentPlace.address && typed !== currentPlace.label) {
        return normalizePlaceDraft({ address: typed, status: "unverified" });
      }
      return { ...currentPlace };
    }

    if (input) {
      input.setAttribute("role", "combobox");
      input.setAttribute("aria-autocomplete", "list");
      input.setAttribute("aria-expanded", "false");
      if (list && list.id) {
        input.setAttribute("aria-controls", list.id);
      }

      input.addEventListener("input", () => {
        const q = input.value.trim();
        if (debounceTimer) clearTimeout(debounceTimer);

        if (!q) {
          currentPlace = normalizePlaceDraft(null);
          currentSuggestions = [];
          isSearching = false;
          _closeDropdown();
          _renderStatus();
          onChange(getPlace(), { reason: "input" });
          return;
        }

        // Toute frappe qui diverge du lieu vérifié invalide immédiatement ses coordonnées (zéro faux rattachement)
        const expected = formatPlaceDisplayText(currentPlace);
        if (q !== expected && q !== currentPlace.address) {
          currentPlace = normalizePlaceDraft({ address: q, status: "unverified" });
          _renderStatus();
          onChange(getPlace(), { reason: "input" });
        }

        if (q.length < 3) {
          _closeDropdown();
          return;
        }
        debounceTimer = setTimeout(() => triggerSearch(false), 260);
      });

      input.addEventListener("keydown", (ev) => {
        if (!isDropdownOpen || !list) {
          if (ev.key === "ArrowDown" && input.value.trim().length >= 3) {
            ev.preventDefault();
            triggerSearch(true);
          }
          return;
        }
        const buttons = Array.from(list.querySelectorAll(".place-option-btn"));
        if (ev.key === "ArrowDown") {
          ev.preventDefault();
          activeIdx = buttons.length > 0 ? (activeIdx + 1) % buttons.length : -1;
          _updateActiveOption();
        } else if (ev.key === "ArrowUp") {
          ev.preventDefault();
          activeIdx = buttons.length > 0 ? (activeIdx - 1 + buttons.length) % buttons.length : -1;
          _updateActiveOption();
        } else if (ev.key === "Enter") {
          if (activeIdx >= 0 && buttons[activeIdx]) {
            ev.preventDefault();
            buttons[activeIdx].click();
          }
        } else if (ev.key === "Escape") {
          ev.preventDefault();
          _closeDropdown();
        }
      });
    }

    if (list) {
      list.addEventListener("click", (ev) => {
        const btn = ev.target.closest(".place-option-btn");
        if (!btn) return;
        if (btn.dataset.placeManual === "1") {
          _acceptManual();
          return;
        }
        const idx = parseInt(btn.dataset.placeIdx, 10);
        const item = currentSuggestions[idx];
        if (item) _selectSuggestion(item);
      });
    }

    if (statusEl) {
      statusEl.addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-place-action]");
        if (!btn) return;
        const action = btn.dataset.placeAction;
        if (action === "search") {
          if (input) input.focus();
          triggerSearch(true);
        } else if (action === "manual") {
          _acceptManual();
        } else if (action === "clear") {
          clear(false);
          if (input) input.focus();
        }
      });
    }

    if (typeof document !== "undefined" && input && list) {
      document.addEventListener("click", (ev) => {
        const inInput = input.contains(ev.target);
        const inList = list.contains(ev.target);
        const inStatus = statusEl ? statusEl.contains(ev.target) : false;
        if (!inInput && !inList && !inStatus) {
          _closeDropdown();
        }
      });
    }

    return {
      kind,
      setPlace,
      getPlace,
      clear,
      triggerSearch,
      acceptManual: _acceptManual,
      closeDropdown: _closeDropdown,
    };
  }

  const placesPickerModule = {
    normalizePlaceDraft,
    formatPlaceDisplayText,
    computePlaceStatusMeta,
    createPlacePicker,
  };

  sp.placesPicker = placesPickerModule;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = placesPickerModule;
  }
})(typeof window !== "undefined" ? window : globalThis);
