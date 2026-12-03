/**
 * SmartPlanner — Frontend SPA autonome ("Midnight Slate", pywebview Edge WebView2)
 * Communique avec Python via `window.pywebview.api.*` (Promises asynchrones non-bloquantes).
 */

(() => {
  "use strict";

  const CAMPUS_FIELDS = [
    "Mont Houy",
    "Tertiales",
    "Claudin Le Jeune 1",
    "Claudin Le Jeune 2",
    "Abel de Pujol 1",
    "Carpeaux",
  ];

  const TIME_OPTIONS = {
    sleepStart: ["21:30", "22:00", "22:30", "23:00", "23:30", "00:00", "00:30", "01:00"],
    sleepEnd: ["06:00", "06:30", "07:00", "07:30", "08:00", "08:30", "09:00", "09:30"],
    lunchStart: ["11:30", "11:45", "12:00", "12:15", "12:30", "13:00"],
    lunchEnd: ["12:45", "13:00", "13:15", "13:30", "13:45", "14:00", "14:30"],
    dinnerStart: ["18:30", "19:00", "19:30", "20:00", "20:30"],
    dinnerEnd: ["19:30", "20:00", "20:30", "21:00", "21:30", "22:00"],
    partyWake: ["09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00"],
  };

  const state = {
    activeView: "tasks",
    config: null,
    googleConnected: false,
    googleEmail: null,
    calendars: [],
    agenda: null,
    tasks: [],
    editingTaskId: null,
    proposals: [],
    unscheduledTasks: [],
    partyNotes: [],
    assistantSummary: "",
    isGenerating: false,
    isConfirming: false,
    isSyncing: false,
  };

  let _taskSeq = 1;

  // =========================================================================
  // Helpers DOM & Sécurité XSS
  // =========================================================================

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(message, kind = "info", durationMs = 4200) {
    const container = $("toast-container");
    const toast = document.createElement("div");
    toast.className = `toast ${kind}`;
    toast.textContent = message;
    container.appendChild(toast);

    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transform = "translateY(8px)";
      toast.style.transition = "opacity 160ms ease, transform 160ms ease";
      setTimeout(() => toast.remove(), 180);
    }, durationMs);
  }

  async function callApi(method, ...args) {
    const api = window.pywebview && window.pywebview.api;
    if (!api || typeof api[method] !== "function") {
      throw new Error("Pont Python indisponible.");
    }
    const resp = await api[method](...args);
    if (!resp || resp.ok !== true) {
      throw new Error((resp && resp.error) || "Une erreur inattendue est survenue.");
    }
    return resp.data;
  }

  function fillSelect(selectEl, options, selectedValue) {
    const list = options.includes(selectedValue) ? options : [selectedValue, ...options];
    selectEl.innerHTML = list
      .filter(Boolean)
      .map((val) => `<option value="${escapeHtml(val)}">${escapeHtml(val)}</option>`)
      .join("");
    if (selectedValue) {
      selectEl.value = selectedValue;
    }
  }

  // =========================================================================
  // Navigation fluide entre les 3 vues
  // =========================================================================

  function navigate(viewKey) {
    if (state.activeView === viewKey) return;
    state.activeView = viewKey;

    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewKey);
    });
    document.querySelectorAll(".view").forEach((sec) => {
      sec.classList.toggle("active", sec.id === `view-${viewKey}`);
    });
  }

  // =========================================================================
  // Rendu Sidebar & État global
  // =========================================================================

  function renderSidebarStatus() {
    const dot = $("sidebar-google-dot");
    const title = $("sidebar-google-status");
    const emailEl = $("sidebar-google-email");
    const countEl = $("sidebar-courses-count");

    if (state.googleConnected) {
      dot.className = "status-dot ok";
      title.textContent = "Google connecté";
      emailEl.textContent = state.googleEmail || "Compte synchronisé";
    } else {
      dot.className = "status-dot warn";
      title.textContent = "Google non connecté";
      emailEl.textContent = "Connecter dans Réglages";
    }

    const courseCount = state.agenda ? state.agenda.course_count : 0;
    const personalCount = state.agenda ? state.agenda.personal_count : 0;
    const courseWord = courseCount <= 1 ? "cours chargé" : "cours chargés";
    countEl.textContent =
      personalCount > 0
        ? `${courseCount} ${courseWord} · ${personalCount} perso`
        : `${courseCount} ${courseWord} (7j)`;

    const freeCount = state.agenda ? state.agenda.free_slot_count : 0;
    const slotWord = freeCount <= 1 ? "créneau libre" : "créneaux libres";
    $("tasks-free-slots-badge").textContent = `${freeCount} ${slotWord} (7j)`;
  }

  function applyAgendaPayload(agenda) {
    state.agenda = agenda;
    state.googleConnected = Boolean(agenda.google_connected);
    state.googleEmail = agenda.google_email || null;
    if (Array.isArray(agenda.calendars)) {
      state.calendars = agenda.calendars;
    }
    renderSidebarStatus();
    renderWeekGrid();
    renderSettingsGoogleStatus();
    renderIcsCacheStatus();
    updateConfirmButton();
  }

  // =========================================================================
  // Vue 1 : Tâches & IA
  // =========================================================================

  function addTask(rawText) {
    const cleaned = String(rawText || "").trim();
    if (!cleaned) return;
    state.tasks.push({ id: `t-${_taskSeq++}`, raw_text: cleaned });
    renderTasksList();
  }

  function removeTask(taskId) {
    state.tasks = state.tasks.filter((t) => t.id !== taskId);
    if (state.editingTaskId === taskId) state.editingTaskId = null;
    renderTasksList();
  }

  function startEditTask(taskId) {
    state.editingTaskId = taskId;
    renderTasksList();
    const editEl = document.querySelector(`.task-edit-input[data-id="${taskId}"]`);
    if (editEl) {
      editEl.focus();
      editEl.select();
    }
  }

  function commitEditTask(taskId, newText) {
    const cleaned = String(newText || "").trim();
    if (cleaned) {
      state.tasks = state.tasks.map((t) =>
        t.id === taskId ? { ...t, raw_text: cleaned } : t
      );
    }
    state.editingTaskId = null;
    renderTasksList();
  }

  function renderTasksList() {
    $("tasks-list-title").textContent = `Tâches à planifier (${state.tasks.length})`;
    const container = $("tasks-list-container");
    const parts = [];

    if (state.tasks.length === 0) {
      parts.push(`
        <div class="empty-state">
          Aucune tâche ajoutée pour l'instant.<br />
          Écris tes objectifs ci-dessus ou clique sur un exemple.
        </div>
      `);
    } else {
      state.tasks.forEach((task, idx) => {
        if (state.editingTaskId === task.id) {
          parts.push(`
            <div class="task-item">
              <span class="task-index">${idx + 1}</span>
              <input class="task-edit-input" data-id="${escapeHtml(task.id)}" value="${escapeHtml(task.raw_text)}" />
              <div class="task-actions">
                <button class="btn btn-primary btn-sm" data-action="save-edit" data-id="${escapeHtml(task.id)}" type="button">OK</button>
              </div>
            </div>
          `);
        } else {
          parts.push(`
            <div class="task-item">
              <span class="task-index">${idx + 1}</span>
              <div class="task-text selectable">${escapeHtml(task.raw_text)}</div>
              <div class="task-actions">
                <button class="icon-btn" data-action="edit" data-id="${escapeHtml(task.id)}" type="button">Modifier</button>
                <button class="icon-btn danger" data-action="delete" data-id="${escapeHtml(task.id)}" type="button" title="Supprimer">✕</button>
              </div>
            </div>
          `);
        }
      });
    }

    if (state.unscheduledTasks.length > 0) {
      const lines = state.unscheduledTasks
        .map(
          (u) =>
            `<div class="alert-line">• <strong>${escapeHtml(u.task)}</strong><br/><span>${escapeHtml(u.reason)}</span></div>`
        )
        .join("");
      parts.push(`
        <div class="alert-box danger">
          <div class="alert-title">Tâches non placées (${state.unscheduledTasks.length})</div>
          ${lines}
        </div>
      `);
    }

    if (state.partyNotes.length > 0) {
      const lines = state.partyNotes
        .map((n) => `<div class="alert-line">${escapeHtml(n)}</div>`)
        .join("");
      parts.push(`
        <div class="alert-box party">
          <div class="alert-title">Tampon lendemain de soirée actif</div>
          ${lines}
        </div>
      `);
    }

    container.innerHTML = parts.join("");
  }

  function renderProposalsList() {
    const summaryEl = $("ai-summary-banner");
    if (state.assistantSummary) {
      summaryEl.textContent = state.assistantSummary;
      summaryEl.classList.remove("hidden");
    } else {
      summaryEl.classList.add("hidden");
    }

    const container = $("proposals-list-container");
    if (state.proposals.length === 0) {
      container.innerHTML = `
        <div class="empty-state">
          Les créneaux proposés par l'IA apparaîtront ici.<br /><br />
          Tu pourras vérifier chaque horaire, décocher ce qui ne te convient pas,<br />
          puis tout ajouter en un clic à ton Google Agenda.
        </div>
      `;
      updateConfirmButton();
      return;
    }

    container.innerHTML = state.proposals
      .map((prop) => {
        const checkedAttr = prop.selected ? "checked" : "";
        const uncheckedCls = prop.selected ? "" : "unchecked";
        const warnHtml = prop.warning
          ? `<div class="proposal-warning">Ajustement auto : ${escapeHtml(prop.warning)}</div>`
          : "";
        return `
          <label class="proposal-card ${uncheckedCls}" data-prop-id="${escapeHtml(prop.id)}">
            <input class="proposal-check" type="checkbox" data-prop-id="${escapeHtml(prop.id)}" ${checkedAttr} />
            <div class="proposal-body">
              <div class="proposal-top">
                <span class="proposal-title">${escapeHtml(prop.title)}</span>
                <span class="pill pill-ai">${escapeHtml(prop.duration_label)}</span>
              </div>
              <div class="proposal-time">${escapeHtml(prop.day_label)} · ${escapeHtml(prop.time_range)}</div>
              <div class="proposal-rationale">${escapeHtml(prop.rationale)}</div>
              ${warnHtml}
            </div>
          </label>
        `;
      })
      .join("");

    updateConfirmButton();
  }

  function updateConfirmButton() {
    const btn = $("btn-confirm-proposals");
    const label = $("confirm-btn-label");
    const hint = $("tasks-footer-hint");
    const toggleAllBtn = $("btn-toggle-all-proposals");

    const selectedCount = state.proposals.filter((p) => p.selected).length;
    if (state.proposals.length > 0) {
      toggleAllBtn.textContent =
        selectedCount === state.proposals.length ? "Tout décocher" : "Tout cocher";
    } else {
      toggleAllBtn.textContent = "Tout cocher";
    }

    if (state.isGenerating || state.isConfirming || selectedCount === 0) {
      btn.disabled = true;
      btn.className = "btn btn-cta-muted";
      label.textContent = state.isConfirming
        ? "Ajout à Google Agenda…"
        : "Valider et ajouter à mon Google Agenda";
      if (!state.isConfirming) {
        hint.textContent = "Aucun événement n'est ajouté à Google Calendar avant ta validation.";
      }
      return;
    }

    btn.disabled = false;
    btn.className = "btn btn-cta-active";
    if (!state.googleConnected) {
      label.textContent = `Connecter Google pour ajouter (${selectedCount})`;
      hint.textContent = "Connecte ton compte Google Calendar dans Réglages pour enregistrer ces créneaux.";
    } else {
      label.textContent = `Valider et ajouter à mon Google Agenda (${selectedCount})`;
      hint.textContent = `${selectedCount} créneau(x) prêt(s) à être ajouté(s) dans ton Google Agenda.`;
    }
  }

  async function handleGenerateAi() {
    const inputEl = $("task-input");
    const pending = inputEl.value.trim();
    if (pending) {
      inputEl.value = "";
      addTask(pending);
    }

    if (state.tasks.length === 0) {
      showToast("Ajoute au moins une tâche avant de lancer l'IA.", "warn");
      inputEl.focus();
      return;
    }

    state.isGenerating = true;
    $("btn-generate-ai").disabled = true;
    $("generate-spinner").classList.remove("hidden");
    $("generate-btn-label").textContent = "Planification IA en cours…";
    updateConfirmButton();

    try {
      const data = await callApi("generate_proposal", state.tasks);
      state.proposals = data.proposed_events || [];
      state.unscheduledTasks = data.unscheduled_tasks || [];
      state.partyNotes = data.party_context_notes || [];
      state.assistantSummary = data.assistant_summary || "";

      if (data.agenda) {
        applyAgendaPayload(data.agenda);
      }
      renderTasksList();
      renderProposalsList();

      if (state.proposals.length > 0) {
        showToast(`${state.proposals.length} créneau(x) proposé(s) — vérifie puis valide !`, "success");
      } else if (state.unscheduledTasks.length > 0) {
        showToast("Aucune tâche n'a pu être placée sur les créneaux disponibles.", "warn");
      }
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isGenerating = false;
      $("btn-generate-ai").disabled = false;
      $("generate-spinner").classList.add("hidden");
      $("generate-btn-label").textContent = "Générer mon planning avec l'IA";
      updateConfirmButton();
    }
  }

  async function handleConfirmProposals() {
    if (!state.googleConnected) {
      navigate("settings");
      showToast("Connecte d'abord ton compte Google Calendar.", "warn");
      return;
    }

    const selectedIds = state.proposals.filter((p) => p.selected).map((p) => p.id);
    if (selectedIds.length === 0) return;

    state.isConfirming = true;
    $("confirm-spinner").classList.remove("hidden");
    updateConfirmButton();

    try {
      const data = await callApi("confirm_proposals", selectedIds);
      state.proposals = data.remaining_proposals || [];
      state.assistantSummary = `${data.pushed_count} créneau(x) ajouté(s) avec succès à ton Google Agenda !`;
      if (data.agenda) {
        applyAgendaPayload(data.agenda);
      }
      renderProposalsList();
      showToast(`${data.pushed_count} créneau(x) ajouté(s) à ton Google Agenda !`, "success");
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isConfirming = false;
      $("confirm-spinner").classList.add("hidden");
      updateConfirmButton();
    }
  }

  // =========================================================================
  // Vue 2 : Planning 7 jours (Grille 7 colonnes)
  // =========================================================================

  function renderWeekGrid() {
    const grid = $("week-grid");
    const agenda = state.agenda;
    if (!agenda) {
      grid.innerHTML = "";
      return;
    }

    $("planning-range-label").textContent = agenda.range_label || "";
    $("planning-offline-banner").classList.toggle("hidden", Boolean(agenda.google_connected));

    const showExtra = $("toggle-extra-constraints").checked;
    grid.classList.toggle("show-extra", showExtra);

    grid.innerHTML = (agenda.days || [])
      .map((day) => {
        const todayCls = day.is_today ? "is-today" : "";
        const todayTag = day.is_today ? `<div class="day-col-today-tag">Aujourd'hui</div>` : "";
        const partyBadge = day.party_alert
          ? `<div class="day-micro-badge party" title="${escapeHtml(day.party_alert.message)}">Soirée · ≥ ${escapeHtml(day.party_alert.until)}</div>`
          : "";
        const holidayBadge = day.is_holiday
          ? `<div class="day-micro-badge holiday" title="${escapeHtml(day.holiday_title || "Pause pédagogique")}">Pause péda</div>`
          : "";

        const visibleItems = (day.items || []).filter(
          (item) => showExtra || !item.is_extra_constraint
        );

        let itemsHtml = "";
        if ((day.items || []).length === 0 || visibleItems.length === 0) {
          const emptyItems = (day.items || [])
            .map((item) => renderEventPillHtml(item))
            .join("");
          itemsHtml = `${emptyItems}<div class="day-empty">Libre</div>`;
        } else {
          itemsHtml = (day.items || []).map((item) => renderEventPillHtml(item)).join("");
        }

        return `
          <div class="day-col ${todayCls}">
            <div class="day-col-header">
              <div class="day-col-date">${escapeHtml(day.short_label)}</div>
              ${todayTag}
            </div>
            ${partyBadge}
            ${holidayBadge}
            ${itemsHtml}
          </div>
        `;
      })
      .join("");
  }

  function renderEventPillHtml(item) {
    const extraCls = item.is_extra_constraint ? "extra-constraint" : "";
    const subHtml = item.subtitle
      ? `<div class="event-sub">${escapeHtml(item.subtitle)}</div>`
      : "";
    return `
      <div class="event-pill cat-${escapeHtml(item.category)} ${extraCls}">
        <div class="event-time">${escapeHtml(item.time_label)}</div>
        <div class="event-title">${escapeHtml(item.display_title)}</div>
        ${subHtml}
      </div>
    `;
  }

  // =========================================================================
  // Vue 3 : Réglages
  // =========================================================================

  function buildCampusInputs() {
    const grid = $("campus-commutes-grid");
    grid.innerHTML = CAMPUS_FIELDS.map(
      (campus) => `
        <div class="field">
          <label for="campus-${escapeHtml(campus)}">${escapeHtml(campus)}</label>
          <input
            type="number"
            class="input campus-commute-input"
            id="campus-${escapeHtml(campus)}"
            data-campus="${escapeHtml(campus)}"
            min="0"
            max="180"
            placeholder="Défaut"
          />
        </div>
      `
    ).join("");
  }

  function populateSettingsForm(cfg) {
    if (!cfg) return;
    const c = cfg.constraints;

    $("input-ics-url").value = cfg.ics_url || "";
    fillSelect($("sel-sleep-start"), TIME_OPTIONS.sleepStart, c.sleep_start);
    fillSelect($("sel-sleep-end"), TIME_OPTIONS.sleepEnd, c.sleep_end);
    fillSelect($("sel-lunch-start"), TIME_OPTIONS.lunchStart, c.lunch_start);
    fillSelect($("sel-lunch-end"), TIME_OPTIONS.lunchEnd, c.lunch_end);
    fillSelect($("sel-dinner-start"), TIME_OPTIONS.dinnerStart, c.dinner_start);
    fillSelect($("sel-dinner-end"), TIME_OPTIONS.dinnerEnd, c.dinner_end);
    fillSelect($("sel-party-wake"), TIME_OPTIONS.partyWake, c.party_buffer.next_day_start_time);

    $("input-commute-default").value = c.commute_minutes ?? 30;
    $("toggle-party-enabled").checked = Boolean(c.party_buffer.enabled);
    $("input-party-keywords").value = (c.party_buffer.keywords || []).join(", ");

    const campusMap = c.campus_commute_minutes || {};
    document.querySelectorAll(".campus-commute-input").forEach((inp) => {
      const name = inp.dataset.campus;
      inp.value = campusMap[name] !== undefined ? String(campusMap[name]) : "";
    });

    $("input-gemini-key").value = cfg.gemini_api_key || "";
    $("settings-model-badge").textContent = cfg.gemini_model || "gemini-4-hydrogen";

    renderSettingsGoogleStatus();
    renderIcsCacheStatus();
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
      badge.textContent = "Non connecté";
      connectBtn.classList.remove("hidden");
      disconnectBtn.classList.add("hidden");
    }

    if (!state.googleConnected) {
      subBox.innerHTML = `<span class="hint-text">Connecte ton compte Google pour sélectionner tes sous-calendriers d'emploi du temps Android.</span>`;
      return;
    }

    if (!state.calendars || state.calendars.length === 0) {
      subBox.innerHTML = `<span class="hint-text">Aucun calendrier trouvé — clique sur « Rafraîchir mes sous-calendriers ».</span>`;
      return;
    }

    const selectedIds = new Set(
      (state.config && state.config.google_timetable_calendar_ids) || []
    );
    subBox.innerHTML = state.calendars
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
  }

  function renderIcsCacheStatus() {
    const el = $("settings-ics-cache-status");
    const active = state.agenda ? state.agenda.ics_cache_active : false;
    el.textContent = active
      ? "Copie locale active : timetable.ics (disponible hors-ligne)."
      : "Aucun fichier .ics importé pour le moment.";
  }

  async function handleSaveSettings() {
    const btn = $("btn-save-settings");
    const spinner = $("save-spinner");
    btn.disabled = true;
    spinner.classList.remove("hidden");

    try {
      const campusCommutes = { ...((state.config && state.config.constraints.campus_commute_minutes) || {}) };
      document.querySelectorAll(".campus-commute-input").forEach((inp) => {
        const name = inp.dataset.campus;
        const val = inp.value.trim();
        if (val !== "") {
          campusCommutes[name] = parseInt(val, 10);
        } else {
          delete campusCommutes[name];
        }
      });

      const subcalBoxes = Array.from(document.querySelectorAll(".subcal-checkbox"));
      const timetableIds =
        subcalBoxes.length > 0
          ? subcalBoxes.filter((b) => b.checked).map((b) => b.value)
          : (state.config && state.config.google_timetable_calendar_ids) || [];

      const keywords = $("input-party-keywords")
        .value.split(",")
        .map((s) => s.trim())
        .filter(Boolean);

      const payload = {
        ics_url: $("input-ics-url").value.trim(),
        google_timetable_calendar_ids: timetableIds,
        gemini_api_key: $("input-gemini-key").value.trim(),
        constraints: {
          sleep_start: $("sel-sleep-start").value,
          sleep_end: $("sel-sleep-end").value,
          lunch_start: $("sel-lunch-start").value,
          lunch_end: $("sel-lunch-end").value,
          dinner_start: $("sel-dinner-start").value,
          dinner_end: $("sel-dinner-end").value,
          commute_minutes: parseInt($("input-commute-default").value || "30", 10),
          campus_commute_minutes: campusCommutes,
          party_buffer: {
            enabled: $("toggle-party-enabled").checked,
            next_day_start_time: $("sel-party-wake").value,
            keywords: keywords.length > 0 ? keywords : undefined,
          },
        },
      };

      const data = await callApi("save_settings", payload);
      state.config = data.config;
      if (data.agenda) applyAgendaPayload(data.agenda);
      populateSettingsForm(state.config);
      showToast("Préférences enregistrées avec succès !", "success");
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      btn.disabled = false;
      spinner.classList.add("hidden");
    }
  }

  // =========================================================================
  // Actions réseau (Synchro, OAuth Google, Import .ics, Portail UPHF)
  // =========================================================================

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
      if (agenda.warnings && agenda.warnings.length > 0) {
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

  async function handleRestoreDefaultKey() {
    try {
      const data = await callApi("restore_default_gemini_key");
      $("input-gemini-key").value = data.gemini_api_key || "";
      if (data.gemini_api_key) {
        showToast("Clé API Gemini par défaut restaurée.", "success");
      } else {
        showToast("Aucune clé API par défaut embarquée dans cet environnement.", "warn");
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // =========================================================================
  // Câblage des événements DOM & Initialisation
  // =========================================================================

  function bindEvents() {
    // Sidebar navigation
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => navigate(btn.dataset.view));
    });
    $("sidebar-status-card").addEventListener("click", () => navigate("settings"));
    $("btn-planning-open-settings").addEventListener("click", () => navigate("settings"));
    $("btn-refresh-agenda").addEventListener("click", () => refreshAgenda(false));

    // Vue Tâches & IA
    $("btn-add-task").addEventListener("click", () => {
      const inp = $("task-input");
      addTask(inp.value);
      inp.value = "";
      inp.focus();
    });
    $("task-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        addTask(ev.target.value);
        ev.target.value = "";
      }
    });
    document.querySelectorAll(".chip").forEach((chip) => {
      chip.addEventListener("click", () => addTask(chip.dataset.example));
    });
    $("btn-clear-tasks").addEventListener("click", () => {
      state.tasks = [];
      state.editingTaskId = null;
      renderTasksList();
    });

    // Délégation clics/édition sur la liste des tâches
    $("tasks-list-container").addEventListener("click", (ev) => {
      const btn = ev.target.closest("button[data-action]");
      if (!btn) return;
      const { action, id } = btn.dataset;
      if (action === "delete") removeTask(id);
      if (action === "edit") startEditTask(id);
      if (action === "save-edit") {
        const inp = document.querySelector(`.task-edit-input[data-id="${id}"]`);
        commitEditTask(id, inp ? inp.value : "");
      }
    });
    $("tasks-list-container").addEventListener("keydown", (ev) => {
      if (ev.target.classList.contains("task-edit-input")) {
        if (ev.key === "Enter") {
          commitEditTask(ev.target.dataset.id, ev.target.value);
        } else if (ev.key === "Escape") {
          state.editingTaskId = null;
          renderTasksList();
        }
      }
    });

    $("btn-generate-ai").addEventListener("click", handleGenerateAi);
    $("btn-confirm-proposals").addEventListener("click", handleConfirmProposals);

    // Délégation cases à cocher des propositions IA
    $("proposals-list-container").addEventListener("change", (ev) => {
      if (!ev.target.classList.contains("proposal-check")) return;
      const pid = ev.target.dataset.propId;
      state.proposals = state.proposals.map((p) =>
        p.id === pid ? { ...p, selected: ev.target.checked } : p
      );
      const card = ev.target.closest(".proposal-card");
      if (card) card.classList.toggle("unchecked", !ev.target.checked);
      updateConfirmButton();
    });

    $("btn-toggle-all-proposals").addEventListener("click", () => {
      if (state.proposals.length === 0) return;
      const allChecked = state.proposals.every((p) => p.selected);
      state.proposals = state.proposals.map((p) => ({ ...p, selected: !allChecked }));
      renderProposalsList();
    });

    // Vue Planning 7 jours (toggle pure CSS zéro-latence)
    $("toggle-extra-constraints").addEventListener("change", () => {
      renderWeekGrid();
    });

    // Vue Réglages
    $("btn-connect-google").addEventListener("click", handleConnectGoogle);
    $("btn-disconnect-google").addEventListener("click", handleDisconnectGoogle);
    $("btn-refresh-calendars").addEventListener("click", () => refreshAgenda(false));
    $("btn-import-ics").addEventListener("click", handleImportLocalIcs);
    $("btn-open-uphf").addEventListener("click", () => callApi("open_uphf_portal").catch((e) => showToast(e.message, "error")));
    $("btn-restore-key").addEventListener("click", handleRestoreDefaultKey);
    $("btn-save-settings").addEventListener("click", handleSaveSettings);

    $("btn-toggle-key").addEventListener("click", () => {
      const inp = $("input-gemini-key");
      const hidden = inp.type === "password";
      inp.type = hidden ? "text" : "password";
      $("btn-toggle-key").textContent = hidden ? "Masquer" : "Afficher";
    });
  }

  async function bootstrap() {
    buildCampusInputs();
    bindEvents();
    renderTasksList();
    renderProposalsList();

    try {
      const initData = await callApi("get_initial_state");
      state.config = initData.config;
      state.googleConnected = Boolean(initData.google_connected);
      state.googleEmail = initData.google_email || null;
      state.calendars = initData.calendars || [];
      if (initData.agenda) {
        applyAgendaPayload(initData.agenda);
      }
      populateSettingsForm(state.config);
    } catch (err) {
      showToast(err.message, "error", 6000);
    }
  }

  if (window.pywebview && window.pywebview.api) {
    bootstrap();
  } else {
    window.addEventListener("pywebviewready", bootstrap, { once: true });
  }
})();
