/**
 * SmartPlanner — Vue Courses, Menu de la semaine, Drive auto & Rendez-vous (`window.SmartPlanner.views.groceries`).
 * Gère la liste d'articles, les magasins/tournées optimisées, le générateur de menu,
 * le panier récurrent Drive (masqué sur Mattéo) et la recherche/réservation de rendez-vous.
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const { GROCERY_AISLE_ORDER, state } = sp.state;
  const {
    callApi,
    loadGroceryHistory: _loadGroceryHistory,
    recordGroceryHistory: _recordGroceryHistory,
  } = sp.bridge;
  const { escapeHtml, classifyGroceryAisle } = sp.formatters;
  const { showToast, renderEmptyState } = sp.components;
  const { navigate } = sp.navigation;

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

  let _hooks = {};
  function configure(hooks = {}) {
    _hooks = { ..._hooks, ...hooks };
  }

  const applyAgendaPayload = (...a) => _hooks.applyAgendaPayload && _hooks.applyAgendaPayload(...a);
  const refreshAgenda = (...a) => _hooks.refreshAgenda && _hooks.refreshAgenda(...a);
  const updateAppointmentAddButton = (...a) => _hooks.updateAppointmentAddButton && _hooks.updateAppointmentAddButton(...a);

  let _grocerySeq = 1;
  let _mealSeq = 1;
  function nextGroceryId() { return `g-${_grocerySeq++}`; }

  function getActiveProfileId() {
    return (state.profileUi && state.profileUi.profile_id) || "default";
  }
  function loadGroceryHistory() {
    return _loadGroceryHistory(getActiveProfileId());
  }
  function recordGroceryHistory(name, store, quantity = "") {
    return _recordGroceryHistory(name, store, quantity, getActiveProfileId());
  }

  function renderAppointmentBanner() {
    const banner = $("appointment-alert-banner");
    const txt = $("appointment-banner-text");
    if (!banner || !txt) return;

    const match = state.bannerAppointmentMatch;
    if (!match) {
      banner.classList.add("hidden");
      return;
    }
    txt.textContent = match.headline || `Créneau trouvé pour ${match.request_title}`;
    banner.classList.remove("hidden");
  }

  function renderAppointmentRequests() {
    const container = $("appointments-requests-list");
    if (!container) return;
    const reqs = state.appointmentRequests || [];
    if (reqs.length === 0) {
      container.innerHTML = renderEmptyState({
        title: "Aucune demande de rendez-vous pour le moment.",
        description: "Indique un intitulé et une durée ci-dessus pour repérer des créneaux compatibles dans ta semaine.",
        actionLabel: "+ Nouvelle demande",
        actionAttr: "data-empty-focus",
        actionValue: "appt-title-input",
      });
      return;
    }
    container.innerHTML = reqs
      .map((r) => {
        const range = Array.isArray(r.preferred_time_range) ? `${r.preferred_time_range[0]}–${r.preferred_time_range[1]}` : "09:30–18:30";
        const statusBadge =
          r.status === "booked"
            ? `<span class="pill pill-ai">Réservé ✓</span>`
            : r.status === "paused_verification"
              ? `<span class="pill pill-commute">Vérif. requise</span>`
              : `<span class="pill pill-neutral">En recherche</span>`;
        return `
          <div class="appt-req-card">
            <div class="appt-card-head">
              <div>
                <strong>${escapeHtml(r.title)}</strong>
                ${r.provider_name ? `<span class="hint-text"> · ${escapeHtml(r.provider_name)}</span>` : ""}
              </div>
              ${statusBadge}
            </div>
            <div class="task-meta-badges">
              <span class="task-meta-badge">⏱ ${r.duration_minutes} min</span>
              <span class="task-meta-badge">Fenêtre ${r.target_window_days} j</span>
              <span class="task-meta-badge">Plage ${escapeHtml(range)}</span>
              ${r.no_courses_same_day ? `<span class="task-meta-badge">Jour sans cours</span>` : ""}
              ${r.min_gap_before_next_event_minutes > 0 ? `<span class="task-meta-badge">Marge ${r.min_gap_before_next_event_minutes}m</span>` : ""}
            </div>
            <div class="btn-group">
              <button class="btn btn-secondary btn-sm" type="button" data-appt-search="${escapeHtml(r.id)}">Trouver un créneau</button>
              <button class="icon-btn danger" type="button" data-appt-del="${escapeHtml(r.id)}" title="Supprimer">✕</button>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderAppointmentMatches() {
    const container = $("appointments-matches-list");
    if (!container) return;
    const matches = state.appointmentMatches || [];
    if (matches.length === 0) {
      container.innerHTML = renderEmptyState({
        title: "Aucun créneau disponible affiché.",
        description: "Clique sur « Trouver un créneau » sur une demande à gauche pour lancer la recherche.",
      });
      return;
    }
    container.innerHTML = matches
      .map(
        (m, idx) => `
          <div class="appt-match-card">
            <div class="appt-card-head">
              <strong>${escapeHtml(m.headline)}</strong>
              <span class="pill pill-neutral">Score ${m.score}</span>
            </div>
            <div class="hint-text">${escapeHtml(m.rationale || "")}</div>
            <div>
              <button class="btn btn-secondary btn-sm" type="button" data-appt-book-idx="${idx}">
                Confirmer et réserver automatiquement
              </button>
            </div>
          </div>
        `
      )
      .join("");
  }

  async function handleAddAppointmentRequest() {
    const title = ($("appt-title-input").value || "").trim();
    if (!title) {
      showToast("Indique un intitulé de rendez-vous (ex : RDV Épilation).", "warn");
      return;
    }
    const newReq = {
      title,
      provider_name: ($("appt-provider-input").value || "").trim(),
      booking_url: ($("appt-url-input").value || "").trim(),
      duration_minutes: parseInt($("appt-duration-input").value, 10) || 45,
      target_window_days: parseInt($("appt-window-days").value, 10) || 14,
      min_gap_before_next_event_minutes: parseInt($("appt-min-gap").value, 10) || 60,
      preferred_time_range: [
        $("appt-pref-start").value || "09:30",
        $("appt-pref-end").value || "18:30",
      ],
      no_courses_same_day: Boolean($("appt-no-courses-day").checked),
    };
    const nextList = [...(state.appointmentRequests || []), newReq];
    try {
      const data = await callApi("save_appointment_requests", nextList);
      state.appointmentRequests = data.appointment_requests || [];
      $("appt-title-input").value = "";
      updateAppointmentAddButton();
      renderAppointmentRequests();
      showToast(`Demande « ${title} » enregistrée !`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleDeleteAppointmentRequest(requestId) {
    const nextList = (state.appointmentRequests || []).filter((r) => r.id !== requestId);
    try {
      const data = await callApi("save_appointment_requests", nextList);
      state.appointmentRequests = data.appointment_requests || [];
      if (state.bannerAppointmentMatch && state.bannerAppointmentMatch.request_id === requestId) {
        state.bannerAppointmentMatch = null;
        renderAppointmentBanner();
      }
      renderAppointmentRequests();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleSearchAppointmentSlots(requestId) {
    if (state.isSearchingAppointments) return;
    state.isSearchingAppointments = true;
    try {
      const pasted = ($("appt-pasted-slots").value || "").trim();
      const data = await callApi("search_appointment_slots", requestId, pasted);
      state.appointmentMatches = Array.isArray(data.matches) ? data.matches : [];
      if (data.best_match) {
        state.bannerAppointmentMatch = data.best_match;
        renderAppointmentBanner();
        showToast(data.best_match.headline, "success", 6000);
      } else if (data.source === "playwright_unavailable") {
        showToast(
          "Navigateur headless Playwright non installé — colle les créneaux disponibles dans le champ de secours.",
          "warn",
          6000
        );
      } else {
        showToast("Aucun créneau ne respecte toutes tes contraintes EDT sur cette période.", "warn");
      }
      renderAppointmentMatches();
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isSearchingAppointments = false;
    }
  }

  async function handleConfirmAndBookAppointment(match) {
    if (!match || state.isBookingAppointment) return;
    state.isBookingAppointment = true;
    try {
      const data = await callApi("confirm_and_book_appointment", match.request_id, match.slot);
      if (data.appointment_requests) state.appointmentRequests = data.appointment_requests;
      if (data.agenda) applyAgendaPayload(data.agenda);
      state.bannerAppointmentMatch = null;
      renderAppointmentBanner();
      renderAppointmentRequests();
      const booking = data.booking || {};
      const toastType = booking.status === "booked" ? "success" : "warn";
      showToast(booking.message || "Rendez-vous traité !", toastType, 7000);
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isBookingAppointment = false;
    }
  }

  // =========================================================================
  // Vue : Menu de la semaine & Courses multi-magasins
  // =========================================================================



  function addMealEntry(dishName, mealType = "dinner", servings = 2) {
    const clean = String(dishName || "").trim();
    if (!clean) return;
    state.mealPlan.push({
      id: `m-${_mealSeq++}`,
      dish_name: clean,
      meal_type: mealType === "lunch" ? "lunch" : "dinner",
      servings: Math.max(1, Math.min(12, parseInt(servings, 10) || 2)),
    });
    renderMealsList();
  }

  function removeMealEntry(mealId) {
    state.mealPlan = state.mealPlan.filter((m) => m.id !== mealId);
    renderMealsList();
  }

  function renderMealsList() {
    const container = $("meals-list-container");
    if (!container) return;
    if (!state.mealPlan || state.mealPlan.length === 0) {
      container.innerHTML = `<span class="routines-empty">Aucun plat ajouté — clique sur une idée ou saisis ton menu ci-dessus.</span>`;
      return;
    }
    container.innerHTML = state.mealPlan
      .map((m) => {
        const typeLbl = m.meal_type === "lunch" ? "Déjeuner" : "Dîner";
        return `
          <span class="meal-pill">
            <strong>${escapeHtml(m.dish_name)}</strong>
            <span class="meal-pill-meta">${typeLbl} · ${m.servings}p</span>
            <button class="meal-pill-del" type="button" data-meal-del="${escapeHtml(m.id)}" title="Retirer">✕</button>
          </span>
        `;
      })
      .join("");
  }

  function renderMealIngredientsPreview() {
    const box = $("meal-ingredients-preview");
    const listEl = $("meal-preview-list");
    const summaryEl = $("meal-preview-summary");
    if (!box || !listEl) return;

    if (!state.mealPreviewItems || state.mealPreviewItems.length === 0) {
      box.classList.add("hidden");
      listEl.innerHTML = "";
      return;
    }
    box.classList.remove("hidden");
    if (summaryEl) {
      summaryEl.textContent = state.mealPreviewSummary || `Aperçu : ${state.mealPreviewItems.length} ingrédient(s)`;
    }

    listEl.innerHTML = state.mealPreviewItems
      .map((item) => {
        const mergeTag = item.will_merge
          ? `<span class="meal-merge-tag" title="Total après fusion : ${escapeHtml(item.merged_quantity)}">Cumul : ${escapeHtml(item.merged_quantity)}</span>`
          : "";
        return `
          <label class="meal-preview-item">
            <input type="checkbox" class="meal-preview-check" data-preview-id="${escapeHtml(item.id)}" ${item.selected ? "checked" : ""} />
            <div>
              <strong>${escapeHtml(item.name)}</strong>
              <span class="hint-text">(${escapeHtml(item.quantity)})</span>
              <span class="pill pill-courses" style="margin-left:5px;">${escapeHtml(item.store)}</span>
            </div>
            ${mergeTag}
          </label>
        `;
      })
      .join("");
  }

  async function handleSuggestWeeklyMeals() {
    if (state.isSuggestingMeals) return;
    state.isSuggestingMeals = true;
    $("suggest-meals-spinner").classList.remove("hidden");
    $("btn-suggest-meals").disabled = true;
    try {
      const servings = parseInt($("meal-servings-input").value, 10) || 2;
      const data = await callApi("suggest_weekly_meals", servings);
      const suggested = Array.isArray(data.meals) ? data.meals : [];
      suggested.forEach((m) => addMealEntry(m.dish_name, m.meal_type, m.servings));
      showToast(`${suggested.length} plat(s) ajouté(s) au menu de la semaine !`, "success");
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isSuggestingMeals = false;
      $("suggest-meals-spinner").classList.add("hidden");
      $("btn-suggest-meals").disabled = false;
    }
  }

  async function handleGenerateGroceriesFromMeals() {
    if (state.isGeneratingMealGroceries) return;
    if (!state.mealPlan || state.mealPlan.length === 0) {
      showToast("Ajoute d'abord au moins un plat au menu de la semaine.", "warn");
      return;
    }
    state.isGeneratingMealGroceries = true;
    $("meals-groceries-spinner").classList.remove("hidden");
    $("btn-meals-to-groceries").disabled = true;
    $("meals-groceries-btn-label").textContent = "Extraction des ingrédients…";
    try {
      const data = await callApi("generate_groceries_from_meals", state.mealPlan, state.groceryItems);
      state.mealPreviewItems = Array.isArray(data.ingredients) ? data.ingredients : [];
      state.mealPreviewSummary = data.summary || "";
      renderMealIngredientsPreview();
      showToast(`${state.mealPreviewItems.length} ingrédient(s) prêts — vérifie puis confirme !`, "info");
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isGeneratingMealGroceries = false;
      $("meals-groceries-spinner").classList.add("hidden");
      $("btn-meals-to-groceries").disabled = false;
      $("meals-groceries-btn-label").textContent = "Générer les ingrédients vers ma liste de courses";
    }
  }

  async function handleConfirmMealGroceries() {
    const selected = (state.mealPreviewItems || []).filter((it) => it.selected);
    if (selected.length === 0) {
      showToast("Coche au moins un ingrédient à ajouter.", "warn");
      return;
    }
    try {
      const data = await callApi("apply_meal_groceries", selected, state.groceryItems);
      state.groceryItems = Array.isArray(data.grocery_items) ? data.grocery_items : state.groceryItems;
      state.mealPreviewItems = [];
      state.mealPreviewSummary = "";
      renderMealIngredientsPreview();
      renderGroceryList();
      const parts = [];
      if (data.added_count > 0) parts.push(`${data.added_count} ajouté(s)`);
      if (data.merged_count > 0) parts.push(`${data.merged_count} fusionné(s)`);
      showToast(`Liste de courses mise à jour (${parts.join(", ")}) !`, "success");
    } catch (err) {
      showToast(err.message, "error", 6000);
    }
  }

  const STORE_PRESETS = [
    { name: "Otera", area: "Aulnoy-lez-Valenciennes (Zone Mont Houy)" },
    { name: "Picard", area: "Zone Chemin Vert / Aulnoy-lez-Valenciennes (Arrêt Tram T1 Chemin Vert)" },
    { name: "E.Leclerc Express", area: "12-16 Rue Michel Moriamez, Aulnoy-lez-Valenciennes (Arrêt Tram T1 Chemin Vert)" },
    { name: "Auchan", area: "Petite-Forêt (C.C. Aushopping)" },
    { name: "Carrefour City", area: "Valenciennes Centre (Place d'Armes)" },
    { name: "Lidl", area: "Valenciennes / Saint-Waast (Rue Ernest Macarez)" },
  ];

  function populateStoreSelect(selectedStore = null) {
    const sel = $("grocery-store-select");
    const customInp = $("grocery-store-custom");
    if (!sel) return;
    const prevVal = selectedStore !== null ? selectedStore : sel.value;
    const baseStores = state.favoriteStores && state.favoriteStores.length > 0
      ? state.favoriteStores
      : STORE_PRESETS;
    const seen = new Set();
    const options = [];
    baseStores.forEach((s) => {
      const name = String(s.name || "").trim();
      if (!name || seen.has(name.toLowerCase())) return;
      seen.add(name.toLowerCase());
      options.push(`<option value="${escapeHtml(name)}">${escapeHtml(name)}${s.area ? ` — ${escapeHtml(s.area)}` : ""}</option>`);
    });
    (state.groceryItems || []).forEach((item) => {
      const name = String(item.store || "").trim();
      if (!name || seen.has(name.toLowerCase())) return;
      seen.add(name.toLowerCase());
      options.push(`<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`);
    });
    options.push(`<option value="__custom__">+ Autre magasin / lieu (libre)…</option>`);
    sel.innerHTML = options.join("");
    if (prevVal && Array.from(sel.options).some((o) => o.value === prevVal)) {
      sel.value = prevVal;
    }
    if (customInp) {
      customInp.classList.toggle("hidden", sel.value !== "__custom__");
    }
  }

  function focusAddInStore(storeName) {
    const cleanStore = String(storeName || "").trim();
    const sel = $("grocery-store-select");
    const customInp = $("grocery-store-custom");
    const itemInp = $("grocery-item-input");
    if (sel && cleanStore) {
      if (!Array.from(sel.options).some((o) => o.value === cleanStore)) {
        const opt = document.createElement("option");
        opt.value = cleanStore;
        opt.textContent = cleanStore;
        const customOpt = sel.querySelector('option[value="__custom__"]');
        if (customOpt) sel.insertBefore(opt, customOpt);
        else sel.appendChild(opt);
      }
      sel.value = cleanStore;
      if (customInp) customInp.classList.add("hidden");
    }
    if (itemInp) {
      itemInp.focus();
      itemInp.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  function renderGroceryQuickAdds() {
    const bar = $("grocery-quick-adds-bar");
    if (!bar) return;
    const history = loadGroceryHistory()
      .sort((a, b) => (Number(b.count || 0) - Number(a.count || 0)) || (Number(b.lastUsed || 0) - Number(a.lastUsed || 0)))
      .slice(0, 5);
    if (history.length === 0) {
      bar.innerHTML = "";
      bar.classList.add("hidden");
      return;
    }
    const chipsHtml = history
      .map((it) => {
        const label = it.store ? `+ ${it.name} (${it.store})` : `+ ${it.name}`;
        return `<button class="chip grocery-chip" type="button" data-item="${escapeHtml(it.name)}" data-store="${escapeHtml(it.store || "")}" data-qty="${escapeHtml(it.quantity || "")}">${escapeHtml(label)}</button>`;
      })
      .join("");
    bar.innerHTML = `<span class="examples-label">Articles fréquents :</span>${chipsHtml}`;
    bar.classList.remove("hidden");
  }

  function updateOptimizeGroceriesButton() {
    const btn = $("btn-optimize-groceries");
    if (!btn) return;
    const isEmpty = state.groceryItems.length === 0;
    btn.disabled = state.isOptimizingGroceries || isEmpty;
    btn.title = isEmpty
      ? "Ajoute au moins un article"
      : (state.isOptimizingGroceries ? "Optimisation en cours…" : "Organiser l'ordre des magasins et rayons");
  }

  function persistGroceryItemsAsync() {
    callApi("save_grocery_items", state.groceryItems).catch(() => {});
  }

  function addGroceryItem(name, store, quantity = "") {
    const cleanName = String(name || "").trim();
    const cleanStore = String(store || "").trim() || "Libre";
    const cleanQty = String(quantity || "").trim();
    if (!cleanName) return;

    state.groceryItems.push({
      id: `g-${_grocerySeq++}`,
      name: cleanName,
      store: cleanStore,
      quantity: cleanQty,
      aisle: classifyGroceryAisle(cleanName, cleanStore),
      checked: false,
    });
    populateStoreSelect(cleanStore);
    recordGroceryHistory(cleanName, cleanStore, cleanQty);
    renderGroceryQuickAdds();
    renderGroceryList();
    persistGroceryItemsAsync();
  }

  function removeGroceryItem(itemId) {
    state.groceryItems = state.groceryItems.filter((g) => g.id !== itemId);
    renderGroceryList();
    persistGroceryItemsAsync();
  }

  function toggleGroceryItemChecked(itemId) {
    state.groceryItems = state.groceryItems.map((g) =>
      g.id === itemId ? { ...g, checked: !g.checked } : g
    );
    renderGroceryList();
    callApi("toggle_grocery_item_checked", itemId).catch(() => {
      persistGroceryItemsAsync();
    });
  }

  function renderGroceryList() {
    const titleEl = $("groceries-list-title");
    const container = $("groceries-list-container");
    const modeBtn = $("btn-grocery-group-mode");
    const clearBtn = $("btn-clear-groceries");
    if (!titleEl || !container) return;

    const isEmpty = state.groceryItems.length === 0;
    if (modeBtn) {
      modeBtn.textContent = state.groceryGroupMode === "store" ? "Par magasin" : "Par rayon";
      modeBtn.classList.toggle("hidden", isEmpty);
    }
    if (clearBtn) {
      clearBtn.classList.toggle("hidden", isEmpty);
    }
    titleEl.textContent = `Liste d'articles (${state.groceryItems.length})`;
    updateOptimizeGroceriesButton();
    updateDriveLaunchButton();
    if (isEmpty) {
      container.innerHTML = renderEmptyState({
        title: "Ta liste de courses est vide.",
        description: "Ajoute un article ci-dessus ou génère tes ingrédients depuis le Menu de la semaine.",
        actionLabel: "+ Ajouter un article",
        actionAttr: "data-empty-focus",
        actionValue: "grocery-item-input",
      });
      if (!state.groceryPlan) renderGroceryPlan();
      return;
    }

    const groupsMap = new Map();
    if (state.groceryGroupMode === "store") {
      state.groceryItems.forEach((item) => {
        const key = item.store || "Autre magasin";
        if (!groupsMap.has(key)) groupsMap.set(key, []);
        groupsMap.get(key).push(item);
      });
    } else {
      GROCERY_AISLE_ORDER.forEach((aisle) => groupsMap.set(aisle, []));
      state.groceryItems.forEach((item) => {
        const aisle = item.aisle && item.aisle !== "Autre"
          ? item.aisle
          : classifyGroceryAisle(item.name, item.store);
        const bucket = groupsMap.has(aisle) ? aisle : "Autre";
        groupsMap.get(bucket).push({ ...item, aisle: bucket });
      });
    }

    const groupBlocks = [];
    groupsMap.forEach((items, groupName) => {
      if (!items || items.length === 0) return;
      const rowsHtml = items
        .map((item) => {
          const isChecked = Boolean(item.checked);
          const secondaryTag = state.groceryGroupMode === "store"
            ? `<span class="task-meta-badge" style="margin-left:8px;">${escapeHtml(item.aisle || classifyGroceryAisle(item.name, item.store))}</span>`
            : `<span class="pill pill-courses" style="margin-left:8px;">${escapeHtml(item.store)}</span>`;
          return `
            <div class="task-item ${isChecked ? "grocery-item-checked" : ""}">
              <input
                type="checkbox"
                class="grocery-check-input"
                data-grocery-check="${escapeHtml(item.id)}"
                ${isChecked ? "checked" : ""}
                title="Cocher en magasin"
              />
              <div class="task-text selectable">
                <strong class="grocery-item-name">${escapeHtml(item.name)}</strong>${item.quantity ? ` <span class="hint-text">(${escapeHtml(item.quantity)})</span>` : ""}
                ${secondaryTag}
              </div>
              <div class="task-actions">
                <button class="icon-btn danger" data-grocery-del="${escapeHtml(item.id)}" type="button" title="Supprimer">✕</button>
              </div>
            </div>
          `;
        })
        .join("");
      const addInStoreBtn = state.groceryGroupMode === "store"
        ? `<button class="btn btn-ghost btn-sm" type="button" data-add-in-store="${escapeHtml(groupName)}" title="Ajouter un article ou une action dans ce magasin">+ Ajouter</button>`
        : "";
      groupBlocks.push(`
        <div class="grocery-group">
          <div class="grocery-group-heading">
            <span>${escapeHtml(groupName)}</span>
            <div class="btn-group">
              ${addInStoreBtn}
              <span>${items.length}</span>
            </div>
          </div>
          ${rowsHtml}
        </div>
      `);
    });

    container.innerHTML = groupBlocks.join("");
    if (!state.groceryPlan) renderGroceryPlan();
  }

  function renderGroceryPlan() {
    const banner = $("grocery-route-banner");
    const badge = $("grocery-duration-badge");
    const container = $("groceries-plan-container");
    if (!container) return;

    const plan = state.groceryPlan;
    if (!plan) {
      if (banner) banner.classList.add("hidden");
      if (badge) badge.classList.add("hidden");
      container.innerHTML = state.groceryItems.length > 0
        ? renderEmptyState({
            title: "Itinéraire prêt à être calculé.",
            description: "Organise tes magasins et rayons dans le meilleur ordre selon ton point de départ.",
            actionLabel: "Organiser ma tournée",
            actionAttr: "data-empty-click",
            actionValue: "btn-optimize-groceries",
          })
        : renderEmptyState({
            title: "Aucun itinéraire calculé pour le moment.",
            description: "Ajoute au moins un article à gauche pour organiser l'ordre optimal des magasins.",
            actionLabel: "+ Ajouter un article",
            actionAttr: "data-empty-focus",
            actionValue: "grocery-item-input",
          });
      return;
    }

    if (badge) {
      badge.classList.remove("hidden");
      badge.textContent = `~${plan.total_duration_minutes} min total`;
    }
    if (banner) {
      banner.classList.remove("hidden");
      banner.innerHTML = `
        <div class="grocery-route-title">${escapeHtml(plan.route_summary || `${plan.departure_label} → ${plan.return_label}`)}</div>
        <div class="grocery-route-meta">Trajets ~${escapeHtml(plan.total_travel_minutes)} min + Magasins ~${escapeHtml(plan.total_shop_minutes)} min · ${escapeHtml(plan.assistant_summary || "")}</div>
      `;
    }

    const stopsHtml = (plan.stops || [])
      .map((stop) => {
        const aislesHtml = (stop.aisles || [])
          .map(
            (a) => `
              <div class="aisle-block">
                <div class="aisle-name">${escapeHtml(a.aisle)}</div>
                <div class="aisle-items">${(a.items || []).map(escapeHtml).join(" · ")}</div>
              </div>
            `
          )
          .join("");
        return `
          <div class="grocery-stop-card">
            <div class="grocery-stop-header">
              <span class="grocery-stop-name">${escapeHtml(stop.order_index)}. ${escapeHtml(stop.store)}</span>
              <div class="btn-group">
                <button class="btn btn-ghost btn-sm" type="button" data-add-in-store="${escapeHtml(stop.store)}" title="Ajouter un article ou une action dans ce magasin">+ Ajouter</button>
                <span class="pill pill-courses">${escapeHtml(stop.estimated_travel_minutes)}m trajet · ${escapeHtml(stop.estimated_shop_minutes)}m</span>
              </div>
            </div>
            ${stop.address_hint ? `<div class="hint-text">${escapeHtml(stop.address_hint)}</div>` : ""}
            ${aislesHtml}
          </div>
        `;
      })
      .join("");

    const slotsHtml = (plan.recommended_slots || [])
      .map(
        (slot, idx) => `
          <div class="grocery-slot-card">
            <div>
              <div class="proposal-title">${escapeHtml(slot.day_label)} (${escapeHtml(slot.slot_id)})</div>
              <div class="proposal-time">${escapeHtml(slot.start_iso.slice(11, 16))} – ${escapeHtml(slot.end_iso.slice(11, 16))}</div>
              <div class="proposal-rationale">${escapeHtml(slot.rationale)}</div>
            </div>
            <button class="btn btn-secondary btn-sm btn-confirm-grocery-slot" data-slot-idx="${idx}" type="button">
              Ajouter à Google
            </button>
          </div>
        `
      )
      .join("");

    container.innerHTML = `${stopsHtml}${slotsHtml ? `<div class="field-label" style="margin-top:8px;">Meilleurs créneaux libres</div>${slotsHtml}` : ""}`;
  }

  async function handleOptimizeGroceries() {
    if (state.groceryItems.length === 0) {
      showToast("Ajoute au moins un article à ta liste de courses.", "warn");
      $("grocery-item-input").focus();
      return;
    }
    if (state.isOptimizingGroceries) return;
    state.isOptimizingGroceries = true;
    $("btn-optimize-groceries").disabled = true;
    $("grocery-spinner").classList.remove("hidden");
    $("grocery-btn-label").textContent = "Optimisation en cours…";

    try {
      const departureMode = $("sel-grocery-departure").value || "auto";
      const plan = await callApi("optimize_groceries", state.groceryItems, departureMode);
      state.groceryPlan = plan;
      renderGroceryPlan();
      showToast("Tournée de courses optimisée par l'IA !", "success");
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isOptimizingGroceries = false;
      $("grocery-spinner").classList.add("hidden");
      $("grocery-btn-label").textContent = "Organiser ma tournée";
      updateOptimizeGroceriesButton();
    }
  }

  async function handleConfirmGrocerySlot(slotIdx) {
    if (!state.googleConnected) {
      navigate("settings");
      showToast("Connecte d'abord ton compte Google Calendar.", "warn");
      return;
    }
    const plan = state.groceryPlan;
    const slot = plan && plan.recommended_slots && plan.recommended_slots[slotIdx];
    if (!slot) return;

    const storeNames = (plan.stops || []).map((s) => s.store).join(" → ");
    const title = storeNames ? `Courses : ${storeNames}` : "Courses";
    const description = plan.route_summary || "Tournée courses SmartPlanner";

    try {
      const data = await callApi("confirm_grocery_slot", {
        title,
        description,
        start_iso: slot.start_iso,
        end_iso: slot.end_iso,
        slot_id: slot.slot_id,
        rationale: slot.rationale,
      });
      if (data.agenda) applyAgendaPayload(data.agenda);
      showToast(`Créneau « ${title} » ajouté à Google Agenda !`, "success");
    } catch (err) {
      showToast(err.message, "error", 6000);
    }
  }


  function renderProactiveAppointments() {
    const container = $("proactive-appointments-list");
    const badge = $("proactive-appts-badge");
    const card = $("card-proactive-appointments");
    if (!container) return;
    const items = state.proactiveAppointments || [];
    const isMinimal = Boolean(state.profileUi && state.profileUi.minimal_appointments);
    if (card) {
      card.classList.toggle("hidden", isMinimal && items.length === 0);
    }
    if (badge) {
      badge.textContent = items.length > 0 ? `${items.length} créneau(x)` : "Aucune proposition";
    }
    if (items.length === 0) {
      container.innerHTML = `<div class="empty-state"><p>Aucun créneau repéré pour le moment.</p></div>`;
      return;
    }
    container.innerHTML = items
      .map(
        (prop, idx) => `
          <div class="proactive-appt-row">
            <div>
              <div class="proposal-title">${escapeHtml(prop.headline)}</div>
              <div class="hint-text">${escapeHtml(prop.request_title)}${prop.provider_name ? ` · ${escapeHtml(prop.provider_name)}` : ""} — ${escapeHtml(prop.rationale || "")}</div>
            </div>
            <button class="btn btn-secondary btn-sm" type="button" data-proactive-book-idx="${idx}">
              Valider et réserver
            </button>
          </div>
        `
      )
      .join("");
  }

  async function handleAssistBookAppointment(idx) {
    const prop = (state.proactiveAppointments || [])[idx];
    if (!prop || state.isBookingAppointment) return;
    state.isBookingAppointment = true;
    try {
      const data = await callApi("assist_book_appointment", prop.request_id, prop.slot);
      if (data.appointment_requests) state.appointmentRequests = data.appointment_requests;
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderAppointmentRequests();
      renderProactiveAppointments();
      const booking = data.booking || {};
      showToast(booking.message || "Réservation assistée lancée & ajoutée à Google Calendar !", "success", 6500);
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isBookingAppointment = false;
    }
  }

  async function handleAddPresetEstheticienne() {
    const req = {
      title: "RDV Esthéticienne",
      provider_name: "Institut Valenciennes",
      service_label: "Épilation",
      booking_url: "https://www.planity.com/",
      duration_minutes: 45,
      target_window_days: 14,
      min_gap_before_next_event_minutes: 60,
      preferred_time_range: ["09:30", "18:30"],
      no_courses_same_day: true,
      is_recurring: true,
      recurrence_weeks: 4,
    };
    try {
      const data = await callApi("save_appointment_requests", [...(state.appointmentRequests || []), req]);
      state.appointmentRequests = data.appointment_requests || [];
      await refreshAgenda(true);
      renderAppointmentRequests();
      renderProactiveAppointments();
      showToast("Modèle « RDV Esthéticienne » ajouté, créneau calculé.", "success");
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  // =========================================================================
  // Courses récurrentes & automatisation panier Drive (Picnic / Leclerc Drive)
  // =========================================================================

  function updateDriveLaunchButton() {
    const btn = $("btn-launch-drive-cart");
    if (!btn) return;
    const enabledRecCount = (state.recurringGroceries || []).filter((g) => g.enabled !== false).length;
    const includeWeekly = $("chk-drive-include-weekly") ? $("chk-drive-include-weekly").checked : true;
    const weeklyCount = includeWeekly ? (state.groceryItems || []).length : 0;
    const hasItems = (enabledRecCount + weeklyCount) > 0;
    btn.disabled = state.isLaunchingDrive || !hasItems;
    btn.title = !hasItems
      ? "Ajoute au moins un article récurrent ou de la semaine"
      : "Lancer le remplissage automatique du panier";
  }

  function renderDriveReminder() {
    const banner = $("drive-reminder-banner");
    const textEl = $("drive-reminder-text");
    updateDriveLaunchButton();
    if (!banner || !textEl) return;

    const enabledCount = (state.recurringGroceries || []).filter((g) => g.enabled !== false).length;
    const reminder = state.driveReminder;
    if (reminder && reminder.ready) {
      banner.classList.remove("hidden");
      textEl.textContent = reminder.message;
    } else if (enabledCount > 0) {
      const provider = ($("sel-drive-provider") && $("sel-drive-provider").value) || "Picnic";
      banner.classList.remove("hidden");
      textEl.textContent = `Ta commande récurrente ${provider} est prête (${enabledCount} article(s)) — veux-tu ajouter quelque chose avant que je remplisse le panier ?`;
    } else {
      banner.classList.add("hidden");
    }
  }

  function renderRecurringGroceriesList() {
    const container = $("rec-groceries-list");
    if (!container) return;
    const list = state.recurringGroceries || [];
    if (list.length === 0) {
      container.innerHTML = renderEmptyState({
        title: "Aucun article récurrent pour le moment.",
        description: "Ajoute tes produits habituels pour préparer ton panier Drive automatiquement.",
        actionLabel: "+ Ajouter un article récurrent",
        actionAttr: "data-empty-focus",
        actionValue: "rec-grocery-name",
      });
      renderDriveReminder();
      return;
    }
    const freqLabels = { weekly: "Hebdo", biweekly: "2 sem.", monthly: "Mensuel" };
    container.innerHTML = list
      .map((item) => {
        const freqLbl = freqLabels[item.frequency] || item.frequency;
        const checkedAttr = item.enabled !== false ? "checked" : "";
        return `
          <div class="rec-grocery-row">
            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
              <input type="checkbox" class="rec-grocery-toggle" data-rec-id="${escapeHtml(item.id)}" ${checkedAttr} />
              <strong>${escapeHtml(item.name)}</strong>
              ${item.quantity ? `<span class="hint-text">(${escapeHtml(item.quantity)})</span>` : ""}
              <span class="pill pill-courses">${escapeHtml(item.store)}</span>
              <span class="task-meta-badge">${escapeHtml(freqLbl)}</span>
            </div>
            <button class="icon-btn danger" type="button" data-rec-del="${escapeHtml(item.id)}" title="Supprimer">✕</button>
          </div>
        `;
      })
      .join("");
    renderDriveReminder();
  }

  async function persistRecurringGroceries() {
    try {
      const data = await callApi("save_recurring_groceries", state.recurringGroceries);
      if (data.recurring_groceries) state.recurringGroceries = data.recurring_groceries;
      if (data.drive_reminder) state.driveReminder = data.drive_reminder;
      renderRecurringGroceriesList();
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  async function handleAddRecurringGrocery() {
    const name = ($("rec-grocery-name") ? $("rec-grocery-name").value : "").trim();
    if (!name) {
      showToast("Indique un article récurrent à ajouter.", "warn");
      return;
    }
    const item = {
      id: `rec-${Date.now().toString(36)}`,
      name,
      quantity: ($("rec-grocery-qty") ? $("rec-grocery-qty").value : "").trim() || "1",
      store: ($("rec-grocery-store") ? $("rec-grocery-store").value : "Picnic") || "Picnic",
      frequency: ($("rec-grocery-freq") ? $("rec-grocery-freq").value : "weekly") || "weekly",
      enabled: true,
    };
    state.recurringGroceries.push(item);
    if ($("rec-grocery-name")) $("rec-grocery-name").value = "";
    if ($("rec-grocery-qty")) $("rec-grocery-qty").value = "";
    renderRecurringGroceriesList();
    await persistRecurringGroceries();
    showToast(`Article récurrent « ${name} » ajouté !`, "success");
  }

  function handleDriveAddLastMinute() {
    const inp = $("drive-last-minute-input");
    if (!inp) return;
    const raw = inp.value.trim();
    if (!raw) return;
    const provider = ($("sel-drive-provider") && $("sel-drive-provider").value) || "Picnic";
    addGroceryItem(raw, provider, "1");
    inp.value = "";
    showToast(`« ${raw} » ajouté pour le remplissage ${provider} !`, "success", 2500);
  }

  async function handleLaunchDriveCart() {
    if (state.isLaunchingDrive) return;
    state.isLaunchingDrive = true;
    const btn = $("btn-launch-drive-cart");
    const spinner = $("drive-cart-spinner");
    const label = $("drive-cart-btn-label");
    const resultBox = $("drive-cart-result-box");
    if (btn) btn.disabled = true;
    if (spinner) spinner.classList.remove("hidden");
    if (label) label.textContent = "Remplissage du panier…";

    try {
      const provider = ($("sel-drive-provider") && $("sel-drive-provider").value) || "Picnic";
      const includeWeekly = $("chk-drive-include-weekly") ? $("chk-drive-include-weekly").checked : true;
      const lastMinute = ($("drive-last-minute-input") && $("drive-last-minute-input").value.trim()) || "";
      const extra = lastMinute ? [lastMinute] : [];
      const data = await callApi("launch_drive_cart_automation", provider, extra, includeWeekly, false);
      const res = data.result || {};
      if (resultBox) {
        resultBox.classList.remove("hidden");
        resultBox.textContent = res.message || "Panier préparé.";
      }
      const kind = res.status === "ready_for_checkout" ? "success" : "warn";
      showToast(res.message || "Remplissage terminé.", kind, 7000);
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isLaunchingDrive = false;
      if (spinner) spinner.classList.add("hidden");
      if (label) label.textContent = "Lancer le remplissage automatique du panier";
      updateDriveLaunchButton();
    }
  }


  const groceriesView = {
    configure,
    nextGroceryId,
    STORE_PRESETS,
    renderAppointmentBanner,
    renderAppointmentRequests,
    renderAppointmentMatches,
    handleAddAppointmentRequest,
    handleDeleteAppointmentRequest,
    handleSearchAppointmentSlots,
    handleConfirmAndBookAppointment,
    addMealEntry,
    removeMealEntry,
    renderMealsList,
    renderMealIngredientsPreview,
    handleSuggestWeeklyMeals,
    handleGenerateGroceriesFromMeals,
    handleConfirmMealGroceries,
    populateStoreSelect,
    focusAddInStore,
    renderGroceryQuickAdds,
    updateOptimizeGroceriesButton,
    persistGroceryItemsAsync,
    addGroceryItem,
    removeGroceryItem,
    toggleGroceryItemChecked,
    renderGroceryList,
    renderGroceryPlan,
    handleOptimizeGroceries,
    handleConfirmGrocerySlot,
    renderProactiveAppointments,
    handleAssistBookAppointment,
    handleAddPresetEstheticienne,
    updateDriveLaunchButton,
    renderDriveReminder,
    renderRecurringGroceriesList,
    persistRecurringGroceries,
    handleAddRecurringGrocery,
    handleDriveAddLastMinute,
    handleLaunchDriveCart,
  };

  sp.views = sp.views || {};
  sp.views.groceries = groceriesView;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = groceriesView;
  }
})(typeof window !== "undefined" ? window : globalThis);
