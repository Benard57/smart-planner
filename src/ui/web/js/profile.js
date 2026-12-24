/**
 * SmartPlanner — Module Profils dynamiques & Résumé Transports (`window.SmartPlanner.profile`).
 * Charge dynamiquement les profils locaux depuis `%LOCALAPPDATA%\SmartPlanner\profiles\`,
 * gère l'écran d'onboarding neutre (0 profil), le sélecteur de profils existants,
 * la création, le renommage et la suppression de profils dans les Réglages.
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

  let _hooks = {};
  let _selectedOnboardGeo = null;
  let _modalMode = "create"; // "picker" | "create" | "edit"
  let _onboardPickers = null;
  let _unverifiedConfirmArmed = false;

  const placesPickerMod = sp.placesPicker || null;

  function _getOnboardPlacesSnapshot() {
    if (_onboardPickers) {
      return {
        home: _onboardPickers.home.getPlace(),
        work_or_school: _onboardPickers.work_or_school.getPlace(),
        gym: _onboardPickers.gym.getPlace(),
      };
    }
    const norm = placesPickerMod && placesPickerMod.normalizePlaceDraft
      ? placesPickerMod.normalizePlaceDraft
      : (v) => (typeof v === "string" ? { address: v, status: v ? "unverified" : "empty" } : (v || {}));
    const addr = ($("input-onboard-address") && $("input-onboard-address").value.trim()) || "";
    const school = ($("input-onboard-school") && $("input-onboard-school").value.trim()) || "";
    const gym = ($("input-onboard-gym") && $("input-onboard-gym").value.trim()) || "";
    const homeDraft = _selectedOnboardGeo && _selectedOnboardGeo.label === addr
      ? norm({
          address: _selectedOnboardGeo.label,
          city: _selectedOnboardGeo.city || "",
          postcode: _selectedOnboardGeo.postcode || "",
          lat: _selectedOnboardGeo.lat,
          lon: _selectedOnboardGeo.lon,
          status: "verified",
          source: _selectedOnboardGeo.source || "ban",
        })
      : norm(addr);
    return {
      home: homeDraft,
      work_or_school: norm(school),
      gym: norm(gym),
    };
  }

  function _hideOnboardUnverifiedBanner() {
    _unverifiedConfirmArmed = false;
    const banner = $("onboard-unverified-banner");
    if (banner) {
      banner.classList.add("hidden");
      banner.textContent = "";
    }
  }

  function _notifyOnboardPlacesChanged() {
    _hideOnboardUnverifiedBanner();
    const snapshot = _getOnboardPlacesSnapshot();
    if (_hooks.onOnboardPlacesChanged) {
      _hooks.onOnboardPlacesChanged(snapshot);
    }
  }

  function initOnboardingPlacePickers() {
    if (_onboardPickers || !placesPickerMod || typeof placesPickerMod.createPlacePicker !== "function") {
      return _onboardPickers;
    }
    if (!$("input-onboard-address")) return null;

    const getHomeBias = () => {
      if (!_onboardPickers || !_onboardPickers.home) return null;
      const h = _onboardPickers.home.getPlace();
      if (h && h.lat != null && h.lon != null) {
        return { lat: h.lat, lon: h.lon };
      }
      return null;
    };

    _onboardPickers = {
      home: placesPickerMod.createPlacePicker({
        input: "input-onboard-address",
        list: "onboard-address-suggestions",
        status: "onboard-home-status",
        kind: "home",
        onChange: (place) => {
          _selectedOnboardGeo = place && place.lat != null && place.lon != null
            ? { label: place.address, lat: place.lat, lon: place.lon, city: place.city, postcode: place.postcode, source: place.source }
            : null;
          _notifyOnboardPlacesChanged();
        },
      }),
      work_or_school: placesPickerMod.createPlacePicker({
        input: "input-onboard-school",
        list: "onboard-school-suggestions",
        status: "onboard-school-status",
        kind: "work_or_school",
        getBiasCoords: getHomeBias,
        onChange: () => _notifyOnboardPlacesChanged(),
      }),
      gym: placesPickerMod.createPlacePicker({
        input: "input-onboard-gym",
        list: "onboard-gym-suggestions",
        status: "onboard-gym-status",
        kind: "gym",
        getBiasCoords: getHomeBias,
        onChange: () => _notifyOnboardPlacesChanged(),
      }),
    };
    return _onboardPickers;
  }

  function configure(hooks = {}) {
    _hooks = { ..._hooks, ...hooks };
  }

  function getAvailableProfiles(availableProfiles = null) {
    const src = availableProfiles !== null ? availableProfiles : state.availableProfiles;
    return Array.isArray(src) ? src : [];
  }

  /**
   * Calcule le modèle d'affichage pur des règles domicile / trajets / bruit pour la configuration active.
   */
  function computeTransportSummaryViewModel(config, _profileUi) {
    const t = (config && config.transport) || {};
    const c = (config && config.constraints) || {};
    const packActive = Boolean(state.campusPackActive);
    const homeAddr = t.home_address || t.home_city || "Non configurée (Réglages → Transports)";
    const rawStop = String(t.nearest_tram_stop || "").trim();
    const hasDetectedStop = Boolean(rawStop) && !/^arr[êe]t\s+proche$/i.test(rawStop);
    const stopName = hasDetectedStop ? rawStop : "";
    const walkToStop = t.walk_to_tram_minutes ?? 5;
    const rideMin = t.tram_ride_minutes ?? 10;
    const campusWalk = t.campus_walk_minutes ?? 5;
    const commuteMode = t.commute_mode || "transit";
    const isCar = commuteMode === "car" || commuteMode === "drive";
    const isWalk = commuteMode === "walk";
    const isBike = commuteMode === "bike";
    const isDirectMode = isCar || isWalk || isBike;
    const walkByDest = t.walk_minutes_by_destination || {};
    const defaultWalkMin = walkByDest.default ?? c.commute_minutes ?? 15;
    const bikeMin = c.commute_minutes || 12;
    const driveMin =
      typeof state.estimatedDriveMinutes === "number" && state.estimatedDriveMinutes > 0
        ? state.estimatedDriveMinutes
        : (c.commute_minutes || 15);
    const totalDoor = walkToStop + rideMin + campusWalk;
    const shortHome = homeAddr.split(",")[0].trim() || homeAddr;

    let commutePillText;
    if (isWalk) {
      commutePillText = `À pied (${defaultWalkMin} min estimé)`;
    } else if (isBike) {
      commutePillText = `À vélo (${bikeMin} min estimé)`;
    } else if (isCar) {
      commutePillText = `En voiture (${driveMin} min estimé)`;
    } else if (hasDetectedStop) {
      commutePillText = `${totalDoor} min porte-à-porte (${walkToStop}m + ${rideMin}m + ${campusWalk}m)`;
    } else {
      commutePillText = "Arrêt non détecté — renseigne ton arrêt";
    }

    const isWalkOrAuto = commuteMode === "auto" || commuteMode === "walk";
    return {
      homeAddr,
      shortHome,
      stopName,
      hasDetectedStop,
      walkToStop,
      rideMin,
      campusWalk,
      commuteMode,
      isCar,
      isWalk,
      isBike,
      isDirectMode,
      bikeMin,
      driveMin,
      defaultWalkMin,
      totalDoor,
      commutePillText,
      noisyStart: c.noisy_task_start || "09:00",
      noisyEnd: c.noisy_task_end || "20:00",
      isWalkOrAuto,
      showDestModesRow: packActive && commuteMode === "auto",
      showTrainStationMargin: Boolean(t.main_train_route),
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
    const workPlace = state.config && state.config.places && state.config.places.work_or_school;
    const destLabel =
      (workPlace && (workPlace.label || workPlace.address || workPlace.city)) ||
      (state.config && state.config.school_or_workplace) ||
      "École/Travail";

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

    const showTransitRide = !vm.isDirectMode && vm.hasDetectedStop;
    if ($("transit-step-stop")) {
      $("transit-step-stop").classList.toggle("hidden", vm.isDirectMode);
      if (vm.hasDetectedStop) {
        const stopLabel = /^(arr[êe]t|gare|station)\b/i.test(vm.stopName)
          ? vm.stopName
          : `Arrêt ${vm.stopName}`;
        $("transit-step-stop").innerHTML = `${escapeHtml(stopLabel)} <strong>(${escapeHtml(vm.walkToStop)} min à pied)</strong>`;
      } else {
        $("transit-step-stop").innerHTML = `Arrêt non détecté <strong>(renseigne ton arrêt)</strong>`;
      }
    }
    if ($("transit-arrow-stop")) $("transit-arrow-stop").classList.toggle("hidden", !showTransitRide);
    if ($("transit-step-ride")) {
      $("transit-step-ride").classList.toggle("hidden", !showTransitRide);
      $("transit-step-ride").innerHTML = `Transport <strong>(${escapeHtml(vm.rideMin)} min)</strong>`;
    }
    if ($("transit-arrow-ride")) $("transit-arrow-ride").classList.toggle("hidden", vm.isDirectMode);

    if ($("transit-step-campus")) {
      if (vm.isCar) {
        $("transit-step-campus").innerHTML = `${escapeHtml(destLabel)} <strong>(${escapeHtml(vm.driveMin)} min en voiture)</strong>`;
      } else if (vm.isWalk) {
        $("transit-step-campus").innerHTML = `${escapeHtml(destLabel)} <strong>(${escapeHtml(vm.defaultWalkMin)} min à pied)</strong>`;
      } else if (vm.isBike) {
        $("transit-step-campus").innerHTML = `${escapeHtml(destLabel)} <strong>(${escapeHtml(vm.bikeMin)} min à vélo)</strong>`;
      } else if (vm.hasDetectedStop) {
        $("transit-step-campus").innerHTML = `${escapeHtml(destLabel)} <strong>(${escapeHtml(vm.campusWalk)} min)</strong>`;
      } else {
        $("transit-step-campus").textContent = destLabel;
      }
    }

    if ($("field-transport-tram-stop")) {
      $("field-transport-tram-stop").classList.toggle("hidden", vm.isDirectMode);
    }
    if ($("input-transport-tram-stop")) {
      $("input-transport-tram-stop").disabled = vm.isDirectMode;
    }
    if ($("geocode-btn-label") && !($("btn-geocode-address") && $("btn-geocode-address").disabled)) {
      $("geocode-btn-label").textContent = vm.isDirectMode
        ? "Localiser & estimer le trajet"
        : "Localiser & détecter les transports";
    }
    if ($("transit-section-desc")) {
      if (vm.isCar) {
        $("transit-section-desc").textContent =
          "Mode voiture actif : estime directement ton trajet domicile → école/travail sans détection d'arrêts de transport en commun.";
      } else if (vm.isWalk) {
        $("transit-section-desc").textContent =
          "Mode à pied actif : trajet direct domicile → école/travail sans arrêt de transport en commun.";
      } else if (vm.isBike) {
        $("transit-section-desc").textContent =
          "Mode vélo actif : trajet direct domicile → école/travail sans arrêt de transport en commun.";
      } else {
        $("transit-section-desc").textContent =
          "Choisis ton mode de trajet (marche, vélo, voiture ou transports en commun) et détecte les arrêts autour de ton adresse via BAN + OpenStreetMap.";
      }
    }

    if ($("transport-dest-modes-row")) {
      $("transport-dest-modes-row").classList.toggle("hidden", !vm.showDestModesRow);
    }
    if ($("field-train-station-margin")) {
      $("field-train-station-margin").classList.toggle("hidden", !vm.showTrainStationMargin);
    }
  }

  function _applyInitPayloadToState(initData) {
    state.config = initData.config;
    state.estimatedDriveMinutes =
      typeof initData.estimated_drive_minutes === "number" ? initData.estimated_drive_minutes : null;
    state.profileUi = initData.profile_ui || null;
    state.availableProfiles = Array.isArray(initData.available_profiles)
      ? initData.available_profiles
      : state.availableProfiles;
    state.campusPackActive = Boolean(initData.campus_pack_active);
    state.themePresets = initData.theme_presets || state.themePresets;
    state.googleConnected = Boolean(initData.google_connected);
    state.googleEmail = initData.google_email || null;
    state.calendars = initData.calendars || [];

    if (_hooks.populateSettingsForm && state.config) _hooks.populateSettingsForm(state.config);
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
  }

  function renderSettingsProfilesList() {
    const container = $("settings-profiles-list");
    if (!container) return;
    const profiles = getAvailableProfiles();
    const activeId = (state.config && state.config.profile_id) || "";
    if (profiles.length === 0) {
      container.innerHTML = `<p class="hint-text">Aucun profil enregistré pour le moment.</p>`;
      return;
    }
    container.innerHTML = profiles
      .map((p) => {
        const isActive = p.id === activeId;
        return `
          <div class="profile-manager-row ${isActive ? "is-active" : ""}" data-profile-id="${escapeHtml(p.id)}">
            <div class="profile-manager-meta">
              <div class="profile-manager-name">
                <strong>${escapeHtml(p.label || p.id)}</strong>
                ${isActive ? `<span class="pill pill-ai">Actif</span>` : ""}
              </div>
              <div class="hint-text" style="margin: 2px 0 0;">${escapeHtml(p.subtitle || "Profil local")}</div>
            </div>
            <div class="btn-group">
              ${!isActive ? `<button class="btn btn-secondary btn-sm" type="button" data-prof-action="switch" data-prof-id="${escapeHtml(p.id)}">Ouvrir</button>` : ""}
              <button class="btn btn-ghost btn-sm" type="button" data-prof-action="rename" data-prof-id="${escapeHtml(p.id)}" data-prof-label="${escapeHtml(p.label || p.id)}">Renommer</button>
              <button class="btn btn-danger-soft btn-sm" type="button" data-prof-action="delete" data-prof-id="${escapeHtml(p.id)}" data-prof-label="${escapeHtml(p.label || p.id)}">Supprimer</button>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderProfilePickerModal() {
    const pickerPane = $("profile-picker-pane");
    const formEl = $("onboarding-form");
    const grid = $("profile-picker-grid");
    const titleEl = $("profile-launch-title");
    const subEl = $("profile-launch-subtitle");
    const backBtn = $("btn-onboard-back-picker");
    const submitLabel = $("onboarding-btn-label");
    if (!pickerPane || !formEl) return;

    const profiles = getAvailableProfiles();
    const activeId = (state.config && state.config.profile_id) || "";

    if (_modalMode === "picker" && profiles.length > 0) {
      pickerPane.classList.remove("hidden");
      formEl.classList.add("hidden");
      if (titleEl) titleEl.textContent = "Choisir un profil";
      if (subEl) subEl.textContent = "Sélectionne un profil local ou crées-en un nouveau.";
      if (grid) {
        grid.innerHTML = profiles
          .map((p) => {
            const isActive = p.id === activeId;
            return `
              <button
                class="profile-choice-btn ${isActive ? "is-active" : ""}"
                type="button"
                data-pick-profile="${escapeHtml(p.id)}"
                ${state.isSwitchingProfile ? "disabled" : ""}
              >
                <span class="profile-choice-name">${escapeHtml(p.label || p.id)}</span>
                <span class="profile-choice-sub">${escapeHtml(p.subtitle || "Profil local")}</span>
              </button>
            `;
          })
          .join("");
      }
      return;
    }

    pickerPane.classList.add("hidden");
    formEl.classList.remove("hidden");
    if (backBtn) backBtn.classList.toggle("hidden", profiles.length === 0 || _modalMode === "edit");
    if (_modalMode === "edit") {
      if (titleEl) titleEl.textContent = "Modifier mon profil";
      if (subEl) subEl.textContent = "Met à jour tes informations locales (jamais partagées).";
      if (submitLabel) submitLabel.textContent = "Enregistrer le profil";
    } else {
      if (titleEl) titleEl.textContent = profiles.length === 0 ? "Bienvenue sur SmartPlanner" : "Créer un profil";
      if (subEl) subEl.textContent = "Crée un profil local isolé (stocké uniquement sur cet ordinateur).";
      if (submitLabel) submitLabel.textContent = "Créer mon profil";
    }
  }

  function openProfilePickerModal(allowClose = true, mode = null) {
    const bd = $("profile-launch-backdrop");
    if (!bd) return;
    const profiles = getAvailableProfiles();
    if (mode === "create" || mode === "edit" || mode === "picker") {
      _modalMode = mode;
    } else {
      _modalMode = profiles.length > 0 ? "picker" : "create";
    }

    initOnboardingPlacePickers();
    _hideOnboardUnverifiedBanner();

    if (_modalMode === "edit") {
      const cfg = state.config || {};
      const ident = cfg.user_identity || {};
      const t = cfg.transport || {};
      const c = cfg.constraints || {};
      const places = cfg.places || {};
      const homePlace = {
        ...(places.home || {}),
        address: (places.home && places.home.address) || t.home_address || (places.home && places.home.city) || t.home_city || "",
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
      if ($("input-onboard-firstname")) {
        $("input-onboard-firstname").value = cfg.profile_label || ident.first_name || "";
      }
      if (_onboardPickers) {
        _onboardPickers.home.setPlace(homePlace);
        _onboardPickers.work_or_school.setPlace(workPlace);
        _onboardPickers.gym.setPlace(gymPlace);
      } else {
        if ($("input-onboard-address")) $("input-onboard-address").value = homePlace.address;
        if ($("input-onboard-school")) $("input-onboard-school").value = workPlace.address;
        if ($("input-onboard-gym")) $("input-onboard-gym").value = gymPlace.address;
      }
      if ($("sel-onboard-commute-mode")) {
        const m = t.commute_mode === "tram" || t.commute_mode === "auto" ? "transit" : (t.commute_mode || "transit");
        $("sel-onboard-commute-mode").value = m;
      }
      if ($("sel-onboard-sleep-start")) $("sel-onboard-sleep-start").value = c.bedtime_target || c.sleep_start || "23:30";
      if ($("sel-onboard-sleep-end")) $("sel-onboard-sleep-end").value = c.wake_target || c.sleep_end || "08:30";
      if ($("input-onboard-morning-prep")) $("input-onboard-morning-prep").value = String(c.morning_prep_minutes ?? 30);
      _selectedOnboardGeo = homePlace.lat != null && homePlace.lon != null
        ? { label: homePlace.address || "", lat: homePlace.lat, lon: homePlace.lon, city: homePlace.city || "", postcode: homePlace.postcode || "" }
        : null;
    } else if (_modalMode === "create") {
      if ($("input-onboard-firstname")) $("input-onboard-firstname").value = "";
      if (_onboardPickers) {
        _onboardPickers.home.clear(true);
        _onboardPickers.work_or_school.clear(true);
        _onboardPickers.gym.clear(true);
      } else {
        if ($("input-onboard-address")) $("input-onboard-address").value = "";
        if ($("input-onboard-school")) $("input-onboard-school").value = "";
        if ($("input-onboard-gym")) $("input-onboard-gym").value = "";
      }
      if ($("sel-onboard-commute-mode")) $("sel-onboard-commute-mode").value = "transit";
      if ($("sel-onboard-sleep-start")) $("sel-onboard-sleep-start").value = "23:30";
      if ($("sel-onboard-sleep-end")) $("sel-onboard-sleep-end").value = "08:30";
      if ($("input-onboard-morning-prep")) $("input-onboard-morning-prep").value = "30";
      _selectedOnboardGeo = null;
    }

    const closeBtn = $("btn-profile-modal-close");
    if (closeBtn) closeBtn.classList.toggle("hidden", !allowClose);
    renderProfilePickerModal();
    bd.classList.remove("hidden");
    if (_hooks.onOnboardPlacesChanged) {
      _hooks.onOnboardPlacesChanged(_getOnboardPlacesSnapshot());
    }
    if (uiMod && typeof uiMod.syncNumberSteppers === "function") {
      uiMod.syncNumberSteppers(bd);
    }
    if (_modalMode !== "picker" && $("input-onboard-firstname")) {
      $("input-onboard-firstname").focus();
    }
  }

  function setSelectedOnboardGeo(geo) {
    _selectedOnboardGeo = geo || null;
  }

  async function handleCompleteOnboarding(ev) {
    if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
    const firstName = ($("input-onboard-firstname") && $("input-onboard-firstname").value.trim()) || "";
    if (!firstName) {
      showToast("Renseigne un nom pour créer ton profil.", "warn");
      return;
    }

    const placesSnap = _getOnboardPlacesSnapshot();
    const unverifiedEntries = [
      ["home", "Domicile", placesSnap.home],
      ["work_or_school", "École / Travail", placesSnap.work_or_school],
      ["gym", "Salle de sport", placesSnap.gym],
    ].filter(([, , p]) => p && p.status === "unverified");

    if (unverifiedEntries.length > 0 && !_unverifiedConfirmArmed) {
      _unverifiedConfirmArmed = true;
      const names = unverifiedEntries.map(([, label]) => label).join(", ");
      const banner = $("onboard-unverified-banner");
      if (banner) {
        banner.textContent =
          `${unverifiedEntries.length > 1 ? "Lieux non vérifiés" : "Lieu non vérifié"} (${names}) : choisis une proposition dans la liste pour vérifier la localisation, ou clique une seconde fois sur le bouton ci-dessous pour enregistrer en saisie manuelle sans rattachement automatique.`;
        banner.classList.remove("hidden");
        if (typeof banner.scrollIntoView === "function") {
          banner.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
      }
      return;
    }

    // Si l'utilisateur confirme explicitement au 2e clic, bascule les lieux non vérifiés en saisie manuelle claire
    if (unverifiedEntries.length > 0 && _unverifiedConfirmArmed) {
      unverifiedEntries.forEach(([key]) => {
        if (placesSnap[key]) {
          placesSnap[key] = {
            ...placesSnap[key],
            lat: null,
            lon: null,
            status: "manual",
            source: "manual",
          };
          if (_onboardPickers && _onboardPickers[key]) {
            _onboardPickers[key].setPlace(placesSnap[key]);
          }
        }
      });
    }
    _hideOnboardUnverifiedBanner();

    const homePlace = placesSnap.home;
    const workPlace = placesSnap.work_or_school;
    const gymPlace = placesSnap.gym;
    const commuteMode = ($("sel-onboard-commute-mode") && $("sel-onboard-commute-mode").value) || "transit";
    const bedtimeTarget = ($("sel-onboard-sleep-start") && $("sel-onboard-sleep-start").value) || "23:30";
    const wakeTarget = ($("sel-onboard-sleep-end") && $("sel-onboard-sleep-end").value) || "08:30";
    const rawPrep = $("input-onboard-morning-prep") ? parseInt($("input-onboard-morning-prep").value, 10) : 30;
    const morningPrepMinutes = Number.isNaN(rawPrep) ? 30 : Math.max(0, Math.min(180, rawPrep));

    const btn = $("btn-complete-onboarding");
    const spinner = $("onboarding-spinner");
    if (btn) btn.disabled = true;
    if (spinner) spinner.classList.remove("hidden");

    try {
      const payload = {
        name: firstName,
        first_name: firstName,
        address: homePlace.address || "",
        city: homePlace.city || "",
        postcode: homePlace.postcode || "",
        lat: homePlace.lat,
        lon: homePlace.lon,
        school_or_workplace: workPlace.address || workPlace.label || "",
        gym_address: gymPlace.address || gymPlace.label || "",
        places: {
          home: homePlace,
          work_or_school: workPlace,
          gym: gymPlace,
        },
        commute_mode: commuteMode,
        bedtime_target: bedtimeTarget,
        wake_target: wakeTarget,
        morning_prep_minutes: morningPrepMinutes,
        sleep_start: bedtimeTarget,
        sleep_end: wakeTarget,
      };

      if (_modalMode === "create") {
        const initData = await callApi("create_profile", payload);
        resetProfileScopedState(state);
        _applyInitPayloadToState(initData);
        closeProfilePickerModal();
        showToast(`Profil « ${firstName} » créé et activé !`, "success", 3600);
      } else {
        const data = await callApi("complete_onboarding", payload);
        if (data.config) state.config = data.config;
        if (data.profile_ui) state.profileUi = data.profile_ui;
        if (Array.isArray(data.available_profiles)) state.availableProfiles = data.available_profiles;
        if (typeof data.campus_pack_active === "boolean") state.campusPackActive = data.campus_pack_active;
        if (_hooks.populateSettingsForm && state.config) _hooks.populateSettingsForm(state.config);
        if (data.agenda && _hooks.applyAgendaPayload) _hooks.applyAgendaPayload(data.agenda);
        applyProfileUi();
        closeProfilePickerModal();
        showToast(`Profil « ${firstName} » enregistré.`, "success", 3200);
      }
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
    if ($("settings-apple-cal-hint") && ui.apple_calendar_hint) {
      $("settings-apple-cal-hint").textContent = ui.apple_calendar_hint;
    }
    renderTransportSummary();
    renderSettingsProfilesList();
    if (_hooks.renderProactiveAppointments) _hooks.renderProactiveAppointments();
    renderProfilePickerModal();
  }

  async function handleSwitchProfile(profileId) {
    if (state.isSwitchingProfile) return;
    const currentId = (state.config && state.config.profile_id) || "";
    if (profileId === currentId && !($("profile-launch-backdrop") && !$("profile-launch-backdrop").classList.contains("hidden"))) {
      return;
    }
    if (profileId === currentId) {
      closeProfilePickerModal();
      return;
    }
    state.isSwitchingProfile = true;
    renderProfilePickerModal();
    try {
      const initData = await callApi("switch_profile", profileId);
      resetProfileScopedState(state);
      _applyInitPayloadToState(initData);
      closeProfilePickerModal();

      const lbl = (state.config && state.config.profile_label) || (state.profileUi && state.profileUi.profile_label) || profileId;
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

  async function handleRenameProfile(profileId, currentLabel) {
    const newName = typeof window !== "undefined" && typeof window.prompt === "function"
      ? window.prompt("Nouveau nom du profil :", currentLabel || "")
      : null;
    if (!newName || !newName.trim() || newName.trim() === currentLabel) return;
    try {
      const data = await callApi("rename_profile", profileId, newName.trim());
      if (data.config) state.config = data.config;
      if (data.profile_ui) state.profileUi = data.profile_ui;
      if (Array.isArray(data.available_profiles)) state.availableProfiles = data.available_profiles;
      if (_hooks.populateSettingsForm && state.config) _hooks.populateSettingsForm(state.config);
      applyProfileUi();
      showToast(`Profil renommé en « ${newName.trim()} ».`, "success", 2800);
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  async function _executeDeleteProfile(profileId, label) {
    try {
      const data = await callApi("delete_profile", profileId);
      if (data.config) {
        resetProfileScopedState(state);
        _applyInitPayloadToState(data);
        if (data.needs_onboarding) {
          openProfilePickerModal(false, "create");
        }
      } else if (Array.isArray(data.available_profiles)) {
        state.availableProfiles = data.available_profiles;
        renderSettingsProfilesList();
        renderProfilePickerModal();
      }
      const nextLbl = data.switched_to_profile_label
        ? ` · Bascule sur « ${data.switched_to_profile_label} »`
        : "";
      showToast(`Profil « ${label || profileId} » supprimé${nextLbl}.`, "info", 3400);
      return true;
    } catch (err) {
      showToast(err.message, "error", 5500);
      return false;
    }
  }

  async function handleDeleteProfile(profileId, label) {
    const displayLabel = label || profileId;
    const bd = $("quick-modal-backdrop");
    const titleEl = $("quick-modal-title");
    const bodyEl = $("quick-modal-body");

    if (!bd || !titleEl || !bodyEl) {
      const confirmed = typeof window !== "undefined" && typeof window.confirm === "function"
        ? window.confirm(`Supprimer définitivement le profil « ${displayLabel} » et ses données locales ?`)
        : false;
      if (!confirmed) return;
      await _executeDeleteProfile(profileId, displayLabel);
      return;
    }

    const activeId = (state.config && state.config.profile_id) || "";
    const isActive = profileId === activeId;
    const others = getAvailableProfiles().filter((p) => p.id !== profileId);
    let consequenceHtml = "Toutes les données locales de ce profil (tâches, réglages, lieux et cache) seront effacées de cet ordinateur.";
    if (isActive && others.length > 0) {
      const nextLabel = others[0].label || others[0].id;
      consequenceHtml = `Ce profil est actif. Après suppression, tu basculeras automatiquement sur <strong>${escapeHtml(nextLabel)}</strong>.`;
    } else if (isActive) {
      consequenceHtml = "C'est ton seul profil local. Après suppression, l'assistant te permettra de créer un nouveau profil propre.";
    }

    titleEl.textContent = `Supprimer le profil « ${displayLabel} » ?`;
    bodyEl.innerHTML = `
      <p class="card-desc" style="margin-top:0;">${consequenceHtml}</p>
      <div class="quick-modal-actions" style="margin-top:14px;">
        <button class="btn btn-ghost" type="button" id="qm-del-prof-cancel">Annuler</button>
        <button class="btn btn-danger" type="button" id="qm-del-prof-confirm">
          <span class="btn-spinner hidden" id="qm-del-prof-spinner"></span>
          <span>Supprimer définitivement</span>
        </button>
      </div>
    `;
    bd.classList.remove("hidden");

    const cancelBtn = bodyEl.querySelector("#qm-del-prof-cancel");
    const confirmBtn = bodyEl.querySelector("#qm-del-prof-confirm");
    const spinner = bodyEl.querySelector("#qm-del-prof-spinner");
    const closeModal = () => bd.classList.add("hidden");

    if (cancelBtn) cancelBtn.addEventListener("click", closeModal);
    if (confirmBtn) {
      confirmBtn.addEventListener("click", async () => {
        confirmBtn.disabled = true;
        if (cancelBtn) cancelBtn.disabled = true;
        if (spinner) spinner.classList.remove("hidden");
        const ok = await _executeDeleteProfile(profileId, displayLabel);
        if (ok) {
          closeModal();
        } else {
          confirmBtn.disabled = false;
          if (cancelBtn) cancelBtn.disabled = false;
          if (spinner) spinner.classList.add("hidden");
        }
      });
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
    renderSettingsProfilesList,
    applyProfileUi,
    renderProfilePickerModal,
    openProfilePickerModal,
    closeProfilePickerModal,
    initOnboardingPlacePickers,
    setSelectedOnboardGeo,
    handleCompleteOnboarding,
    handleSwitchProfile,
    handleRenameProfile,
    handleDeleteProfile,
    handlePickFlexibleActivity,
  };

  sp.profile = profileModule;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = profileModule;
  }
})(typeof window !== "undefined" ? window : globalThis);
