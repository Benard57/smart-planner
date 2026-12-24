/**
 * SmartPlanner — Vue Réglages, Synchronisations & Cours annulés (`window.SmartPlanner.views.settings`).
 * Gère les 5 sous-onglets de réglages, l'auto-sauvegarde, Google Calendar / Apple Sync,
 * SmartPlanner Inbox, Transvilles T1/T2, règles dynamiques et rétablissement de cours annulés.
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const { WEEKDAY_NAMES, TIME_OPTIONS, state } = sp.state;
  const { callApi } = sp.bridge;
  const { escapeHtml } = sp.formatters;
  const { showToast, fillSelect, applyThemeAndColors: _applyThemeAndColors } = sp.components;
  const { navigate } = sp.navigation;
  const { renderTransportSummary } = sp.profile;

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

  function applyThemeAndColors(presetKey, categoryColors) {
    return _applyThemeAndColors(presetKey, categoryColors, state.themePresets);
  }

  const placesPickerMod = sp.placesPicker || null;
  let _settingsPlacePickers = null;

  function _getSettingsPlacesSnapshot() {
    if (_settingsPlacePickers) {
      return {
        home: _settingsPlacePickers.home.getPlace(),
        work_or_school: _settingsPlacePickers.work_or_school.getPlace(),
        gym: _settingsPlacePickers.gym.getPlace(),
      };
    }
    const homeAddressVal = $("input-place-home")
      ? $("input-place-home").value.trim()
      : ($("input-transport-home-address") ? $("input-transport-home-address").value.trim() : "");
    const homeCityVal = $("input-profile-city") ? $("input-profile-city").value.trim() : "";
    const workOrSchoolVal = $("input-profile-school") ? $("input-profile-school").value.trim() : "";
    const gymVal = $("input-place-gym") ? $("input-place-gym").value.trim() : "";
    return {
      home: { address: homeAddressVal, city: homeCityVal },
      work_or_school: { address: workOrSchoolVal },
      gym: { address: gymVal },
    };
  }

  function _notifySettingsPlacesChanged() {
    if (_hooks.onSettingsPlacesChanged) {
      _hooks.onSettingsPlacesChanged(_getSettingsPlacesSnapshot());
    }
  }

  function initSettingsPlacePickers() {
    if (_settingsPlacePickers || !placesPickerMod || typeof placesPickerMod.createPlacePicker !== "function") {
      return _settingsPlacePickers;
    }
    if (!$("input-place-home")) return null;

    const getHomeBias = () => {
      if (!_settingsPlacePickers || !_settingsPlacePickers.home) return null;
      const h = _settingsPlacePickers.home.getPlace();
      if (h && h.lat != null && h.lon != null) {
        return { lat: h.lat, lon: h.lon };
      }
      return null;
    };

    const handlePlaceChange = (kindKey, place, meta) => {
      if (kindKey === "home") {
        if ($("input-transport-home-address")) {
          $("input-transport-home-address").value = (place && place.address) || "";
        }
        if ($("input-profile-city") && place && place.city) {
          $("input-profile-city").value = place.city;
        }
      }
      _notifySettingsPlacesChanged();
      if (state.isPopulatingSettings) return;
      const reason = meta && meta.reason;
      if (reason === "verified" || reason === "manual" || reason === "clear") {
        handleSaveSettings({ auto: true });
      } else {
        setSettingsDirty(true);
      }
    };

    _settingsPlacePickers = {
      home: placesPickerMod.createPlacePicker({
        input: "input-place-home",
        list: "settings-place-home-suggestions",
        status: "settings-place-home-status",
        kind: "home",
        onChange: (p, meta) => handlePlaceChange("home", p, meta),
      }),
      work_or_school: placesPickerMod.createPlacePicker({
        input: "input-profile-school",
        list: "settings-place-school-suggestions",
        status: "settings-place-school-status",
        kind: "work_or_school",
        getBiasCoords: getHomeBias,
        onChange: (p, meta) => handlePlaceChange("work_or_school", p, meta),
      }),
      gym: placesPickerMod.createPlacePicker({
        input: "input-place-gym",
        list: "settings-place-gym-suggestions",
        status: "settings-place-gym-status",
        kind: "gym",
        getBiasCoords: getHomeBias,
        onChange: (p, meta) => handlePlaceChange("gym", p, meta),
      }),
    };
    return _settingsPlacePickers;
  }

  let _hooks = {};
  function configure(hooks = {}) {
    _hooks = { ..._hooks, ...hooks };
  }

  const applyAgendaPayload = (...a) => _hooks.applyAgendaPayload && _hooks.applyAgendaPayload(...a);
  const closeQuickModal = (...a) => _hooks.closeQuickModal && _hooks.closeQuickModal(...a);
  const populateStoreSelect = (...a) => _hooks.populateStoreSelect && _hooks.populateStoreSelect(...a);
  const renderAppointmentBanner = (...a) => _hooks.renderAppointmentBanner && _hooks.renderAppointmentBanner(...a);
  const renderAppointmentMatches = (...a) => _hooks.renderAppointmentMatches && _hooks.renderAppointmentMatches(...a);
  const renderAppointmentRequests = (...a) => _hooks.renderAppointmentRequests && _hooks.renderAppointmentRequests(...a);
  const renderDriveReminder = (...a) => _hooks.renderDriveReminder && _hooks.renderDriveReminder(...a);
  const renderGroceryList = (...a) => _hooks.renderGroceryList && _hooks.renderGroceryList(...a);
  const renderMealIngredientsPreview = (...a) => _hooks.renderMealIngredientsPreview && _hooks.renderMealIngredientsPreview(...a);
  const renderMealsList = (...a) => _hooks.renderMealsList && _hooks.renderMealsList(...a);
  const renderOverviewPanel = (...a) => _hooks.renderOverviewPanel && _hooks.renderOverviewPanel(...a);
  const renderProactiveAppointments = (...a) => _hooks.renderProactiveAppointments && _hooks.renderProactiveAppointments(...a);
  const renderProposalsList = (...a) => _hooks.renderProposalsList && _hooks.renderProposalsList(...a);
  const renderRecurringGroceriesList = (...a) => _hooks.renderRecurringGroceriesList && _hooks.renderRecurringGroceriesList(...a);
  const renderTasksList = (...a) => _hooks.renderTasksList && _hooks.renderTasksList(...a);
  const renderWorkIntensityPills = (...a) => _hooks.renderWorkIntensityPills && _hooks.renderWorkIntensityPills(...a);

  function renderTransvillesStatus() {
    const wrap = $("transvilles-pack-block");
    if (wrap) {
      wrap.classList.toggle("hidden", !state.campusPackActive);
    }
    const badge = $("settings-transvilles-badge");
    const statusEl = $("settings-transvilles-status");
    const btn = $("btn-update-transvilles");
    const label = $("transvilles-btn-label");
    if (!badge || !statusEl) return;

    const info = state.transvillesStatus;
    if (btn && label) {
      btn.disabled = state.isUpdatingTransvilles;
      label.textContent = state.isUpdatingTransvilles
        ? "Mise à jour des horaires…"
        : "Mettre à jour les horaires du pack campus";
    }

    if (!info) return;
    if (info.source === "gtfs_transvilles") {
      badge.className = "pill pill-ai";
      badge.textContent = "GTFS Transvilles T1 / T2 ✓";
    } else {
      badge.className = "pill pill-commute";
      badge.textContent = "Grille officielle T1 / T2";
    }

    const t = (state.config && state.config.transport) || {};
    const stopLabel = t.nearest_tram_stop || info.origin_stop || "ton arrêt";
    const rideLabel = t.tram_ride_minutes ?? info.ride_minutes ?? 9;
    const updatedPart = info.updated_at ? ` · Mis à jour : ${info.updated_at.replace("T", " ")}` : "";
    statusEl.textContent =
      `${info.weekday_outbound_count || 0} passages/jour en semaine (${rideLabel} min depuis ${stopLabel})${updatedPart}.`;
  }

  async function handleUpdateTransvilles() {
    if (state.isUpdatingTransvilles) return;
    state.isUpdatingTransvilles = true;
    $("transvilles-spinner").classList.remove("hidden");
    renderTransvillesStatus();

    try {
      const data = await callApi("update_transvilles_schedule");
      if (data.transvilles_status) state.transvillesStatus = data.transvilles_status;
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderTransvillesStatus();
      const isGtfs = data.transvilles_status && data.transvilles_status.source === "gtfs_transvilles";
      showToast(
        isGtfs
          ? "Horaires officiels Transvilles T1 / T2 synchronisés depuis GTFS !"
          : "Grille horaire officielle Transvilles T1 / T2 actualisée dans le cache local !",
        "success"
      );
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isUpdatingTransvilles = false;
      $("transvilles-spinner").classList.add("hidden");
      renderTransvillesStatus();
    }
  }

  function renderDynamicRulesList() {
    const container = $("dynamic-rules-list");
    if (!container) return;

    if (!state.dynamicRules || state.dynamicRules.length === 0) {
      container.innerHTML = `<span class="hint-text">Aucune tâche récurrente dynamique configurée (ex : cours particulier après les cours).</span>`;
      return;
    }

    container.innerHTML = state.dynamicRules
      .map((rule) => {
        const daysLabel = (rule.days_of_week || [])
          .map((d) => WEEKDAY_NAMES[d] || "")
          .filter(Boolean)
          .join(" · ");
        const anchorText =
          rule.anchor_mode === "fixed_time"
            ? `Heure fixe à ${rule.fallback_start_time}`
            : `+${rule.offset_minutes} min après dernier cours (repli ${rule.fallback_start_time})`;
        const locText = rule.location ? ` · ${rule.location}` : "";
        const disabledCls = rule.enabled === false ? "disabled" : "";
        const checkedAttr = rule.enabled !== false ? "checked" : "";

        return `
          <div class="dynamic-rule-item ${disabledCls}" data-rule-id="${escapeHtml(rule.id)}">
            <div class="dynamic-rule-meta">
              <div class="dynamic-rule-title">${escapeHtml(rule.title)} (${escapeHtml(rule.duration_minutes)} min)</div>
              <div class="dynamic-rule-sub">${escapeHtml(daysLabel)} · ${escapeHtml(anchorText)}${escapeHtml(locText)}</div>
            </div>
            <div class="dynamic-rule-actions">
              <label class="toggle-control" title="Activer / désactiver">
                <input type="checkbox" class="dyn-rule-toggle" data-rule-id="${escapeHtml(rule.id)}" ${checkedAttr} />
                <span class="toggle-track"><span class="toggle-thumb"></span></span>
              </label>
              <button class="icon-btn dyn-rule-edit" data-rule-id="${escapeHtml(rule.id)}" type="button" title="Modifier">Modifier</button>
              <button class="icon-btn danger dyn-rule-delete" data-rule-id="${escapeHtml(rule.id)}" type="button" title="Supprimer">✕</button>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderDynamicOccurrencesSummary() {
    const occurrences = (state.agenda && state.agenda.dynamic_occurrences) || [];
    const summaryEl = $("dynamic-occurrences-summary");
    const syncBtn = $("btn-sync-dynamic-rules");
    const planningSyncBtn = $("btn-planning-sync-dynamic");

    if (summaryEl) {
      if (occurrences.length === 0) {
        summaryEl.textContent = "Aucun créneau dynamique à venir (ou déjà synchronisés sur Google Agenda).";
      } else {
        const preview = occurrences
          .slice(0, 3)
          .map((o) => `${o.day_label} ${o.time_range}`)
          .join(" · ");
        summaryEl.textContent = `${occurrences.length} créneau(x) calculé(s) sur 7j : ${preview}${occurrences.length > 3 ? "…" : ""}`;
      }
    }

    if (syncBtn) {
      syncBtn.disabled = state.isSyncingDynamic || occurrences.length === 0;
      syncBtn.textContent =
        occurrences.length > 0
          ? `Synchroniser sur Google Agenda (${occurrences.length})`
          : "Synchroniser sur Google Agenda";
    }

    if (planningSyncBtn) {
      planningSyncBtn.classList.toggle("hidden", occurrences.length === 0);
      planningSyncBtn.disabled = state.isSyncingDynamic || occurrences.length === 0;
      planningSyncBtn.textContent = `Synchroniser récurrents Google (${occurrences.length})`;
    }
  }

  function populateSettingsForm(cfg) {
    if (!cfg) return;
    state.isPopulatingSettings = true;
    try {
    const c = cfg.constraints;

    $("input-ics-url").value = cfg.ics_url || "";
    fillSelect($("sel-sleep-start"), TIME_OPTIONS.sleepStart, c.bedtime_target || c.sleep_start);
    fillSelect($("sel-sleep-end"), TIME_OPTIONS.sleepEnd, c.wake_target || c.sleep_end);
    if ($("input-morning-prep")) {
      $("input-morning-prep").value = String(c.morning_prep_minutes ?? 30);
    }
    fillSelect($("sel-lunch-start"), TIME_OPTIONS.lunchStart, c.lunch_start);
    fillSelect($("sel-lunch-end"), TIME_OPTIONS.lunchEnd, c.lunch_end);
    fillSelect($("sel-dinner-start"), TIME_OPTIONS.dinnerStart, c.dinner_start);
    fillSelect($("sel-dinner-end"), TIME_OPTIONS.dinnerEnd, c.dinner_end);
    fillSelect($("sel-party-wake"), TIME_OPTIONS.partyWake, c.party_buffer.next_day_start_time);

    $("input-course-grace").value = cfg.course_start_grace_minutes ?? 5;
    $("toggle-party-enabled").checked = Boolean(c.party_buffer.enabled);
    $("input-party-keywords").value = (c.party_buffer.keywords || []).join(", ");

    const t = cfg.transport || {};
    $("toggle-tram-enabled").checked = t.enabled !== false;
    if ($("input-transport-home-address")) $("input-transport-home-address").value = t.home_address || "";
    if ($("input-profile-city")) $("input-profile-city").value = t.home_city || "";
    if ($("input-transport-tram-stop")) $("input-transport-tram-stop").value = t.nearest_tram_stop || "";
    if ($("sel-transport-commute-mode")) {
      const modeVal = t.commute_mode === "tram" ? "transit" : (t.commute_mode || "transit");
      $("sel-transport-commute-mode").value = modeVal;
    }
    if ($("sel-transport-campus-pack")) $("sel-transport-campus-pack").value = t.campus_pack || "auto";
    const destModes = t.destination_modes || {};
    if ($("sel-mode-claudin")) $("sel-mode-claudin").value = destModes.claudin_lejeune || "tram";
    if ($("sel-mode-carpeaux")) $("sel-mode-carpeaux").value = destModes.carpeaux || "walk";
    if ($("input-parents-home-address")) $("input-parents-home-address").value = t.parents_home_address || "";
    if ($("input-main-train-route")) $("input-main-train-route").value = t.main_train_route || "";
    if ($("sel-train-station-margin")) {
      $("sel-train-station-margin").value = String(t.train_station_margin_minutes ?? 10);
    }
    if ($("toggle-auto-sync-ics-google")) {
      $("toggle-auto-sync-ics-google").checked = Boolean(cfg.auto_sync_ics_to_google);
    }
    if ($("toggle-show-dismissed-courses")) {
      $("toggle-show-dismissed-courses").checked = cfg.show_dismissed_courses !== false;
    }
    renderTransportSummary();
    renderTransvillesStatus();
    renderNearbyStops(t);

    const dynRulesA = Array.isArray(cfg.dynamic_rules) ? cfg.dynamic_rules : [];
    const dynRulesB = Array.isArray(cfg.recurring_dynamic_events) ? cfg.recurring_dynamic_events : [];
    const seenDyn = new Set();
    state.dynamicRules = [...dynRulesA, ...dynRulesB]
      .filter((r) => {
        if (!r || seenDyn.has(r.id)) return false;
        seenDyn.add(r.id);
        return true;
      })
      .map((r) => ({ ...r }));
    renderDynamicRulesList();
    renderDynamicOccurrencesSummary();

    state.recurringGroceries = Array.isArray(cfg.recurring_groceries)
      ? cfg.recurring_groceries.map((g) => ({ ...g }))
      : [];
    if ($("sel-drive-provider") && cfg.last_drive_provider) {
      const selDrive = $("sel-drive-provider");
      const customDrive = $("input-drive-provider-custom");
      const hasOpt = Array.from(selDrive.options).some((o) => o.value === cfg.last_drive_provider);
      if (hasOpt) {
        selDrive.value = cfg.last_drive_provider;
        if (customDrive) customDrive.classList.add("hidden");
      } else {
        selDrive.value = "__custom__";
        if (customDrive) {
          customDrive.value = cfg.last_drive_provider;
          customDrive.classList.remove("hidden");
        }
      }
    }
    if (Array.isArray(cfg.todo_tasks) && cfg.todo_tasks.length > 0 && state.tasks.length === 0) {
      state.tasks = cfg.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
      renderTasksList();
    }

    $("input-gemini-key").value = cfg.gemini_api_key || "";
    if ($("input-ai-proxy-url")) $("input-ai-proxy-url").value = cfg.ai_proxy_url || "";
    if ($("input-update-manifest-url")) $("input-update-manifest-url").value = cfg.update_manifest_url || "";
    const aiProvider = cfg.ai_provider || "gemini";
    const ollamaCfg = cfg.ollama || {};
    if ($("sel-ai-provider")) $("sel-ai-provider").value = aiProvider;
    if ($("input-ollama-url")) $("input-ollama-url").value = ollamaCfg.base_url || "http://127.0.0.1:11434";
    if ($("input-ollama-model")) $("input-ollama-model").value = ollamaCfg.model || "qwen2.5:7b";
    if ($("input-ollama-timeout")) $("input-ollama-timeout").value = String(ollamaCfg.timeout_seconds ?? 20);
    if ($("input-tasks-api-url")) $("input-tasks-api-url").value = cfg.tasks_api_url || "";
    if ($("input-tasks-api-token")) $("input-tasks-api-token").value = cfg.tasks_api_token || "";
    $("settings-model-badge").textContent = aiProvider === "ollama"
      ? `Ollama · ${ollamaCfg.model || "qwen2.5:7b"}`
      : (cfg.gemini_model || "gemini-3.5-flash-lite");

    state.uiTheme = cfg.ui_theme || cfg.theme_preset || "night-bordeaux";
    state.themePreset = state.uiTheme;
    state.workIntensity = cfg.work_intensity || "balanced";
    renderWorkIntensityPills();
    state.categoryColors = { ...(cfg.category_colors || {}) };
    state.favoriteStores = Array.isArray(cfg.favorite_stores) ? cfg.favorite_stores : [];
    state.groceryItems = Array.isArray(cfg.grocery_items) ? cfg.grocery_items.map((g) => ({ ...g })) : [];
    state.mealPlan = Array.isArray(cfg.meal_plan) ? cfg.meal_plan.map((m) => ({ ...m })) : [];
    state.appointmentRequests = Array.isArray(cfg.appointment_requests)
      ? cfg.appointment_requests.map((r) => ({ ...r }))
      : [];

    const ident = cfg.user_identity || {};
    const places = cfg.places || {};
    const homePlace = {
      ...(places.home || {}),
      address: (places.home && places.home.address) || t.home_address || "",
      city: (places.home && places.home.city) || t.home_city || "",
      postcode: (places.home && places.home.postcode) || t.home_postcode || "",
      lat: (places.home && places.home.lat != null) ? places.home.lat : (t.home_lat ?? null),
      lon: (places.home && places.home.lon != null) ? places.home.lon : (t.home_lon ?? null),
    };
    const workPlace = {
      ...(places.work_or_school || {}),
      address: (places.work_or_school && places.work_or_school.address) || cfg.school_or_workplace || "",
    };
    const gymPlace = {
      ...(places.gym || {}),
      address: (places.gym && (places.gym.address || places.gym.city || places.gym.label)) || "",
    };
    if ($("input-id-firstname")) $("input-id-firstname").value = ident.first_name || cfg.profile_label || "";
    if ($("input-id-lastname")) $("input-id-lastname").value = ident.last_name || "";
    initSettingsPlacePickers();
    if (_settingsPlacePickers) {
      _settingsPlacePickers.home.setPlace(homePlace);
      _settingsPlacePickers.work_or_school.setPlace(workPlace);
      _settingsPlacePickers.gym.setPlace(gymPlace);
    } else {
      if ($("input-place-home")) $("input-place-home").value = homePlace.address;
      if ($("input-profile-school")) $("input-profile-school").value = workPlace.address;
      if ($("input-place-gym")) $("input-place-gym").value = gymPlace.address;
    }
    _notifySettingsPlacesChanged();
    if ($("input-id-phone")) $("input-id-phone").value = ident.phone || "";
    if ($("input-id-email")) $("input-id-email").value = ident.email || "";

    applyThemeAndColors(state.themePreset, state.categoryColors);
    populateStoreSelect();
    renderMealsList();
    renderMealIngredientsPreview();
    renderGroceryList();
    renderRecurringGroceriesList();
    renderDriveReminder();
    renderOverviewPanel();
    renderProactiveAppointments();
    renderAppointmentRequests();
    renderAppointmentMatches();
    renderAppointmentBanner();
    renderSettingsGoogleStatus();
    renderIcsCacheStatus();
    } finally {
      state.isPopulatingSettings = false;
      setSettingsDirty(false);
      if (sp.components && typeof sp.components.syncNumberSteppers === "function") {
        sp.components.syncNumberSteppers();
      }
    }
  }


  function renderSettingsGoogleStatus() {
    const badge = $("settings-google-badge");
    const connectBtn = $("btn-connect-google");
    const disconnectBtn = $("btn-disconnect-google");
    const subBox = $("settings-subcalendars");

    if (state.googleConnected) {
      badge.className = "pill pill-ai";
      badge.textContent = `Connecté (${state.googleEmail || "Google"})`;
      connectBtn.classList.add("hidden");
      disconnectBtn.classList.remove("hidden");
    } else {
      badge.className = "pill pill-commute";
      badge.textContent = "Google non connecté";
      connectBtn.classList.remove("hidden");
      disconnectBtn.classList.add("hidden");
    }

    const personalBox = $("settings-personal-calendars");
    const googleDependentIds = [
      "btn-refresh-calendars",
      "btn-sync-ics-google",
      "btn-sync-all-google",
      "btn-create-ics-calendar",
      "sel-ics-sync-calendar",
      "toggle-auto-sync-ics-google",
    ];
    googleDependentIds.forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.disabled = !state.googleConnected;
      if (!state.googleConnected) {
        el.title = "Connecte d'abord ton compte Google Calendar.";
      } else if (el.title === "Connecte d'abord ton compte Google Calendar.") {
        el.title = "";
      }
    });

    if (!state.googleConnected) {
      subBox.innerHTML = `<span class="hint-text">Connecte ton compte Google pour sélectionner les sous-calendriers contenant ton emploi du temps.</span>`;
      if (personalBox) {
        personalBox.innerHTML = `<span class="hint-text">Connecte ton compte Google pour choisir tes agendas personnels à lire (événements, billets de train…).</span>`;
      }
      return;
    }

    if (!state.calendars || state.calendars.length === 0) {
      subBox.innerHTML = `<span class="hint-text">Aucun calendrier trouvé — clique sur « Rafraîchir mes sous-calendriers ».</span>`;
      if (personalBox) {
        personalBox.innerHTML = `<span class="hint-text">Aucun agenda personnel trouvé — clique sur « Rafraîchir mes sous-calendriers ».</span>`;
      }
      return;
    }

    const selectedIds = new Set(
      (state.config && state.config.google_timetable_calendar_ids) || []
    );
    const selectedPersonalIds = new Set(
      (state.config && state.config.google_personal_calendar_ids) || ["primary"]
    );
    const selectableCalendars = state.calendars.filter(
      (cal) => String(cal.summary || "").trim().toLowerCase() !== "smartplanner inbox"
    );
    subBox.innerHTML = selectableCalendars
      .map((cal) => {
        const checked = selectedIds.has(cal.id) ? "checked" : "";
        const label = cal.primary ? `${cal.summary} (Principal)` : cal.summary;
        return `
          <label class="subcal-item">
            <input type="checkbox" class="subcal-checkbox" value="${escapeHtml(cal.id)}" ${checked} />
            <span>${escapeHtml(label)}</span>
          </label>
        `;
      })
      .join("");

    if (personalBox) {
      personalBox.innerHTML = selectableCalendars.length > 0
        ? selectableCalendars
          .map((cal) => {
            const isChecked = selectedPersonalIds.has(cal.id) || (cal.primary && selectedPersonalIds.has("primary"));
            const label = cal.primary ? `${cal.summary} (Principal)` : cal.summary;
            return `
              <label class="subcal-item">
                <input type="checkbox" class="personal-cal-checkbox" value="${escapeHtml(cal.primary ? "primary" : cal.id)}" ${isChecked ? "checked" : ""} />
                <span>${escapeHtml(label)}</span>
              </label>
            `;
          })
          .join("")
        : `<span class="hint-text">Aucun agenda personnel disponible sur ce compte Google.</span>`;
    }

    const icsSyncSel = $("sel-ics-sync-calendar");
    if (icsSyncSel) {
      const currentTarget = (state.config && state.config.google_ics_sync_calendar_id) || "primary";
      const opts = [
        `<option value="primary">Agenda principal (recommandé pour iPhone / Calendrier Apple)</option>`,
        ...selectableCalendars
          .filter((cal) => !cal.primary)
          .map((cal) => `<option value="${escapeHtml(cal.id)}">${escapeHtml(cal.summary)}</option>`),
      ];
      icsSyncSel.innerHTML = opts.join("");
      if (Array.from(icsSyncSel.options).some((o) => o.value === currentTarget)) {
        icsSyncSel.value = currentTarget;
      } else {
        icsSyncSel.value = "primary";
      }
    }
  }

  async function handleSyncIcsCoursesToGoogle() {
    if (!state.googleConnected) {
      showToast("Connecte d'abord ton compte Google Calendar.", "warn");
      return;
    }
    if (state.isSyncingIcs) return;
    state.isSyncingIcs = true;
    const btn = $("btn-sync-ics-google");
    const spinner = $("sync-ics-spinner");
    const label = $("sync-ics-btn-label");
    if (btn) btn.disabled = true;
    if (spinner) spinner.classList.remove("hidden");
    if (label) label.textContent = "Synchronisation .ics…";

    try {
      const calId = ($("sel-ics-sync-calendar") && $("sel-ics-sync-calendar").value) || "primary";
      const data = await callApi("sync_ics_courses_to_google", calId);
      if (data.agenda) applyAgendaPayload(data.agenda);
      const parts = [];
      if (data.created) parts.push(`${data.created} ajouté(s)`);
      if (data.updated) parts.push(`${data.updated} mis à jour`);
      if (data.deleted) parts.push(`${data.deleted} retiré(s)`);
      const summary = parts.length > 0 ? parts.join(", ") : "déjà à jour";
      showToast(`Cours .ics synchronisés sur Google Calendar (${summary}) !`, "success", 4200);
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isSyncingIcs = false;
      if (btn) btn.disabled = false;
      if (spinner) spinner.classList.add("hidden");
      if (label) label.textContent = "Synchroniser mes cours .ics";
    }
  }

  async function handleSyncAllToGoogle() {
    if (!state.googleConnected) {
      showToast("Connecte d'abord ton compte Google Calendar.", "warn");
      return;
    }
    try {
      const data = await callApi("sync_all_to_google");
      if (data.agenda) applyAgendaPayload(data.agenda);
      const total = Number(data.pushed_local || 0) + Number(data.pushed_dynamic || 0);
      const icsCreated = data.ics_sync ? Number(data.ics_sync.created || 0) : 0;
      showToast(
        total + icsCreated > 0
          ? `Synchronisation terminée (${total} événement(s) et ${icsCreated} cours poussé(s) sur Google Calendar).`
          : "Ton agenda Google Calendar est déjà parfaitement à jour !",
        "success",
        4200
      );
    } catch (err) {
      showToast(err.message, "error", 6000);
    }
  }

  async function handleCreateIcsSyncCalendar() {
    if (!state.googleConnected) {
      showToast("Connecte d'abord ton compte Google Calendar.", "warn");
      return;
    }
    try {
      const data = await callApi("create_ics_sync_calendar");
      if (data.config) state.config = data.config;
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderSettingsGoogleStatus();
      showToast("Calendrier dédié « Emploi du temps (SmartPlanner) » créé et sélectionné !", "success", 4500);
    } catch (err) {
      showToast(err.message, "error", 6000);
    }
  }

  async function handleHideDismissedIcsCourse(dismissKey, title) {
    if (!dismissKey) return;
    try {
      const data = await callApi("hide_dismissed_ics_event", dismissKey);
      if (data.config) state.config = data.config;
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderOverviewPanel();
      showToast(
        `Cours annulé « ${title || "ENT"} » masqué de la vue (rétablissable dans Réglages).`,
        "info",
        3800
      );
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  function renderSettingsVoiceInbox() {
    const badge = $("settings-voice-inbox-badge");
    const btn = $("btn-create-voice-inbox");
    const label = $("voice-inbox-btn-label");
    const statusEl = $("settings-voice-inbox-status");
    if (!badge || !btn || !statusEl) return;

    if (!state.googleConnected) {
      badge.className = "pill pill-commute";
      badge.textContent = "Google non connecté";
      btn.classList.remove("hidden");
      btn.disabled = true;
      label.textContent = "Créer mon agenda vocal Android (SmartPlanner Inbox)";
      statusEl.textContent = "Connecte ton compte Google Calendar pour activer l'import vocal Android.";
      return;
    }

    if (state.voiceInboxExists) {
      badge.className = "pill pill-ai";
      badge.textContent = "Détecté ✓";
      btn.classList.add("hidden");
      const pending = (state.voiceInboxTasks || []).length;
      statusEl.textContent =
        pending > 0
          ? `Agenda SmartPlanner Inbox actif — ${pending} tâche(s) vocale(s) détectée(s) et importée(s) dans Tâches & IA.`
          : "Agenda SmartPlanner Inbox actif — aucune tâche vocale en attente pour le moment.";
    } else {
      badge.className = "pill pill-commute";
      badge.textContent = "Non créé";
      btn.classList.remove("hidden");
      btn.disabled = state.isCreatingVoiceInbox;
      label.textContent = state.isCreatingVoiceInbox
        ? "Création de SmartPlanner Inbox…"
        : "Créer mon agenda vocal Android (SmartPlanner Inbox)";
      statusEl.textContent =
        "Clique sur le bouton ci-dessus pour créer automatiquement le sous-calendrier SmartPlanner Inbox sur ton compte Google.";
    }
  }

  async function handleCreateVoiceInbox() {
    if (!state.googleConnected) {
      showToast("Connecte d'abord ton compte Google Calendar.", "warn");
      return;
    }
    if (state.isCreatingVoiceInbox) return;
    state.isCreatingVoiceInbox = true;
    $("voice-inbox-spinner").classList.remove("hidden");
    renderSettingsVoiceInbox();

    try {
      const data = await callApi("create_voice_inbox_calendar");
      if (data.agenda) applyAgendaPayload(data.agenda);
      showToast(
        data.created
          ? "Agenda vocal « SmartPlanner Inbox » créé sur ton compte Google !"
          : "Agenda vocal « SmartPlanner Inbox » déjà actif !",
        "success"
      );
    } catch (err) {
      showToast(err.message, "error", 6500);
    } finally {
      state.isCreatingVoiceInbox = false;
      $("voice-inbox-spinner").classList.add("hidden");
      renderSettingsVoiceInbox();
    }
  }

  function renderIcsCacheStatus() {
    const el = $("settings-ics-cache-status");
    const active = state.agenda ? state.agenda.ics_cache_active : false;
    const dismissedCount =
      (state.agenda && typeof state.agenda.dismissed_ics_count === "number")
        ? state.agenda.dismissed_ics_count
        : ((state.config && Array.isArray(state.config.dismissed_ics_events))
            ? state.config.dismissed_ics_events.length
            : 0);
    const restoreBtn = $("btn-restore-dismissed-ics");
    const panelEl = $("settings-dismissed-courses-panel");
    const listEl = $("settings-dismissed-courses-list");
    const dismissedList = (state.agenda && Array.isArray(state.agenda.dismissed_ics_list))
      ? state.agenda.dismissed_ics_list
      : [];

    if (restoreBtn) {
      restoreBtn.classList.toggle("hidden", dismissedCount <= 0);
      restoreBtn.textContent = `Cours annulés (${dismissedCount})`;
    }
    if (panelEl && dismissedCount <= 0) {
      panelEl.classList.add("hidden");
      if (restoreBtn) restoreBtn.setAttribute("aria-expanded", "false");
    }
    if (listEl) {
      if (dismissedList.length === 0) {
        listEl.innerHTML = `<div class="hint-text">Aucun cours annulé.</div>`;
      } else {
        listEl.innerHTML = dismissedList
          .map(
            (item) => `
              <div class="dismissed-course-row">
                <div class="dismissed-course-info">
                  <div class="dismissed-course-title">${escapeHtml(item.title || "Cours ENT")}</div>
                  <div class="dismissed-course-date">${escapeHtml(item.date_label || "")}</div>
                </div>
                <button
                  class="btn btn-secondary btn-sm"
                  type="button"
                  data-action="restore-course"
                  data-dismiss-key="${escapeHtml(item.dismiss_key)}"
                  data-title="${escapeHtml(item.title || "Cours ENT")}"
                >Rétablir</button>
              </div>
            `
          )
          .join("");
      }
    }
    const baseMsg = active
      ? "Copie locale active : timetable.ics (disponible hors-ligne)."
      : "Aucun fichier .ics importé pour le moment.";
    el.textContent =
      dismissedCount > 0
        ? `${baseMsg} · ${dismissedCount} cours annulé(s).`
        : baseMsg;
  }

  function openRestoreCourseConflictModal(dismissKey, courseTitle, conflicts) {
    const bd = $("quick-modal-backdrop");
    const titleEl = $("quick-modal-title");
    const bodyEl = $("quick-modal-body");
    if (!bd || !titleEl || !bodyEl) return;

    const taskNames = (conflicts || []).map((c) => c.title).filter(Boolean).join(", ");
    titleEl.textContent = `Rétablir « ${courseTitle || "ce cours"} »`;
    bodyEl.innerHTML = `
      <p class="card-desc" style="margin-top:0;">
        Une tâche est placée sur ce créneau (<strong>${escapeHtml(taskNames)}</strong>).
        La remettre dans la liste ou garder les deux ?
      </p>
      <div class="quick-modal-actions">
        <button class="btn btn-secondary" type="button" id="qm-restore-keep-both">Garder les deux</button>
        <button class="btn btn-primary" type="button" id="qm-restore-return-list">Remettre dans la liste</button>
      </div>
    `;
    bd.classList.remove("hidden");

    const btnReturn = bodyEl.querySelector("#qm-restore-return-list");
    const btnKeep = bodyEl.querySelector("#qm-restore-keep-both");
    if (btnReturn) {
      btnReturn.addEventListener("click", () => {
        closeQuickModal();
        handleRestoreSingleIcsCourse(dismissKey, courseTitle, "return_to_list");
      });
    }
    if (btnKeep) {
      btnKeep.addEventListener("click", () => {
        closeQuickModal();
        handleRestoreSingleIcsCourse(dismissKey, courseTitle, "keep_both");
      });
    }
  }

  async function handleRestoreSingleIcsCourse(dismissKey, title, conflictResolution = "") {
    if (!dismissKey) return;
    try {
      const data = await callApi("restore_single_dismissed_ics_event", dismissKey, conflictResolution);
      if (data.needs_confirmation && Array.isArray(data.conflicts) && data.conflicts.length > 0) {
        openRestoreCourseConflictModal(dismissKey, data.course_title || title, data.conflicts);
        return;
      }
      if (data.config) state.config = data.config;
      if (Array.isArray(data.todo_tasks)) {
        state.tasks = data.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
      }
      if (Array.isArray(data.proposed_events)) {
        state.proposals = data.proposed_events;
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderTasksList();
      renderProposalsList();
      renderOverviewPanel();
      const returnedMsg =
        Array.isArray(data.returned_tasks) && data.returned_tasks.length > 0
          ? ` — « ${data.returned_tasks.join(", ")} » remise dans la liste.`
          : " — trajets et règles recalculés.";
      showToast(
        `Cours « ${title || "ENT"} » rétabli${returnedMsg}`,
        "success",
        4200
      );
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  async function handleDismissIcsCourse(dismissKey, title) {
    if (!dismissKey) return;
    try {
      const data = await callApi("dismiss_ics_event", dismissKey);
      if (data.config) state.config = data.config;
      if (data.agenda) applyAgendaPayload(data.agenda);
      showToast(
        "Cours annulé ·",
        "info",
        8000,
        {
          label: "Annuler",
          onClick: () => handleRestoreSingleIcsCourse(dismissKey, title),
        }
      );
    } catch (err) {
      showToast(err.message, "error", 5500);
    }
  }

  async function handleRestoreDismissedIcs() {
    try {
      const data = await callApi("restore_dismissed_ics_events");
      if (data.config) state.config = data.config;
      if (data.agenda) applyAgendaPayload(data.agenda);
      showToast(
        `${data.restored_count || 0} cours annulé(s) rétabli(s) dans l'emploi du temps !`,
        "success",
        4000
      );
    } catch (err) {
      showToast(err.message, "error", 5500);
    }
  }

  function openPermanentRulesSettings() {
    navigate("settings", "recurring");
    const card = $("card-dynamic-rules");
    if (card && typeof card.scrollIntoView === "function") {
      card.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    if ($("input-dyn-title")) {
      $("input-dyn-title").focus();
    }
  }

  function setSettingsDirty(isDirty) {
    state.settingsDirty = Boolean(isDirty);
    const footer = $("settings-footer");
    const btn = $("btn-save-settings");
    if (footer) {
      footer.classList.toggle("hidden", !state.settingsDirty);
    }
    if (btn) {
      btn.disabled = !state.settingsDirty || state.isSavingSettings;
    }
  }

  async function handleSaveSettings(opts = {}) {
    if (state.isPopulatingSettings) return;
    if (state.isSavingSettings) {
      state.settingsSaveQueued = true;
      return;
    }
    state.isSavingSettings = true;
    const btn = $("btn-save-settings");
    const spinner = $("save-spinner");
    if (btn) btn.disabled = true;
    if (spinner && !opts.auto) spinner.classList.remove("hidden");

    try {
      const subcalBoxes = Array.from(document.querySelectorAll(".subcal-checkbox"));
      const timetableIds =
        subcalBoxes.length > 0
          ? subcalBoxes.filter((b) => b.checked).map((b) => b.value)
          : (state.config && state.config.google_timetable_calendar_ids) || [];

      const personalBoxes = Array.from(document.querySelectorAll(".personal-cal-checkbox"));
      const personalIds =
        personalBoxes.length > 0
          ? personalBoxes.filter((b) => b.checked).map((b) => b.value)
          : (state.config && state.config.google_personal_calendar_ids) || ["primary"];

      const keywords = $("input-party-keywords")
        .value.split(",")
        .map((s) => s.trim())
        .filter(Boolean);

      const transportPayload = {
        enabled: $("toggle-tram-enabled").checked,
      };
      if ($("input-transport-home-address")) {
        transportPayload.home_address = $("input-transport-home-address").value.trim();
      }
      if ($("input-profile-city")) {
        transportPayload.home_city = $("input-profile-city").value.trim();
      }
      if ($("input-transport-tram-stop")) {
        transportPayload.nearest_tram_stop = $("input-transport-tram-stop").value.trim();
      }
      if ($("sel-transport-commute-mode")) {
        transportPayload.commute_mode = $("sel-transport-commute-mode").value || "transit";
      }
      if ($("sel-transport-campus-pack")) {
        transportPayload.campus_pack = $("sel-transport-campus-pack").value || "auto";
      }
      if ($("sel-mode-claudin") && $("sel-mode-carpeaux")) {
        transportPayload.destination_modes = {
          claudin_lejeune: $("sel-mode-claudin").value || "tram",
          carpeaux: $("sel-mode-carpeaux").value || "walk",
        };
      }
      if ($("input-parents-home-address")) {
        transportPayload.parents_home_address = $("input-parents-home-address").value.trim();
      }
      if ($("input-main-train-route")) {
        transportPayload.main_train_route = $("input-main-train-route").value.trim();
      }
      if ($("sel-train-station-margin")) {
        transportPayload.train_station_margin_minutes = parseInt($("sel-train-station-margin").value, 10) || 10;
      }

      const placesSnap = _getSettingsPlacesSnapshot();
      const homeCityVal = $("input-profile-city") ? $("input-profile-city").value.trim() : (placesSnap.home.city || "");
      const homePlacePayload = {
        ...placesSnap.home,
        city: homeCityVal || placesSnap.home.city || "",
      };
      const workPlacePayload = { ...placesSnap.work_or_school };
      const gymPlacePayload = { ...placesSnap.gym };
      const workOrSchoolVal = workPlacePayload.address || workPlacePayload.label || "";
      transportPayload.home_address = homePlacePayload.address || transportPayload.home_address || "";
      transportPayload.home_city = homePlacePayload.city || transportPayload.home_city || "";
      transportPayload.home_postcode = homePlacePayload.postcode || "";
      transportPayload.home_lat = homePlacePayload.lat ?? null;
      transportPayload.home_lon = homePlacePayload.lon ?? null;

      const bedtimeTargetVal = $("sel-sleep-start").value;
      const wakeTargetVal = $("sel-sleep-end").value;
      const rawMorningPrep = $("input-morning-prep") ? parseInt($("input-morning-prep").value, 10) : 30;
      const morningPrepVal = Number.isNaN(rawMorningPrep) ? 30 : Math.max(0, Math.min(180, rawMorningPrep));

      const payload = {
        ics_url: $("input-ics-url").value.trim(),
        google_personal_calendar_ids: personalIds.length > 0 ? personalIds : ["primary"],
        google_timetable_calendar_ids: timetableIds,
        google_ics_sync_calendar_id: ($("sel-ics-sync-calendar") && $("sel-ics-sync-calendar").value) || "primary",
        auto_sync_ics_to_google: Boolean($("toggle-auto-sync-ics-google") && $("toggle-auto-sync-ics-google").checked),
        gemini_api_key: $("input-gemini-key").value.trim(),
        ai_proxy_url: ($("input-ai-proxy-url") ? $("input-ai-proxy-url").value.trim() : ""),
        update_manifest_url: ($("input-update-manifest-url") ? $("input-update-manifest-url").value.trim() : ""),
        school_or_workplace: workOrSchoolVal,
        places: {
          home: homePlacePayload,
          work_or_school: workPlacePayload,
          gym: gymPlacePayload,
        },
        profile_label: ($("input-id-firstname") ? $("input-id-firstname").value.trim() : ""),
        ai_provider: ($("sel-ai-provider") ? $("sel-ai-provider").value : "gemini") || "gemini",
        ollama: {
          base_url: ($("input-ollama-url") ? $("input-ollama-url").value.trim() : "") || "http://127.0.0.1:11434",
          model: ($("input-ollama-model") ? $("input-ollama-model").value.trim() : "") || "qwen2.5:7b",
          timeout_seconds: Math.max(5, Math.min(120, parseFloat($("input-ollama-timeout") ? $("input-ollama-timeout").value : "20") || 20)),
        },
        tasks_api_url: normalizeTasksApiUrl($("input-tasks-api-url") ? $("input-tasks-api-url").value : ""),
        tasks_api_token: ($("input-tasks-api-token") ? $("input-tasks-api-token").value.trim() : ""),
        course_start_grace_minutes: parseInt($("input-course-grace").value || "5", 10),
        constraints: {
          bedtime_target: bedtimeTargetVal,
          wake_target: wakeTargetVal,
          morning_prep_minutes: morningPrepVal,
          sleep_start: bedtimeTargetVal,
          sleep_end: wakeTargetVal,
          lunch_start: $("sel-lunch-start").value,
          lunch_end: $("sel-lunch-end").value,
          dinner_start: $("sel-dinner-start").value,
          dinner_end: $("sel-dinner-end").value,
          party_buffer: {
            enabled: $("toggle-party-enabled").checked,
            next_day_start_time: $("sel-party-wake").value,
            keywords: keywords.length > 0 ? keywords : undefined,
          },
        },
        transport: transportPayload,
        dynamic_rules: state.dynamicRules,
        ui_theme: state.uiTheme,
        theme_preset: state.uiTheme,
        category_colors: state.categoryColors,
        grocery_items: state.groceryItems,
        user_identity: {
          first_name: ($("input-id-firstname") ? $("input-id-firstname").value : "").trim(),
          last_name: ($("input-id-lastname") ? $("input-id-lastname").value : "").trim(),
          phone: ($("input-id-phone") ? $("input-id-phone").value : "").trim(),
          email: ($("input-id-email") ? $("input-id-email").value : "").trim(),
        },
      };

      const data = await callApi("save_settings", payload);
      state.config = data.config;
      if ("estimated_drive_minutes" in data) {
        state.estimatedDriveMinutes =
          typeof data.estimated_drive_minutes === "number" ? data.estimated_drive_minutes : null;
      }
      if (data.profile_ui) state.profileUi = data.profile_ui;
      if (Array.isArray(data.available_profiles)) state.availableProfiles = data.available_profiles;
      if (typeof data.campus_pack_active === "boolean") state.campusPackActive = data.campus_pack_active;
      if ($("input-tasks-api-url") && data.config) {
        $("input-tasks-api-url").value = data.config.tasks_api_url || "";
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderTransportSummary();
      renderTransvillesStatus();
      renderNearbyStops(data.config && data.config.transport);
      if (sp.profile && sp.profile.applyProfileUi) sp.profile.applyProfileUi();
      setSettingsDirty(false);
      showToast("Enregistré", "success", 1800);
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isSavingSettings = false;
      if (spinner) spinner.classList.add("hidden");
      setSettingsDirty(state.settingsDirty);
      if (state.settingsSaveQueued) {
        state.settingsSaveQueued = false;
        handleSaveSettings({ auto: true });
      }
    }
  }

  async function persistDynamicRules() {
    try {
      const data = await callApi("save_settings", { dynamic_rules: state.dynamicRules });
      state.config = data.config;
      state.dynamicRules = Array.isArray(data.config.dynamic_rules)
        ? data.config.dynamic_rules.map((r) => ({ ...r }))
        : [];
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderDynamicRulesList();
    } catch (err) {
      showToast(err.message, "error", 6000);
    }
  }

  async function handleAddDynamicRule() {
    const title = $("input-dyn-title").value.trim();
    if (!title) {
      showToast("Indique un titre pour la tâche récurrente.", "warn");
      $("input-dyn-title").focus();
      return;
    }
    const days = Array.from(document.querySelectorAll("#dyn-weekdays-picker .weekday-chip.active"))
      .map((btn) => parseInt(btn.dataset.day, 10))
      .filter((n) => !Number.isNaN(n));
    if (days.length === 0) {
      showToast("Sélectionne au moins un jour de la semaine.", "warn");
      return;
    }

    const existingIdx = state.dynamicRules.findIndex((r) => r.id === state.editingDynamicRuleId);
    const newRule = {
      id: existingIdx >= 0 ? state.editingDynamicRuleId : `dyn-${Date.now().toString(36)}`,
      title,
      enabled: true,
      days_of_week: days,
      duration_minutes: parseInt($("input-dyn-duration").value || "60", 10),
      anchor_mode: $("sel-dyn-anchor").value || "after_last_course",
      offset_minutes: parseInt($("input-dyn-offset").value || "30", 10),
      fallback_start_time: $("input-dyn-fallback").value.trim() || "17:30",
      location: $("input-dyn-location").value.trim(),
      description: "",
    };

    if (existingIdx >= 0) {
      state.dynamicRules[existingIdx] = newRule;
      state.editingDynamicRuleId = null;
      if ($("btn-add-dynamic-rule")) $("btn-add-dynamic-rule").textContent = "Ajouter la règle";
    } else {
      state.dynamicRules.push(newRule);
    }
    $("input-dyn-title").value = "";
    renderDynamicRulesList();
    await persistDynamicRules();
    showToast(`Règle dynamique « ${title} » enregistrée dans le planning !`, "success");
  }

  function startEditDynamicRule(ruleId) {
    const rule = (state.dynamicRules || []).find((r) => r.id === ruleId);
    if (!rule) return;
    state.editingDynamicRuleId = ruleId;
    if ($("input-dyn-title")) $("input-dyn-title").value = rule.title || "";
    if ($("input-dyn-duration")) $("input-dyn-duration").value = rule.duration_minutes ?? 60;
    if ($("sel-dyn-anchor")) $("sel-dyn-anchor").value = rule.anchor_mode || "after_last_course";
    if ($("input-dyn-offset")) $("input-dyn-offset").value = rule.offset_minutes ?? 30;
    if ($("input-dyn-fallback")) $("input-dyn-fallback").value = rule.fallback_start_time || "17:30";
    if ($("input-dyn-location")) $("input-dyn-location").value = rule.location || "";
    const activeDays = new Set(rule.days_of_week || []);
    document.querySelectorAll("#dyn-weekdays-picker .weekday-chip").forEach((chip) => {
      chip.classList.toggle("active", activeDays.has(parseInt(chip.dataset.day, 10)));
    });
    if ($("btn-add-dynamic-rule")) $("btn-add-dynamic-rule").textContent = "Enregistrer la modification";
    if ($("input-dyn-title")) $("input-dyn-title").focus();
  }

  async function handleSyncDynamicRules() {
    if (!state.googleConnected) {
      navigate("settings");
      showToast("Connecte d'abord ton compte Google Calendar.", "warn");
      return;
    }
    if (state.isSyncingDynamic) return;
    state.isSyncingDynamic = true;
    renderDynamicOccurrencesSummary();

    try {
      const data = await callApi("sync_dynamic_rules");
      if (data.agenda) applyAgendaPayload(data.agenda);
      showToast(
        `${data.pushed_count} créneau(x) récurrent(s) synchronisé(s) sur Google Agenda !`,
        "success"
      );
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isSyncingDynamic = false;
      renderDynamicOccurrencesSummary();
    }
  }


  async function refreshAgenda(silent = false) {
    if (state.isSyncing) return;
    state.isSyncing = true;
    const btn = $("btn-refresh-agenda");
    const icon = btn.querySelector(".spin-target");
    btn.disabled = true;
    icon.classList.add("spinning");
    $("refresh-btn-label").textContent = "Synchronisation…";

    try {
      const agenda = await callApi("refresh_agenda");
      applyAgendaPayload(agenda);
      if (agenda.auto_imported_ics && agenda.auto_imported_ics.file_name) {
        showToast(
          `Emploi du temps mis à jour automatiquement (${agenda.auto_imported_ics.file_name})`,
          "info",
          3800
        );
      } else if (agenda.warnings && agenda.warnings.length > 0) {
        showToast(agenda.warnings[0], "warn");
      } else if (!silent) {
        showToast("Agenda actualisé !", "success", 2600);
      }
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      state.isSyncing = false;
      btn.disabled = false;
      icon.classList.remove("spinning");
      $("refresh-btn-label").textContent = "Actualiser l'agenda";
    }
  }

  async function handleConnectGoogle() {
    const btn = $("btn-connect-google");
    btn.disabled = true;
    showToast("Ouverture du navigateur pour la connexion Google…", "info");
    try {
      const data = await callApi("connect_google");
      state.googleConnected = Boolean(data.google_connected);
      state.googleEmail = data.google_email || null;
      state.calendars = data.calendars || [];
      if (data.agenda) applyAgendaPayload(data.agenda);
      showToast("Compte Google Calendar connecté !", "success");
    } catch (err) {
      showToast(err.message, "error", 6500);
    } finally {
      btn.disabled = false;
    }
  }

  async function handleDisconnectGoogle() {
    try {
      const data = await callApi("disconnect_google");
      state.googleConnected = false;
      state.googleEmail = null;
      state.calendars = [];
      if (data.agenda) applyAgendaPayload(data.agenda);
      showToast("Compte Google Calendar déconnecté.", "warn");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleImportLocalIcs() {
    try {
      const data = await callApi("import_local_ics");
      if (data.cancelled) return;
      if (data.agenda) applyAgendaPayload(data.agenda);
      showToast(
        `Emploi du temps importé (${data.file_name} · ${data.imported_count} séance(s) sur 7j) !`,
        "success"
      );
    } catch (err) {
      showToast(err.message, "error", 6000);
    }
  }

  function renderOllamaStatus(health) {
    const badge = $("settings-ollama-badge");
    const statusEl = $("settings-ollama-status");
    if (!badge || !statusEl || !health) return;
    if (health.available && health.model_installed) {
      badge.className = "pill pill-ai";
      badge.textContent = "Ollama prêt ✓";
      const count = Array.isArray(health.models) ? health.models.length : 0;
      statusEl.textContent = `Connecté sur ${health.base_url} · Modèle « ${health.configured_model} » disponible (${count} modèle${count > 1 ? "s" : ""} installé${count > 1 ? "s" : ""}).`;
    } else if (health.available) {
      badge.className = "pill pill-commute";
      badge.textContent = "Modèle manquant";
      statusEl.textContent = health.error || `Modèle « ${health.configured_model} » absent sur ${health.base_url}.`;
    } else {
      badge.className = "pill pill-commute";
      badge.textContent = "Ollama arrêté";
      statusEl.textContent = health.error || `Serveur Ollama inaccessible sur ${health.base_url}. Repli déterministe actif.`;
    }
  }

  async function handleTestOllama() {
    const btn = $("btn-test-ollama");
    const spinner = $("ollama-test-spinner");
    const url = ($("input-ollama-url") ? $("input-ollama-url").value.trim() : "") || "http://127.0.0.1:11434";
    const model = ($("input-ollama-model") ? $("input-ollama-model").value.trim() : "") || "qwen2.5:7b";
    if (btn) btn.disabled = true;
    if (spinner) spinner.classList.remove("hidden");
    try {
      const health = await callApi("check_ollama_status", url, model);
      renderOllamaStatus(health);
      if (health.available && health.model_installed) {
        showToast(`Ollama prêt avec « ${health.configured_model} » !`, "success", 3200);
      } else if (health.available) {
        showToast(health.error || "Modèle Ollama non installé.", "warn", 4500);
      } else {
        showToast(health.error || "Serveur Ollama non détecté.", "warn", 4500);
      }
    } catch (err) {
      showToast(err.message, "error", 5000);
    } finally {
      if (btn) btn.disabled = false;
      if (spinner) spinner.classList.add("hidden");
    }
  }

  function normalizeTasksApiUrl(raw) {
    const cleaned = String(raw || "").trim();
    if (!cleaned) return "";
    const withScheme = cleaned.includes("://") ? cleaned : `http://${cleaned}`;
    return withScheme.replace(/\/+$/, "");
  }

  function renderTasksApiStatus(status) {
    const badge = $("settings-tasks-api-badge");
    const statusEl = $("settings-tasks-api-status");
    if (!badge || !statusEl || !status) return;
    if (status.available && status.auth_ok) {
      badge.className = "pill pill-ai";
      badge.textContent = "API connectée ✓";
      const count = Number(status.tasks_count || 0);
      statusEl.textContent = `Connectée sur ${status.base_url} · ${count} tâche${count > 1 ? "s" : ""} sur le serveur.`;
    } else if (status.available && !status.auth_ok) {
      badge.className = "pill pill-commute";
      badge.textContent = "Token invalide";
      statusEl.textContent = status.error || `Authentification refusée sur ${status.base_url}.`;
    } else {
      badge.className = "pill pill-commute";
      badge.textContent = "Hors ligne";
      statusEl.textContent = status.error || `API inaccessible sur ${status.base_url || "le serveur"}. Cache local actif.`;
    }
  }

  async function handleTestTasksApi() {
    const btn = $("btn-test-tasks-api");
    const spinner = $("tasks-api-test-spinner");
    const url = normalizeTasksApiUrl($("input-tasks-api-url") ? $("input-tasks-api-url").value : "");
    if ($("input-tasks-api-url") && url) $("input-tasks-api-url").value = url;
    const token = ($("input-tasks-api-token") ? $("input-tasks-api-token").value.trim() : "");
    if (btn) btn.disabled = true;
    if (spinner) spinner.classList.remove("hidden");
    try {
      const res = await callApi("check_tasks_api_status", url, token);
      renderTasksApiStatus(res);
      if (Array.isArray(res.todo_tasks)) {
        state.tasks = res.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
        renderTasksList();
      }
      if (res.available && res.auth_ok) {
        showToast("API tâches connectée et synchronisée !", "success", 3200);
      } else {
        showToast(res.error || "API tâches hors ligne.", "warn", 4500);
      }
    } catch (err) {
      showToast(err.message, "error", 5000);
    } finally {
      if (btn) btn.disabled = false;
      if (spinner) spinner.classList.add("hidden");
    }
  }

  function _stopUpdatePolling() {
    if (state.updatePollTimer) {
      clearInterval(state.updatePollTimer);
      state.updatePollTimer = null;
    }
  }

  function renderUpdateStatus(info) {
    const versionBadge = $("settings-version-badge");
    const badge = $("settings-update-badge");
    const statusEl = $("settings-update-status");
    const notesEl = $("settings-update-notes");
    const btnCheck = $("btn-check-updates");
    const spinner = $("check-updates-spinner");
    const btnDownload = $("btn-download-update");
    const btnApply = $("btn-apply-update");
    const progressWrap = $("update-progress-wrap");
    const progressBar = $("update-progress-bar");
    const progressLabel = $("update-progress-label");

    const curVer = (info && info.current_version) || state.appVersion || "0.4.1-universal";
    if (versionBadge) versionBadge.textContent = `v${curVer}`;
    if (!badge || !statusEl) return;

    const status = (info && info.status) || "idle";
    const latest = (info && info.latest_version) || "";
    const notes = (info && info.notes) || "";
    const progress = Number((info && info.progress) || 0);
    const errMsg = (info && info.error) || "";
    const canApply = info ? info.can_apply !== false : true;

    if (spinner) spinner.classList.toggle("hidden", status !== "checking");
    if (btnCheck) btnCheck.disabled = status === "checking" || status === "downloading" || status === "applying";
    if (btnDownload) btnDownload.classList.toggle("hidden", status !== "update_available");
    if (btnApply) {
      btnApply.classList.toggle("hidden", status !== "ready_to_apply" || !canApply);
    }
    if (notesEl) {
      const showNotes = Boolean(notes) && (status === "update_available" || status === "ready_to_apply");
      notesEl.classList.toggle("hidden", !showNotes);
      notesEl.textContent = showNotes ? notes : "";
    }
    if (progressWrap && progressBar && progressLabel) {
      const showProgress = status === "downloading" || status === "ready_to_apply";
      progressWrap.classList.toggle("hidden", !showProgress);
      const clamped = Math.max(0, Math.min(100, Math.round(progress)));
      progressBar.style.width = `${clamped}%`;
      progressLabel.textContent = status === "ready_to_apply" ? "100 % — vérifié (SHA-256)" : `${clamped} %`;
    }

    if (status === "checking") {
      badge.className = "pill pill-neutral";
      badge.textContent = "Vérification…";
      statusEl.textContent = "Recherche d'une nouvelle version en cours…";
    } else if (status === "up_to_date") {
      badge.className = "pill pill-routine";
      badge.textContent = "À jour";
      statusEl.textContent = `SmartPlanner v${curVer} est la dernière version.`;
    } else if (status === "update_available") {
      badge.className = "pill pill-ai";
      badge.textContent = `Mise à jour disponible v${latest}`;
      statusEl.textContent = `La version v${latest} est prête à être téléchargée.`;
    } else if (status === "downloading") {
      badge.className = "pill pill-ai";
      badge.textContent = "Téléchargement…";
      statusEl.textContent = `Téléchargement de la version v${latest} en cours…`;
    } else if (status === "ready_to_apply") {
      badge.className = "pill pill-routine";
      badge.textContent = "Prête à installer";
      statusEl.textContent = canApply
        ? `La version v${latest} est téléchargée et vérifiée. Clique sur « Redémarrer et mettre à jour ».`
        : `La version v${latest} est téléchargée et vérifiée (application automatique active uniquement dans SmartPlanner.exe).`;
    } else if (status === "applying") {
      badge.className = "pill pill-ai";
      badge.textContent = "Installation…";
      statusEl.textContent = "Fermeture et redémarrage automatique de SmartPlanner…";
    } else if (status === "error") {
      badge.className = "pill pill-party";
      badge.textContent = "Erreur";
      statusEl.textContent = errMsg || "Impossible de vérifier les mises à jour pour le moment.";
    } else {
      badge.className = "pill pill-commute";
      badge.textContent = "Non vérifié";
      statusEl.textContent = "Clique sur « Vérifier les mises à jour » pour rechercher une nouvelle version.";
    }
  }

  async function handleCheckForUpdates() {
    if (state.isCheckingUpdates) return;
    state.isCheckingUpdates = true;
    renderUpdateStatus({ status: "checking", current_version: state.appVersion });
    try {
      const info = await callApi("check_for_updates");
      state.updateStatus = info;
      renderUpdateStatus(info);
      if (info.status === "update_available") {
        showToast(`Mise à jour v${info.latest_version} disponible !`, "info", 4200);
      } else if (info.status === "up_to_date") {
        showToast("SmartPlanner est déjà à jour.", "success", 2800);
      } else if (info.status === "error") {
        showToast(info.error || "Erreur réseau lors de la vérification.", "warn", 5000);
      }
    } catch (err) {
      renderUpdateStatus({ status: "error", current_version: state.appVersion, error: err.message });
      showToast(err.message, "error", 5000);
    } finally {
      state.isCheckingUpdates = false;
    }
  }

  async function handleStartUpdateDownload() {
    try {
      const info = await callApi("start_update_download");
      state.updateStatus = info;
      renderUpdateStatus(info);
      _stopUpdatePolling();
      state.updatePollTimer = setInterval(async () => {
        try {
          const polled = await callApi("get_update_status");
          state.updateStatus = polled;
          renderUpdateStatus(polled);
          if (polled.status !== "downloading") {
            _stopUpdatePolling();
            if (polled.status === "ready_to_apply") {
              showToast("Mise à jour téléchargée et vérifiée !", "success", 4000);
            } else if (polled.status === "error") {
              showToast(polled.error || "Échec du téléchargement.", "error", 5500);
            }
          }
        } catch (_e) {
          _stopUpdatePolling();
        }
      }, 350);
    } catch (err) {
      renderUpdateStatus({ status: "error", current_version: state.appVersion, error: err.message });
      showToast(err.message, "error", 5000);
    }
  }

  async function handleApplyUpdate() {
    try {
      renderUpdateStatus({
        ...(state.updateStatus || {}),
        status: "applying",
        current_version: state.appVersion,
      });
      await callApi("apply_pending_update");
      showToast("Redémarrage pour installer la mise à jour…", "info", 3000);
    } catch (err) {
      renderUpdateStatus({
        ...(state.updateStatus || {}),
        status: "error",
        current_version: state.appVersion,
        error: err.message,
      });
      showToast(err.message, "error", 5500);
    }
  }


  function renderNearbyStops(transport) {
    const statusEl = $("settings-geocode-status");
    const listEl = $("settings-nearby-stops");
    const t = transport || (state.config && state.config.transport) || {};
    const mode = t.commute_mode || "transit";
    const isCar = mode === "car" || mode === "drive";
    const isDirect = isCar || mode === "walk" || mode === "bike";
    if (statusEl) {
      if (t.home_lat != null && t.home_lon != null) {
        const cityPart = [t.home_postcode, t.home_city].filter(Boolean).join(" ");
        const providerPart = !isDirect
          ? (t.transport_provider
            ? ` · Réseau : ${t.transport_provider}`
            : " · Réseau : non détecté (renseigne ton arrêt)")
          : "";
        const drivePart =
          isCar && typeof state.estimatedDriveMinutes === "number"
            ? ` · Trajet estimé : ${state.estimatedDriveMinutes} min en voiture`
            : "";
        statusEl.textContent = `Localisé : ${cityPart || t.home_address || "Domicile"} (${Number(t.home_lat).toFixed(4)}, ${Number(t.home_lon).toFixed(4)})${providerPart}${drivePart}`;
      } else {
        statusEl.textContent = isDirect
          ? "Saisis ton adresse puis clique sur « Localiser & estimer le trajet » (API BAN)."
          : "Saisis ton adresse puis clique sur « Localiser & détecter les transports » (API BAN + OpenStreetMap).";
      }
    }
    if (listEl) {
      if (isDirect) {
        listEl.innerHTML = "";
        return;
      }
      const stops = Array.isArray(t.nearby_stops) ? t.nearby_stops : [];
      if (stops.length === 0) {
        listEl.textContent = (t.home_lat != null && t.home_lon != null)
          ? "Aucun réseau ou arrêt pertinent détecté — renseigne ton arrêt manuellement."
          : "";
      } else {
        const summary = stops
          .slice(0, 6)
          .map((s) => `${escapeHtml(s.name)} (${escapeHtml(s.mode || "bus")}, ${escapeHtml(s.walk_minutes || "?")} min)`)
          .join(" · ");
        listEl.innerHTML = `Arrêts détectés : ${summary}`;
      }
    }
  }

  async function handleGeocodeAddress() {
    const input = $("input-transport-home-address");
    const address = input ? input.value.trim() : "";
    if (!address) {
      showToast("Saisis d'abord une adresse dans le champ Domicile.", "warn");
      return;
    }
    const modeSelect = $("sel-transport-commute-mode");
    const commuteMode =
      (modeSelect && modeSelect.value) ||
      (state.config && state.config.transport && state.config.transport.commute_mode) ||
      "transit";
    const isCar = commuteMode === "car" || commuteMode === "drive";

    const btn = $("btn-geocode-address");
    const spinner = $("geocode-spinner");
    const label = $("geocode-btn-label");
    if (btn) btn.disabled = true;
    if (spinner) spinner.classList.remove("hidden");
    if (label) label.textContent = "Localisation en cours…";

    try {
      const data = await callApi("geocode_and_discover_transport", address, commuteMode);
      if ("estimated_drive_minutes" in data) {
        state.estimatedDriveMinutes =
          typeof data.estimated_drive_minutes === "number" ? data.estimated_drive_minutes : null;
      }
      if (data.config) {
        state.config = data.config;
        populateSettingsForm(state.config);
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      const cityLabel = data.geocoded && data.geocoded.city ? data.geocoded.city : "OK";
      if (isCar) {
        const driveTxt =
          typeof data.estimated_drive_minutes === "number"
            ? ` · Trajet estimé : ${data.estimated_drive_minutes} min en voiture`
            : "";
        showToast(`Adresse géocodée (${cityLabel})${driveTxt}.`, "success", 4200);
      } else {
        const count = Array.isArray(data.nearby_stops) ? data.nearby_stops.length : 0;
        const packMsg = data.campus_pack_active ? " · Pack campus activé" : "";
        if (data.overpass_error) {
          if ($("settings-nearby-stops")) {
            $("settings-nearby-stops").textContent = data.overpass_error;
          }
          showToast(data.overpass_error, "warn", 5500);
        } else {
          const cacheHint = data.stops_from_cache ? " (cache local)" : "";
          const stopsTxt = count > 0
            ? `${count} arrêt(s) détecté(s)${cacheHint}`
            : "aucun arrêt détecté (renseigne ton arrêt)";
          showToast(
            `Adresse géocodée (${cityLabel}) · ${stopsTxt}${packMsg}.`,
            count > 0 ? "success" : "info",
            4200
          );
        }
      }
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      if (btn) btn.disabled = false;
      if (spinner) spinner.classList.add("hidden");
      if (label) {
        const isDirect = isCar || commuteMode === "walk" || commuteMode === "bike";
        label.textContent = isDirect
          ? "Localiser & estimer le trajet"
          : "Localiser & détecter les transports";
      }
    }
  }


  const settingsView = {
    configure,
    initSettingsPlacePickers,
    renderTransvillesStatus,
    handleUpdateTransvilles,
    renderNearbyStops,
    handleGeocodeAddress,
    renderDynamicRulesList,
    renderDynamicOccurrencesSummary,
    populateSettingsForm,
    renderSettingsGoogleStatus,
    handleSyncIcsCoursesToGoogle,
    handleSyncAllToGoogle,
    handleCreateIcsSyncCalendar,
    handleHideDismissedIcsCourse,
    renderSettingsVoiceInbox,
    handleCreateVoiceInbox,
    renderIcsCacheStatus,
    openRestoreCourseConflictModal,
    handleRestoreSingleIcsCourse,
    handleDismissIcsCourse,
    handleRestoreDismissedIcs,
    openPermanentRulesSettings,
    setSettingsDirty,
    handleSaveSettings,
    persistDynamicRules,
    handleAddDynamicRule,
    startEditDynamicRule,
    handleSyncDynamicRules,
    refreshAgenda,
    handleConnectGoogle,
    handleDisconnectGoogle,
    handleImportLocalIcs,
    renderOllamaStatus,
    handleTestOllama,
    renderTasksApiStatus,
    handleTestTasksApi,
    renderUpdateStatus,
    handleCheckForUpdates,
    handleStartUpdateDownload,
    handleApplyUpdate,
  };

  sp.views = sp.views || {};
  sp.views.settings = settingsView;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = settingsView;
  }
})(typeof window !== "undefined" ? window : globalThis);
