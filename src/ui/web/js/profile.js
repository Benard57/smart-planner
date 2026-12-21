/**
 * SmartPlanner — Module Profils & Résumé Transports (`window.SmartPlanner.profile`).
 * Gère l'isolation UI entre profils (« matteo » et « default » / Chloé), le sélecteur au lancement,
 * les règles de domicile/trajets et les raccourcis d'activités souples (ex. Basic-Fit 70 min + trajets).
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const stateMod = sp.state || {};
  const bridgeMod = sp.bridge || {};
  const fmt = sp.formatters || {};
  const uiMod = sp.components || {};
  const navMod = sp.navigation || {};

  const state = stateMod.state || {};
  const resetProfileScopedState = stateMod.resetProfileScopedState || ((s) => s);
  const callApi = bridgeMod.callApi;
  const escapeHtml = fmt.escapeHtml || ((s) => String(s ?? ""));
  const showToast = uiMod.showToast || (() => {});
  const setGroceriesSubtab = navMod.setGroceriesSubtab || (() => {});

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

  const DEFAULT_PROFILES = [];

  let _hooks = {};

  function configure(hooks = {}) {
    _hooks = { ..._hooks, ...hooks };
  }

  function getAvailableProfiles(availableProfiles = null) {
    const src = availableProfiles !== null ? availableProfiles : state.availableProfiles;
    return Array.isArray(src) && src.length > 0 ? src : DEFAULT_PROFILES;
  }

  /**
   * Calcule le modèle d'affichage pur des règles domicile / trajets / bruit pour un profil donné.
   */
  function computeTransportSummaryViewModel(config, profileUi) {
    const t = (config && config.transport) || {};
    const c = (config && config.constraints) || {};
    const ui = profileUi || {};
    const isMatteo = ui.profile_id === "matteo";
    const homeAddr = t.home_address || "Non configurée (Réglages → Transports)";
    const stopName = t.nearest_tram_stop || "Arrêt proche";
    const walkToStop = t.walk_to_tram_minutes ?? 9;
    const rideMin = t.tram_ride_minutes ?? 9;
    const campusWalk = t.campus_walk_minutes ?? 4;
    const commuteMode = t.commute_mode || "tram";
    const walkByDest = t.walk_minutes_by_destination || {};
    const walkCarpeaux = walkByDest.carpeaux ?? 8;
    const walkClaudin = walkByDest.claudin_lejeune ?? 15;
    const totalDoor = walkToStop + rideMin + campusWalk;
    const shortHome = homeAddr.split(",")[0].trim() || homeAddr;

    let commutePillText;
    if (isMatteo || commuteMode === "auto") {
      commutePillText = `Carpeaux : ${walkCarpeaux} min à pied · Claudin Lejeune : ${walkClaudin} min à pied · Tram ${stopName} à ${walkToStop} min`;
    } else if (commuteMode === "walk") {
      commutePillText = `À pied (${walkCarpeaux} min estimé)`;
    } else if (commuteMode === "bike") {
      commutePillText = `À vélo (${c.commute_minutes || 12} min estimé)`;
    } else if (commuteMode === "car") {
      commutePillText = `En voiture (${c.commute_minutes || 15} min estimé)`;
    } else {
      commutePillText = `${totalDoor} min porte-à-porte (${walkToStop}m + ${rideMin}m + ${campusWalk}m)`;
    }

    const isWalkOrAuto = isMatteo || commuteMode === "auto" || commuteMode === "walk";
    return {
      isMatteo,
      homeAddr,
      shortHome,
      stopName,
      walkToStop,
      rideMin,
      campusWalk,
      commuteMode,
      walkCarpeaux,
      walkClaudin,
      totalDoor,
      commutePillText,
      noisyStart: c.noisy_task_start || "09:00",
      noisyEnd: c.noisy_task_end || "20:00",
      isWalkOrAuto,
      showDestModesRow: commuteMode === "auto",
      showTrainStationMargin: isMatteo,
    };
  }

  /**
   * Sélectionne le meilleur créneau libre pour une activité souple en tenant compte des trajets aller/retour.
   */
  function selectIdealFlexibleSlot(act, freeSlots) {
    if (!act || !Array.isArray(freeSlots) || freeSlots.length === 0) return null;
    const dur = Number(act.duration_minutes || 60);
    const commuteMin = Number(act.commute_minutes || 0);
    const minNeeded = dur + (commuteMin * 2);
    if (minNeeded > dur) {
      const matching = freeSlots.find((s) => Number(s.duration_minutes || 0) >= minNeeded);
      if (matching) return matching;
    }
    return freeSlots[0];
  }

  function renderTransportSummary() {
    const vm = computeTransportSummaryViewModel(state.config, state.profileUi);

    if ($("home-address-pill")) $("home-address-pill").textContent = vm.homeAddr;
    if ($("home-commute-pill")) $("home-commute-pill").textContent = vm.commutePillText;
    if ($("home-noisy-rule-desc")) {
      $("home-noisy-rule-desc").innerHTML =
        `Autorisées entre <strong>${escapeHtml(vm.noisyStart)}</strong> et <strong>${escapeHtml(vm.noisyEnd)}</strong> (aspirateur, bricolage, appels).`;
    }
    if ($("opt-grocery-departure-home")) {
      $("opt-grocery-departure-home").textContent = `Départ : ${vm.shortHome}`;
    }
    if ($("transit-step-home")) $("transit-step-home").textContent = vm.shortHome;
    if ($("transit-step-stop")) {
      $("transit-step-stop").innerHTML = `Arrêt ${escapeHtml(vm.stopName)} <strong>(${escapeHtml(vm.walkToStop)} min à pied)</strong>`;
    }
    if ($("transit-step-ride")) {
      $("transit-step-ride").innerHTML = vm.isWalkOrAuto
        ? `À pied : Carpeaux <strong>(${escapeHtml(vm.walkCarpeaux)} min)</strong> · Claudin Lejeune <strong>(${escapeHtml(vm.walkClaudin)} min)</strong>`
        : `Tram T1 / T2 <strong>(${escapeHtml(vm.rideMin)} min)</strong>`;
    }
    if ($("transit-step-campus")) {
      $("transit-step-campus").innerHTML = vm.isWalkOrAuto
        ? `ou Tram T1 / T2 depuis ${escapeHtml(vm.stopName)} <strong>(${escapeHtml(vm.rideMin)} min)</strong>`
        : `Campus Mont Houy INSA <strong>(${escapeHtml(vm.campusWalk)} min)</strong>`;
    }

    const selClaudin = $("sel-mode-claudin");
    if (selClaudin) {
      const walkOpt = selClaudin.querySelector('option[value="walk"]');
      const tramOpt = selClaudin.querySelector('option[value="tram"]');
      if (walkOpt) walkOpt.textContent = `À pied (${vm.walkClaudin} min)`;
      if (tramOpt) tramOpt.textContent = `En tram depuis ${vm.stopName} (T1 / T2)`;
    }
    const selCarpeaux = $("sel-mode-carpeaux");
    if (selCarpeaux) {
      const walkOpt = selCarpeaux.querySelector('option[value="walk"]');
      const tramOpt = selCarpeaux.querySelector('option[value="tram"]');
      if (walkOpt) walkOpt.textContent = `À pied (${vm.walkCarpeaux} min)`;
      if (tramOpt) tramOpt.textContent = `En tram depuis ${vm.stopName} (T1 / T2)`;
    }
    if ($("transport-dest-modes-row")) {
      $("transport-dest-modes-row").classList.toggle("hidden", !vm.showDestModesRow);
    }
    if ($("field-train-station-margin")) {
      $("field-train-station-margin").classList.toggle("hidden", !vm.showTrainStationMargin);
    }
  }

  function renderProfilePickerModal() {
    // Onboarding universel : plus de sélecteur figé à 2 profils
  }

  let _selectedOnboardGeo = null;

  function openProfilePickerModal(allowClose = true) {
    const bd = $("profile-launch-backdrop");
    if (!bd) return;
    const cfg = state.config || {};
    const ident = cfg.user_identity || {};
    const t = cfg.transport || {};
    if ($("input-onboard-firstname")) {
      $("input-onboard-firstname").value = cfg.profile_label || ident.first_name || "";
    }
    if ($("input-onboard-address")) {
      $("input-onboard-address").value = t.home_address || "";
    }
    if ($("input-onboard-school")) {
      $("input-onboard-school").value = cfg.school_or_workplace || "";
    }
    if ($("sel-onboard-commute-mode")) {
      const mode = t.commute_mode === "tram" || t.commute_mode === "auto" ? "transit" : (t.commute_mode || "transit");
      $("sel-onboard-commute-mode").value = mode;
    }
    if ($("chk-onboard-campus-pack")) {
      $("chk-onboard-campus-pack").checked = t.campus_pack === "insa_hdf_valenciennes";
    }
    _selectedOnboardGeo = t.home_lat != null && t.home_lon != null
      ? { label: t.home_address || "", lat: t.home_lat, lon: t.home_lon, city: t.home_city || "", postcode: t.home_postcode || "" }
      : null;
    const closeBtn = $("btn-profile-modal-close");
    if (closeBtn) closeBtn.classList.toggle("hidden", !allowClose);
    bd.classList.remove("hidden");
  }

  function setSelectedOnboardGeo(geo) {
    _selectedOnboardGeo = geo || null;
  }

  async function handleCompleteOnboarding(ev) {
    if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
    const firstName = ($("input-onboard-firstname") && $("input-onboard-firstname").value.trim()) || "";
    if (!firstName) {
      showToast("Renseigne ton prénom pour créer ton profil.", "warn");
      return;
    }
    const address = ($("input-onboard-address") && $("input-onboard-address").value.trim()) || "";
    const school = ($("input-onboard-school") && $("input-onboard-school").value.trim()) || "";
    const commuteMode = ($("sel-onboard-commute-mode") && $("sel-onboard-commute-mode").value) || "transit";

    const btn = $("btn-complete-onboarding");
    const spinner = $("onboarding-spinner");
    if (btn) btn.disabled = true;
    if (spinner) spinner.classList.remove("hidden");

    try {
      const payload = {
        first_name: firstName,
        address,
        school_or_workplace: school,
        commute_mode: commuteMode,
        enable_campus_pack: Boolean($("chk-onboard-campus-pack") && $("chk-onboard-campus-pack").checked),
      };
      if (_selectedOnboardGeo && _selectedOnboardGeo.label === address) {
        payload.lat = _selectedOnboardGeo.lat;
        payload.lon = _selectedOnboardGeo.lon;
        payload.city = _selectedOnboardGeo.city || "";
        payload.postcode = _selectedOnboardGeo.postcode || "";
      }
      const data = await callApi("complete_onboarding", payload);
      if (data.config) state.config = data.config;
      if (data.profile_ui) state.profileUi = data.profile_ui;
      if (_hooks.populateSettingsForm && state.config) _hooks.populateSettingsForm(state.config);
      if (data.agenda && _hooks.applyAgendaPayload) _hooks.applyAgendaPayload(data.agenda);
      applyProfileUi();
      closeProfilePickerModal();
      showToast(`Bienvenue ${firstName} ! Profil local enregistré.`, "success", 3600);
    } catch (err) {
      showToast(err.message, "error", 5500);
    } finally {
      if (btn) btn.disabled = false;
      if (spinner) spinner.classList.add("hidden");
    }
  }

  function closeProfilePickerModal() {
    const bd = $("profile-launch-backdrop");
    if (bd) bd.classList.add("hidden");
  }

  function applyProfileUi() {
    const ui = state.profileUi;
    if (!ui) return;

    const cfgLabel = (state.config && (state.config.profile_label || (state.config.user_identity && state.config.user_identity.first_name))) || "";
    const displayLabel = cfgLabel || ui.profile_label || "";
    const brandSub = typeof document !== "undefined" ? document.querySelector(".brand-sub") : null;
    if (brandSub) {
      brandSub.textContent = displayLabel
        ? `Assistant planning · ${displayLabel}`
        : "Assistant planning";
    }
    if ($("sidebar-profile-label")) {
      $("sidebar-profile-label").textContent = displayLabel ? `Profil : ${displayLabel}` : "Mon profil";
    }

    const showPermanent = ui.show_permanent_recurring_rules !== false;
    if ($("settings-permanent-rules-block")) {
      $("settings-permanent-rules-block").classList.toggle("hidden", !showPermanent);
    }
    if ($("settings-habits-subblock")) {
      $("settings-habits-subblock").classList.toggle("recurring-subblock-divider", showPermanent);
    }
    if ($("settings-recurring-card-title") && ui.recurring_card_title) {
      $("settings-recurring-card-title").textContent = ui.recurring_card_title;
    }
    if ($("btn-sync-dynamic-rules")) {
      $("btn-sync-dynamic-rules").classList.toggle("hidden", !showPermanent);
    }
    if ($("btn-planning-permanent-rules")) {
      $("btn-planning-permanent-rules").classList.toggle("hidden", !showPermanent);
    }
    if ($("btn-planning-sync-dynamic")) {
      $("btn-planning-sync-dynamic").classList.toggle("hidden", !showPermanent);
    }
    if ($("quick-menu-recurring-item")) {
      $("quick-menu-recurring-item").classList.toggle("hidden", !showPermanent);
    }

    const showDriveTab = ui.show_drive_auto_tab !== false;
    const driveTabBtn = typeof document !== "undefined"
      ? document.querySelector('#groceries-subtabs .subtab-btn[data-groceries-subtab="drive"]')
      : null;
    if (driveTabBtn) {
      driveTabBtn.classList.toggle("hidden", !showDriveTab);
      driveTabBtn.hidden = !showDriveTab;
    }
    if ($("groceries-page-subtitle")) {
      $("groceries-page-subtitle").textContent = showDriveTab
        ? "Tes courses de la semaine, ton panier Drive et tes rendez-vous."
        : "Tes courses de la semaine et tes rendez-vous.";
    }
    if (!showDriveTab && state.groceriesSubtab === "drive") {
      setGroceriesSubtab("list");
    }
    if ($("transit-section-desc") && ui.transit_desc) {
      $("transit-section-desc").textContent = ui.transit_desc;
    }
    if ($("task-input") && ui.task_placeholder) {
      $("task-input").placeholder = ui.task_placeholder;
    }

    const examplesBar = $("task-examples-bar");
    if (examplesBar && Array.isArray(ui.task_examples) && ui.task_examples.length > 0) {
      const chipsHtml = ui.task_examples
        .map((ex) => `<button class="chip" type="button" data-example="${escapeHtml(ex)}">+ ${escapeHtml(ex)}</button>`)
        .join("");
      examplesBar.innerHTML = `<span class="examples-label">Exemples :</span>${chipsHtml}`;
    }

    const flexBar = $("profile-flexible-activities");
    if (flexBar) {
      const acts = Array.isArray(ui.flexible_activities) ? ui.flexible_activities : [];
      if (acts.length === 0) {
        flexBar.innerHTML = "";
        flexBar.classList.add("hidden");
      } else {
        flexBar.innerHTML = `
          <span class="examples-label">Raccourcis souples :</span>
          ${acts
            .map(
              (act) => `
                <button
                  class="chip flexible-activity-chip"
                  type="button"
                  data-flex-id="${escapeHtml(act.id)}"
                  title="${escapeHtml(act.hint || "Placer à la main quand tu veux")}"
                >+ ${escapeHtml(act.label)}</button>
              `
            )
            .join("")}
        `;
        flexBar.classList.remove("hidden");
      }
    }

    const recPreset = ui.recurring_preset || null;
    if ($("btn-settings-quick-louanne") && recPreset && recPreset.button_label) {
      $("btn-settings-quick-louanne").textContent = recPreset.button_label;
    }
    if ($("settings-recurring-desc") && ui.recurring_desc) {
      $("settings-recurring-desc").textContent = ui.recurring_desc;
    }
    if ($("input-dyn-title") && ui.recurring_title_placeholder) {
      $("input-dyn-title").placeholder = ui.recurring_title_placeholder;
    }
    if ($("quick-menu-recurring-sub") && ui.quick_recurring_sub) {
      $("quick-menu-recurring-sub").textContent = ui.quick_recurring_sub;
    }
    if ($("btn-planning-permanent-rules") && ui.planning_permanent_btn_label) {
      $("btn-planning-permanent-rules").textContent = ui.planning_permanent_btn_label;
    }
    if ($("routine-title-input") && ui.routine_placeholder) {
      $("routine-title-input").placeholder = ui.routine_placeholder;
    }
    if ($("settings-routine-title") && ui.routine_placeholder) {
      $("settings-routine-title").placeholder = ui.routine_placeholder;
    }
    if ($("grocery-item-input") && ui.grocery_placeholder) {
      $("grocery-item-input").placeholder = ui.grocery_placeholder;
    }
    if ($("appt-title-input") && ui.appointment_placeholder) {
      $("appt-title-input").placeholder = ui.appointment_placeholder;
    }
    if ($("appt-provider-input") && ui.appointment_provider_placeholder) {
      $("appt-provider-input").placeholder = ui.appointment_provider_placeholder;
    }
    if ($("btn-preset-estheticienne")) {
      $("btn-preset-estheticienne").classList.toggle("hidden", ui.show_estheticienne_preset === false);
    }
    if ($("settings-apple-cal-hint") && ui.apple_calendar_hint) {
      $("settings-apple-cal-hint").textContent = ui.apple_calendar_hint;
    }
    renderTransportSummary();
    if (_hooks.renderProactiveAppointments) _hooks.renderProactiveAppointments();
    renderProfilePickerModal();
  }

  async function handleSwitchProfile(profileId) {
    if (state.isSwitchingProfile) return;
    const currentId = (state.profileUi && state.profileUi.profile_id) || "default";
    if (profileId === currentId) {
      closeProfilePickerModal();
      return;
    }
    state.isSwitchingProfile = true;
    renderProfilePickerModal();
    try {
      const initData = await callApi("switch_profile", profileId);
      resetProfileScopedState(state);

      state.config = initData.config;
      state.profileUi = initData.profile_ui || null;
      state.availableProfiles = initData.available_profiles || state.availableProfiles;
      state.themePresets = initData.theme_presets || state.themePresets;
      state.googleConnected = Boolean(initData.google_connected);
      state.googleEmail = initData.google_email || null;
      state.calendars = initData.calendars || [];

      if (_hooks.populateSettingsForm) _hooks.populateSettingsForm(state.config);
      if (initData.agenda && _hooks.applyAgendaPayload) {
        _hooks.applyAgendaPayload(initData.agenda);
      }
      applyProfileUi();
      if (_hooks.renderTasksList) _hooks.renderTasksList();
      if (_hooks.renderProposalsList) _hooks.renderProposalsList();
      if (_hooks.renderGroceryQuickAdds) _hooks.renderGroceryQuickAdds();
      if (_hooks.renderGroceryPlan) _hooks.renderGroceryPlan();
      if (_hooks.renderRoutinesPanel) _hooks.renderRoutinesPanel();
      if (_hooks.renderOverviewPanel) _hooks.renderOverviewPanel();
      if (_hooks.renderSidebarStatus) _hooks.renderSidebarStatus();
      closeProfilePickerModal();

      const lbl = (state.profileUi && state.profileUi.profile_label) || profileId;
      showToast(`Profil « ${lbl} » chargé (données isolées).`, "success", 3200);

      if (initData.sync_pending) {
        callApi("refresh_agenda", state.weekOffset)
          .then((freshAgenda) => {
            if (freshAgenda) {
              if (_hooks.applyAgendaPayload) _hooks.applyAgendaPayload(freshAgenda);
              if (_hooks.renderSettingsGoogleStatus) _hooks.renderSettingsGoogleStatus();
            }
          })
          .catch(() => {
            if (_hooks.renderSidebarStatus) _hooks.renderSidebarStatus();
          });
      }
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isSwitchingProfile = false;
      renderProfilePickerModal();
    }
  }

  function handlePickFlexibleActivity(flexId) {
    const acts = (state.profileUi && Array.isArray(state.profileUi.flexible_activities))
      ? state.profileUi.flexible_activities
      : [];
    const act = acts.find((a) => a.id === flexId);
    if (!act) return;
    const dur = Number(act.duration_minutes || 60);
    if (_hooks.addTask) {
      _hooks.addTask(act.title, { duration_minutes: dur, description: act.location || "" });
    }
    const created = (state.tasks || []).find((t) => t.raw_text === act.title);
    const freeSlots = _hooks.collectAvailableFreeSlots ? _hooks.collectAvailableFreeSlots(null) : [];
    const idealSlot = selectIdealFlexibleSlot(act, freeSlots);
    if (created && idealSlot && _hooks.openPlaceTaskInGapModal) {
      _hooks.openPlaceTaskInGapModal(created.id, idealSlot.start_iso, idealSlot.end_iso, idealSlot.duration_minutes);
    } else {
      showToast(`« ${act.title} » ajoutée à ta liste — place-la quand tu veux.`, "info", 3200);
    }
  }

  const profileModule = {
    configure,
    getAvailableProfiles,
    computeTransportSummaryViewModel,
    selectIdealFlexibleSlot,
    renderTransportSummary,
    applyProfileUi,
    renderProfilePickerModal,
    openProfilePickerModal,
    closeProfilePickerModal,
    setSelectedOnboardGeo,
    handleCompleteOnboarding,
    handleSwitchProfile,
    handlePickFlexibleActivity,
  };

  sp.profile = profileModule;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = profileModule;
  }
})(typeof window !== "undefined" ? window : globalThis);
