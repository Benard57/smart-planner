/**
 * SmartPlanner — Frontend SPA autonome ("Midnight Slate", pywebview Edge WebView2)
 * Communique avec Python via `window.pywebview.api.*` (Promises asynchrones non-bloquantes).
 */

(() => {
  "use strict";

  const WEEKDAY_NAMES = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"];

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
    activeView: "overview",
    tasksSubtab: "todo",
    groceriesSubtab: "list",
    settingsSubtab: "appearance",
    weekDrawerUserToggled: false,
    profileUi: null,
    availableProfiles: [],
    isSwitchingProfile: false,
    config: null,
    googleConnected: false,
    googleEmail: null,
    lastSyncIso: null,
    calendars: [],
    agenda: null,
    tasks: [],
    ideaNotes: [],
    mobileInbox: [],
    editingTaskId: null,
    proposals: [],
    unscheduledTasks: [],
    partyNotes: [],
    assistantSummary: "",
    fallbackUsed: false,
    fallbackReason: "",
    dynamicRules: [],
    themePresets: {},
    uiTheme: "night-bordeaux",
    themePreset: "night-bordeaux",
    categoryColors: {},
    favoriteStores: [],
    groceryItems: [],
    groceryGroupMode: "aisle",
    groceryPlan: null,
    mealPlan: [],
    mealPreviewItems: [],
    mealPreviewSummary: "",
    isGeneratingMealGroceries: false,
    isSuggestingMeals: false,
    appointmentRequests: [],
    appointmentMatches: [],
    bannerAppointmentMatch: null,
    isSearchingAppointments: false,
    isBookingAppointment: false,
    voiceInboxExists: false,
    voiceInboxTasks: [],
    dismissedInboxIds: new Set(),
    transvillesStatus: null,
    routines: [],
    weekOffset: 0,
    isLoadingWeek: false,
    isGenerating: false,
    isConfirming: false,
    isSyncing: false,
    isSyncingDynamic: false,
    isSyncingIcs: false,
    isOptimizingGroceries: false,
    isCreatingVoiceInbox: false,
    isUpdatingTransvilles: false,
    upcoming14dEvents: [],
    upcomingFreeSlots: [],
    nextFreeSlot: null,
    activeFreeSlotTarget: null,
    proactiveAppointments: [],
    recurringGroceries: [],
    driveReminder: null,
    isLaunchingDrive: false,
    editingDynamicRuleId: null,
    settingsDirty: false,
    isPopulatingSettings: false,
    isSavingSettings: false,
    settingsSaveQueued: false,
  };

  let _taskSeq = 1;
  let _grocerySeq = 1;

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

  function showToast(message, kind = "info", durationMs = 4200, actionOpt = null) {
    const container = $("toast-container");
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
  // Navigation fluide entre les 5 vues + sous-onglets
  // =========================================================================

  const SUBTAB_STORAGE = {
    tasks: "sp_subtab_tasks",
    groceries: "sp_subtab_groceries",
    settings: "sp_subtab_settings",
  };

  function saveSubtabSession(group, key) {
    try {
      sessionStorage.setItem(SUBTAB_STORAGE[group], key);
    } catch {
      // Ignore storage errors
    }
  }

  function restoreSubtabSession(group, fallback) {
    try {
      return sessionStorage.getItem(SUBTAB_STORAGE[group]) || fallback;
    } catch {
      return fallback;
    }
  }

  function applyExclusivePaneState(paneEl, isActive) {
    if (!paneEl) return;
    paneEl.classList.toggle("active", isActive);
    paneEl.hidden = !isActive;
    paneEl.style.display = isActive ? "flex" : "none";
  }

  function setTasksSubtab(tabKey) {
    const key = tabKey === "ideas" ? "ideas" : "todo";
    state.tasksSubtab = key;
    saveSubtabSession("tasks", key);
    document.querySelectorAll("#tasks-subtabs .subtab-btn").forEach((b) => {
      const active = b.dataset.tasksSubtab === key;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    applyExclusivePaneState($("tasks-pane-todo"), key === "todo");
    applyExclusivePaneState($("tasks-pane-ideas"), key === "ideas");
  }

  function setGroceriesSubtab(tabKey) {
    const showDriveTab = !(state.profileUi && state.profileUi.show_drive_auto_tab === false);
    const valid = showDriveTab
      ? { list: 1, drive: 1, appointments: 1 }
      : { list: 1, appointments: 1 };
    const key = valid[tabKey] ? tabKey : "list";
    state.groceriesSubtab = key;
    saveSubtabSession("groceries", key);
    document.querySelectorAll("#groceries-subtabs .subtab-btn").forEach((b) => {
      const active = b.dataset.groceriesSubtab === key;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    applyExclusivePaneState($("groceries-pane-list"), key === "list");
    applyExclusivePaneState($("groceries-pane-drive"), showDriveTab && key === "drive");
    applyExclusivePaneState($("view-appointments"), key === "appointments");
  }

  function setSettingsSubtab(tabKey) {
    const valid = { appearance: 1, agenda: 1, daily: 1, transport: 1, ai: 1 };
    const key = valid[tabKey] ? tabKey : "appearance";
    state.settingsSubtab = key;
    saveSubtabSession("settings", key);
    document.querySelectorAll("#settings-subtabs .subtab-btn").forEach((b) => {
      const active = b.dataset.settingsSubtab === key;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    const panes = {
      appearance: $("settings-pane-appearance"),
      agenda: $("settings-pane-agenda"),
      daily: $("settings-pane-daily"),
      transport: $("settings-pane-transport"),
      ai: $("settings-pane-ai"),
    };
    Object.keys(panes).forEach((k) => {
      applyExclusivePaneState(panes[k], k === key);
    });
    const scroller = document.querySelector("#view-settings .settings-scroll");
    if (scroller) scroller.scrollTop = 0;
  }

  function setWeekDrawerOpen(open, userAction = false) {
    if (userAction) state.weekDrawerUserToggled = true;
    const drawer = $("planning-side-drawer");
    const btn = $("btn-toggle-week-drawer");
    if (drawer) drawer.classList.toggle("hidden", !open);
    if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
  }

  function navigate(viewKey, subtab = null) {
    let targetView = viewKey;
    let targetSubtab = subtab;
    if (targetView === "appointments") {
      targetView = "groceries";
      targetSubtab = "appointments";
    }
    if (state.activeView !== targetView) {
      state.activeView = targetView;
      document.querySelectorAll(".nav-item").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.view === targetView);
      });
      document.querySelectorAll(".view").forEach((sec) => {
        sec.classList.toggle("active", sec.id === `view-${targetView}`);
      });
    }
    if (targetView === "tasks" && targetSubtab) {
      setTasksSubtab(targetSubtab);
    } else if (targetView === "groceries" && targetSubtab) {
      setGroceriesSubtab(targetSubtab);
    } else if (targetView === "settings" && targetSubtab) {
      setSettingsSubtab(targetSubtab);
    }
  }

  // =========================================================================
  // Rendu Sidebar & État global
  // =========================================================================

  const SHORT_WD_LOWER = ["dim.", "lun.", "mar.", "mer.", "jeu.", "ven.", "sam."];

  function formatDurationCompact(minutes) {
    const mins = Math.max(0, Math.round(Number(minutes || 0)));
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    if (h && m) return `${h}h${String(m).padStart(2, "0")}`;
    if (h) return `${h}h`;
    return `${m} min`;
  }

  function formatShortDayNumber(isoStr) {
    const raw = String(isoStr || "").trim().slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw;
    const [yy, mm, dd] = raw.split("-").map((n) => parseInt(n, 10));
    const d = new Date(yy, mm - 1, dd);
    if (Number.isNaN(d.getTime())) return raw;
    return `${SHORT_WD_LOWER[d.getDay()]} ${dd}`;
  }

  function formatSlotTimeRange(slot) {
    if (!slot) return "";
    const startStr = slot.start_iso ? String(slot.start_iso).slice(11, 16) : "";
    const endStr = slot.end_iso ? String(slot.end_iso).slice(11, 16) : "";
    if (startStr && endStr) return `${startStr}–${endStr}`;
    return String(slot.time_label || "").replace(/\s*[-–]\s*/g, "–");
  }

  function renderOverviewSyncBadge() {
    const badge = $("overview-summary-badge");
    if (!badge) return;
    if (state.googleConnected) {
      badge.textContent = "Synchronisé";
      const refIso = state.lastSyncIso || (state.agenda && state.agenda.now_iso) || "";
      let timeTip = "";
      if (refIso) {
        const dt = new Date(refIso);
        if (!Number.isNaN(dt.getTime())) {
          timeTip = `${String(dt.getHours()).padStart(2, "0")}:${String(dt.getMinutes()).padStart(2, "0")}`;
        }
      }
      badge.title = timeTip
        ? `Dernière synchronisation à ${timeTip}`
        : "Synchronisé avec Google Agenda";
    } else {
      badge.textContent = "Mode local";
      badge.title = "Mode local — Google Agenda non connecté";
    }
  }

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
    renderOverviewSyncBadge();
  }

  function syncVoiceInboxIntoTasks() {
    const incoming = state.voiceInboxTasks || [];
    let addedCount = 0;
    for (const item of incoming) {
      const eid = item && item.event_id ? String(item.event_id) : "";
      const raw = item && item.raw_text ? String(item.raw_text).trim() : "";
      if (!eid || !raw) continue;
      if (state.dismissedInboxIds.has(eid)) continue;
      if (state.tasks.some((t) => t.inbox_event_id === eid)) continue;
      state.tasks.push({
        id: `t-${_taskSeq++}`,
        raw_text: raw,
        inbox_event_id: eid,
      });
      addedCount += 1;
    }
    if (addedCount > 0) {
      renderTasksList();
      showToast(
        `${addedCount} tâche(s) vocale(s) importée(s) depuis SmartPlanner Inbox !`,
        "info"
      );
    }
  }

  function applyAgendaPayload(agenda) {
    state.agenda = agenda;
    state.googleConnected = Boolean(agenda.google_connected);
    state.googleEmail = agenda.google_email || null;
    state.lastSyncIso = state.googleConnected
      ? (agenda.last_sync_iso || agenda.now_iso || new Date().toISOString())
      : null;
    state.voiceInboxExists = Boolean(agenda.voice_inbox_exists);
    state.voiceInboxTasks = Array.isArray(agenda.voice_inbox_tasks)
      ? agenda.voice_inbox_tasks
      : [];
    if (agenda.transvilles_status) {
      state.transvillesStatus = agenda.transvilles_status;
    }
    if (Array.isArray(agenda.routines)) {
      state.routines = agenda.routines;
    }
    if (typeof agenda.week_offset === "number") {
      state.weekOffset = agenda.week_offset;
    }
    if (Array.isArray(agenda.calendars)) {
      state.calendars = agenda.calendars;
    }
    state.upcoming14dEvents = Array.isArray(agenda.upcoming_14d_events)
      ? agenda.upcoming_14d_events
      : [];
    state.upcomingFreeSlots = Array.isArray(agenda.upcoming_free_slots)
      ? agenda.upcoming_free_slots
      : [];
    state.nextFreeSlot = agenda.next_free_slot || null;
    state.proactiveAppointments = Array.isArray(agenda.proactive_appointment_proposals)
      ? agenda.proactive_appointment_proposals
      : [];
    if (agenda.drive_reminder) {
      state.driveReminder = agenda.drive_reminder;
    }
    if (Array.isArray(agenda.todo_tasks) && agenda.todo_tasks.length > 0 && state.tasks.length === 0) {
      state.tasks = agenda.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
      renderTasksList();
    }
    if (Array.isArray(agenda.idea_notes)) {
      state.ideaNotes = agenda.idea_notes;
    }
    if (Array.isArray(agenda.grocery_items) && agenda.grocery_items.length > 0 && state.groceryItems.length === 0) {
      state.groceryItems = agenda.grocery_items.map((g) => ({ ...g }));
      renderGroceryList();
    }
    if (Array.isArray(agenda.mobile_inbox)) {
      state.mobileInbox = agenda.mobile_inbox;
    }
    syncVoiceInboxIntoTasks();
    renderSidebarStatus();
    renderWeekGrid();
    renderOverviewPanel();
    renderTasksFreeSlots();
    renderIdeasBoard();
    renderProactiveAppointments();
    renderDriveReminder();
    renderRoutinesPanel();
    if (!state.weekDrawerUserToggled) {
      setWeekDrawerOpen(false, false);
    }
    renderSettingsGoogleStatus();
    renderSettingsVoiceInbox();
    renderTransvillesStatus();
    renderIcsCacheStatus();
    renderDynamicOccurrencesSummary();
    updateConfirmButton();
    renderApprovalsCard();
  }

  // =========================================================================
  // Vue 1 : Tâches & IA
  // =========================================================================

  const FULL_WEEKDAY_NAMES = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"];
  let _generationToken = 0;

  function readTaskOptionsFromForm() {
    const durVal = $("task-duration-input") ? parseInt($("task-duration-input").value, 10) : NaN;
    const maxVal = $("task-max-session") ? parseInt($("task-max-session").value, 10) : NaN;
    const loadVal = $("task-cognitive-load") ? $("task-cognitive-load").value : "medium";
    const bufVal = $("task-buffer-next") ? parseInt($("task-buffer-next").value, 10) : 0;
    const avoidAfter = $("task-avoid-after-courses") ? $("task-avoid-after-courses").checked : false;
    const freeOnly = $("task-free-days-only") ? $("task-free-days-only").checked : false;
    const requiresHome = $("task-requires-home") ? $("task-requires-home").checked : false;
    const activeWdPill = document.querySelector("#task-weekday-pills .dur-pill.active");
    const rawWd = activeWdPill ? activeWdPill.dataset.wd : "";
    const parsedWd = rawWd !== "" && rawWd !== undefined ? parseInt(rawWd, 10) : NaN;
    const descVal = $("task-description-input") ? $("task-description-input").value.trim() : "";
    const impVal = $("task-importance-select") ? $("task-importance-select").value : "normal";
    const dueVal = $("task-due-date-input") ? $("task-due-date-input").value.trim() : "";
    return {
      description: descVal,
      importance: impVal || "normal",
      due_date: dueVal || null,
      duration_minutes: Number.isFinite(durVal) && durVal >= 5 ? durVal : null,
      max_session_minutes: Number.isFinite(maxVal) && maxVal >= 15 ? maxVal : null,
      cognitive_load: loadVal || "medium",
      avoid_after_courses: Boolean(avoidAfter),
      free_days_only: Boolean(freeOnly),
      requires_home: Boolean(requiresHome),
      buffer_before_next_event_min: Number.isFinite(bufVal) && bufVal > 0 ? bufVal : 0,
      preferred_weekday: Number.isFinite(parsedWd) && parsedWd >= 0 && parsedWd <= 6 ? parsedWd : null,
    };
  }

  async function persistTodoTasks() {
    try {
      await callApi("save_todo_tasks", state.tasks);
    } catch (_err) {
      // Sauvegarde silencieuse non bloquante
    }
  }

  function isFixedEventTitle(rawText) {
    const txt = String(rawText || "").trim();
    if (!txt) return false;
    // Plage horaire explicite ("13h30-17h", "14:00 - 16:30", "de 17h à 18h30")
    if (/\b(?:de\s+)?\d{1,2}\s*[h:]\s*(?:\d{2})?\s*(?:-|–|—|[àa])\s*\d{1,2}\s*[h:]\s*(?:\d{2})?\b/i.test(txt)) {
      return true;
    }
    // Jour ou date + heure explicite ("jeudi à 18h45", "demain 14h", "15/12 à 10h30")
    const hasDay = /\b(?:aujourd'?hui|demain|apr[eè]s-demain|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|\d{1,2}\/\d{1,2})\b/i.test(txt);
    const hasDeadlinePrep = /\b(?:avant|d'ici|pour|au\s+plus\s+tard)\s+(?:le\s+)?(?:aujourd'?hui|demain|apr[eè]s-demain|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|\d{1,2}\/\d{1,2})\b/i.test(txt);
    const hasClock = /\b[àa]\s*\d{1,2}\s*[h:]\s*(?:\d{2})?\b/i.test(txt) || /\b(?:[7-9]|1\d|2[0-3])\s*[h:]\s*(?:\d{2})?\b/i.test(txt);
    return hasDay && hasClock && !hasDeadlinePrep;
  }

  function addTask(rawText, explicitOptions = null) {
    const cleaned = String(rawText || "").trim();
    if (!cleaned) return;
    const opts = explicitOptions || readTaskOptionsFromForm();

    // Si la saisie contient un jour + heure ou une plage ("valrob 13h30-17h", "jeudi à 18h45") -> créer un ÉVÉNEMENT direct
    if (isFixedEventTitle(cleaned)) {
      callApi("create_task_or_fixed_event", {
        raw_text: cleaned,
        description: opts.description || "",
        importance: opts.importance || "normal",
        due_date: opts.due_date || null,
        duration_minutes: opts.duration_minutes ?? null,
      })
        .then((data) => {
          if (Array.isArray(data.todo_tasks)) {
            state.tasks = data.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
          }
          if (data.agenda) applyAgendaPayload(data.agenda);
          renderTasksList();
          renderOverviewPanel();
          if (data.created_as === "event") {
            showToast(data.message || `Événement « ${cleaned} » ajouté au planning.`, "success", 4800);
          }
        })
        .catch((err) => showToast(err.message, "error", 5000));
      if (!explicitOptions) {
        if ($("task-description-input")) $("task-description-input").value = "";
        if ($("task-due-date-input")) $("task-due-date-input").value = "";
        syncTaskDeadlinePill();
      }
      return;
    }

    state.tasks.push({
      id: `t-${_taskSeq++}`,
      raw_text: cleaned,
      description: opts.description || "",
      importance: opts.importance || "normal",
      due_date: opts.due_date || null,
      completed: false,
      status: "pending",
      duration_minutes: opts.duration_minutes ?? null,
      remaining_minutes: null,
      max_session_minutes: opts.max_session_minutes ?? null,
      cognitive_load: opts.cognitive_load || "medium",
      avoid_after_courses: Boolean(opts.avoid_after_courses),
      free_days_only: Boolean(opts.free_days_only),
      requires_home: Boolean(opts.requires_home),
      buffer_before_next_event_min: opts.buffer_before_next_event_min || 0,
      preferred_weekday: opts.preferred_weekday ?? null,
    });
    if (!explicitOptions) {
      if ($("task-description-input")) $("task-description-input").value = "";
      if ($("task-due-date-input")) $("task-due-date-input").value = "";
      syncTaskDeadlinePill();
    }
    renderTasksList();
    renderOverviewPanel();
    persistTodoTasks();
  }

  // =========================================================================
  // Pastille Deadline explicite (« Pour le… ») & badges d'urgence colorés
  // =========================================================================

  function getNowDateRef() {
    return state.agenda && state.agenda.now_iso ? new Date(state.agenda.now_iso) : new Date();
  }

  function toLocalIsoDate(d) {
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function computeDeadlinePresetIso(preset, baseNow = null) {
    const now = baseNow ? new Date(baseNow.getTime()) : getNowDateRef();
    const d = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    if (preset === "today") return toLocalIsoDate(d);
    if (preset === "tomorrow") {
      d.setDate(d.getDate() + 1);
      return toLocalIsoDate(d);
    }
    if (preset === "weekend") {
      const dow = d.getDay(); // 0=Dim, 6=Sam
      const delta = dow === 6 ? 0 : (dow === 0 ? 0 : 6 - dow);
      d.setDate(d.getDate() + delta);
      return toLocalIsoDate(d);
    }
    return "";
  }

  function getDeadlineUrgencyInfo(dueDateStr, baseNow = null) {
    if (!dueDateStr) return null;
    const raw = String(dueDateStr).trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) {
      return { cls: "deadline-later", label: `Pour le ${raw}` };
    }
    const now = baseNow || getNowDateRef();
    const todayMid = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const [yy, mm, dd] = raw.split("-").map((n) => parseInt(n, 10));
    const dueMid = new Date(yy, mm - 1, dd);
    const dueEnd = new Date(yy, mm - 1, dd, 23, 59, 59);
    const diffDays = Math.round((dueMid.getTime() - todayMid.getTime()) / (1000 * 60 * 60 * 24));
    const diffHours = (dueEnd.getTime() - now.getTime()) / (1000 * 60 * 60);
    const shortFr = `${String(dd).padStart(2, "0")}/${String(mm).padStart(2, "0")}`;

    if (diffDays < 0) {
      return { cls: "deadline-urgent", label: `En retard (${shortFr})` };
    }
    if (diffHours <= 24 || diffDays === 0) {
      return { cls: "deadline-urgent", label: "Pour aujourd'hui" };
    }
    if (diffDays < 3) {
      const lbl = diffDays === 1 ? "Pour demain" : `Dans ${diffDays} j (${shortFr})`;
      return { cls: "deadline-soon", label: lbl };
    }
    return { cls: "deadline-later", label: `Pour le ${shortFr}` };
  }

  function renderDeadlineBadgeHtml(dueDateStr, baseNow = null) {
    const info = getDeadlineUrgencyInfo(dueDateStr, baseNow);
    if (!info) return "";
    const raw = String(dueDateStr || "").trim();
    let chipLabel = info.label;
    if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) {
      const shortDay = formatShortDayNumber(raw);
      const now = baseNow || getNowDateRef();
      const todayMid = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      const [yy, mm, dd] = raw.split("-").map((n) => parseInt(n, 10));
      const dueMid = new Date(yy, mm - 1, dd);
      const diffDays = Math.round((dueMid.getTime() - todayMid.getTime()) / (1000 * 60 * 60 * 24));
      chipLabel = diffDays < 0 ? `en retard (${shortDay})` : `avant ${shortDay}`;
    } else if (raw) {
      chipLabel = `avant ${raw}`;
    }
    return `<span class="deadline-badge ${info.cls}">${escapeHtml(chipLabel)}</span>`;
  }

  function syncDeadlinePillElement(inputEl, labelEl, clearEl, pillBtnEl) {
    if (!inputEl || !labelEl || !pillBtnEl) return;
    const val = (inputEl.value || "").trim();
    if (!val) {
      labelEl.textContent = "Pour le…";
      pillBtnEl.classList.remove("has-date");
      if (clearEl) clearEl.classList.add("hidden");
      return;
    }
    const info = getDeadlineUrgencyInfo(val);
    labelEl.textContent = info ? info.label : `Pour le ${val}`;
    pillBtnEl.classList.add("has-date");
    if (clearEl) clearEl.classList.remove("hidden");
  }

  function syncTaskDeadlinePill() {
    syncDeadlinePillElement(
      $("task-due-date-input"),
      $("task-deadline-pill-label"),
      $("btn-task-deadline-clear"),
      $("btn-task-deadline-pill")
    );
  }

  function removeTask(taskId) {
    const target = state.tasks.find((t) => t.id === taskId);
    if (target && target.inbox_event_id) {
      state.dismissedInboxIds.add(target.inbox_event_id);
    }
    state.tasks = state.tasks.filter((t) => t.id !== taskId);
    if (state.editingTaskId === taskId) state.editingTaskId = null;
    renderTasksList();
    renderOverviewPanel();
    persistTodoTasks();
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

  function commitEditTask(taskId, newText, newDesc = null) {
    const cleaned = String(newText || "").trim();
    if (cleaned) {
      state.tasks = state.tasks.map((t) =>
        t.id === taskId
          ? {
              ...t,
              raw_text: cleaned,
              description: newDesc !== null ? String(newDesc).trim() : (t.description || ""),
            }
          : t
      );
    }
    state.editingTaskId = null;
    renderTasksList();
    renderOverviewPanel();
    persistTodoTasks();
  }

  function renderTasksList() {
    $("tasks-list-title").textContent = `Tâches à planifier (${state.tasks.length})`;
    const container = $("tasks-list-container");
    const parts = [];

    if (state.tasks.length === 0) {
      parts.push(`
        <div class="empty-state">
          <p>Aucune tâche à planifier pour le moment.</p>
          <button class="btn btn-secondary btn-sm" type="button" data-empty-focus="task-input">+ Ajouter une tâche</button>
        </div>
      `);
    } else {
      state.tasks.forEach((task, idx) => {
        if (state.editingTaskId === task.id) {
          parts.push(`
            <div class="task-item">
              <span class="task-index">${idx + 1}</span>
              <div style="flex:1; display:flex; flex-direction:column; gap:5px;">
                <input class="task-edit-input" data-id="${escapeHtml(task.id)}" value="${escapeHtml(task.raw_text)}" />
                <input class="input input-compact task-edit-desc-input" data-id="${escapeHtml(task.id)}" placeholder="Description / contraintes de placement..." value="${escapeHtml(task.description || "")}" />
              </div>
              <div class="task-actions">
                <button class="btn btn-secondary btn-sm" data-action="save-edit" data-id="${escapeHtml(task.id)}" type="button">OK</button>
              </div>
            </div>
          `);
        } else {
          const voiceTag = task.inbox_event_id
            ? `<span class="task-voice-badge">Vocal Android</span>`
            : "";
          const metaBadges = [];
          if (task.remaining_minutes && Number(task.remaining_minutes) > 0 && task.duration_minutes && Number(task.remaining_minutes) < Number(task.duration_minutes)) {
            metaBadges.push(`<span class="task-meta-badge">${escapeHtml(formatDurationCompact(task.remaining_minutes))} rest.</span>`);
          } else if (task.duration_minutes && Number(task.duration_minutes) > 0) {
            metaBadges.push(`<span class="task-meta-badge">${escapeHtml(formatDurationCompact(task.duration_minutes))}</span>`);
          }
          if (task.due_date) {
            metaBadges.push(renderDeadlineBadgeHtml(task.due_date));
          }
          const descHtml = task.description
            ? `<div class="task-desc-sub">${escapeHtml(task.description)}</div>`
            : "";
          const badgesHtml = metaBadges.length
            ? `<div class="task-meta-badges">${metaBadges.join("")}</div>`
            : "";
          parts.push(`
            <div class="task-item">
              <span class="task-index">${idx + 1}</span>
              <div class="task-text selectable">
                <div>${escapeHtml(task.raw_text)}${voiceTag}</div>
                ${descHtml}
                ${badgesHtml}
              </div>
              <div class="task-actions">
                <button class="btn btn-ghost btn-sm task-edit-btn" data-action="edit" data-id="${escapeHtml(task.id)}" type="button">Modifier</button>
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
    updateTaskActionButtons();
  }

  function renderProposalsList() {
    const summaryEl = $("ai-summary-banner");
    if (state.fallbackUsed && state.fallbackReason) {
      summaryEl.innerHTML = `
        <div class="fallback-banner-row">
          <div>
            <strong>Mode local activé</strong> — ${escapeHtml(state.fallbackReason)}${state.assistantSummary ? `<div class="hint-text">${escapeHtml(state.assistantSummary)}</div>` : ""}
          </div>
          <button class="btn btn-secondary btn-sm" type="button" data-action="retry-ai">Réessayer</button>
        </div>
      `;
      summaryEl.classList.remove("hidden");
    } else if (state.assistantSummary) {
      summaryEl.textContent = state.assistantSummary;
      summaryEl.classList.remove("hidden");
    } else {
      summaryEl.classList.add("hidden");
    }

    const container = $("proposals-list-container");
    if (state.proposals.length === 0) {
      container.innerHTML = `
        <div class="empty-state">
          <p>Aucun créneau IA généré pour l'instant.</p>
          <button class="btn btn-secondary btn-sm" type="button" data-empty-click="btn-generate-ai">Planifier mes tâches</button>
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
        const startDatePart = prop.start_iso ? String(prop.start_iso).slice(0, 10) : "";
        const startTimePart = prop.start_iso ? String(prop.start_iso).slice(11, 16) : "";
        const isEditingTime = state.editingProposalId === prop.id;
        const editBarHtml = isEditingTime
          ? `
              <div class="proposal-time-editor" data-prop-id="${escapeHtml(prop.id)}">
                <input type="date" class="input input-compact prop-edit-date" value="${escapeHtml(startDatePart)}" aria-label="Date" />
                <input type="time" class="input input-compact prop-edit-time" value="${escapeHtml(startTimePart)}" step="300" aria-label="Heure de début" />
                <button class="btn btn-secondary btn-sm" type="button" data-action="save-proposal-time" data-prop-id="${escapeHtml(prop.id)}">OK</button>
                <button class="btn btn-ghost btn-sm" type="button" data-action="cancel-proposal-time" data-prop-id="${escapeHtml(prop.id)}">Annuler</button>
              </div>
            `
          : "";
        return `
          <div class="proposal-card ${uncheckedCls}" data-prop-id="${escapeHtml(prop.id)}">
            <input class="proposal-check" type="checkbox" data-prop-id="${escapeHtml(prop.id)}" ${checkedAttr} aria-label="Sélectionner ${escapeHtml(prop.title)}" />
            <div class="proposal-body">
              <div class="proposal-top">
                <span class="proposal-title">${escapeHtml(prop.title)}</span>
                <span class="pill pill-ai">${escapeHtml(prop.duration_label)}</span>
              </div>
              <div class="proposal-time">${escapeHtml(prop.day_label)} · ${escapeHtml(prop.time_range)}</div>
              ${editBarHtml}
              <div class="proposal-rationale">${escapeHtml(prop.rationale)}</div>
              ${warnHtml}
              <div class="proposal-actions-row">
                <button
                  class="btn btn-secondary btn-sm"
                  type="button"
                  data-action="confirm-proposal"
                  data-prop-id="${escapeHtml(prop.id)}"
                >Valider</button>
                <button
                  class="btn btn-ghost btn-sm"
                  type="button"
                  data-action="edit-proposal-time"
                  data-prop-id="${escapeHtml(prop.id)}"
                  title="Choisir manuellement la date et l'heure de début"
                >Modifier l'heure</button>
                <button
                  class="btn btn-ghost btn-sm"
                  type="button"
                  data-action="postpone-proposal"
                  data-prop-id="${escapeHtml(prop.id)}"
                  title="Exclure ce créneau et replacer sur le prochain créneau libre compatible"
                >Reporter</button>
                <button
                  class="btn btn-ghost btn-sm"
                  type="button"
                  data-action="reject-proposal"
                  data-prop-id="${escapeHtml(prop.id)}"
                  title="Retirer cette proposition et remettre la tâche dans la liste"
                >Remettre dans la liste</button>
              </div>
            </div>
          </div>
        `;
      })
      .join("");

    updateConfirmButton();
    renderApprovalsCard();
  }

  function renderTasksFreeSlots() {
    const container = $("tasks-upcoming-list");
    if (!container) return;
    const slots = (state.upcomingFreeSlots || [])
      .filter((fs) => Number(fs.duration_minutes || 0) >= 20)
      .slice(0, 5);
    if (slots.length === 0) {
      container.innerHTML = `<div class="hint-text">Aucun créneau libre disponible pour le moment.</div>`;
      return;
    }
    container.innerHTML = slots
      .map((fs) => {
        const dayPart = formatShortDayNumber(fs.start_iso);
        const rangePart = formatSlotTimeRange(fs);
        const durPart = formatDurationCompact(fs.duration_minutes);
        const lineLabel = `${dayPart} · ${rangePart} · ${durPart}`;
        return `
          <button
            class="tasks-free-slot-btn"
            type="button"
            data-free-slot-start="${escapeHtml(fs.start_iso)}"
            data-free-slot-end="${escapeHtml(fs.end_iso)}"
            data-free-slot-dur="${escapeHtml(fs.duration_minutes)}"
            data-free-slot-label="${escapeHtml(lineLabel)}"
            title="Cliquer pour placer une tâche sur ce créneau"
          >
            <span>${escapeHtml(lineLabel)}</span>
            <span class="tasks-free-slot-cta">Placer</span>
          </button>
        `;
      })
      .join("");
  }

  function updateTaskActionButtons() {
    const genAiBtn = $("btn-generate-ai");
    const genLocalBtn = $("btn-generate-local");
    const clearBtn = $("btn-clear-tasks");
    const inputVal = ($("task-input") && $("task-input").value || "").trim();
    const hasWork = state.tasks.length > 0 || inputVal.length > 0;
    const selectedProposals = state.proposals.filter((p) => p.selected).length;

    if (clearBtn) {
      clearBtn.classList.toggle("hidden", state.tasks.length === 0);
    }
    if (genLocalBtn) {
      genLocalBtn.disabled = state.isGenerating || !hasWork;
      genLocalBtn.title = !hasWork
        ? "Ajoute au moins une tâche"
        : "Place tes tâches tout de suite sans passer par l'API";
    }
    if (genAiBtn) {
      genAiBtn.disabled = state.isGenerating || !hasWork;
      genAiBtn.title = !hasWork
        ? "Ajoute au moins une tâche"
        : "Proposer un planning optimisé";
      genAiBtn.classList.toggle("btn-primary", selectedProposals === 0);
      genAiBtn.classList.toggle("btn-secondary", selectedProposals > 0);
    }
  }

  function updateIdeaAddButton() {
    const btn = $("btn-add-idea-inline");
    const inp = $("idea-quick-input");
    if (!btn || !inp) return;
    const hasText = inp.value.trim().length > 0;
    btn.disabled = !hasText;
    btn.title = hasText ? "Ajouter cette idée" : "Écris une idée d'abord";
  }

  function updateAppointmentAddButton() {
    const btn = $("btn-add-appointment-req");
    const inp = $("appt-title-input");
    if (!btn || !inp) return;
    const hasTitle = inp.value.trim().length > 0;
    btn.disabled = !hasTitle;
    btn.title = hasTitle ? "Enregistrer cette demande de rendez-vous" : "Indique un intitulé de rendez-vous";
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
        hint.textContent = "Rien n'est envoyé sur Google Agenda tant que tu ne valides pas.";
      }
      updateTaskActionButtons();
      return;
    }

    btn.disabled = false;
    btn.className = "btn btn-cta-active";
    if (!state.googleConnected) {
      label.textContent = `Valider dans le planning (${selectedCount})`;
      hint.textContent = "Validation locale immédiate — connecte Google dans Réglages pour synchroniser.";
    } else {
      label.textContent = `Valider et ajouter à mon Google Agenda (${selectedCount})`;
      hint.textContent = `${selectedCount} créneau(x) prêt(s) à être ajouté(s) dans ton Google Agenda.`;
    }
    updateTaskActionButtons();
  }

  function _setGeneratingUi(active) {
    state.isGenerating = active;
    $("btn-generate-ai").disabled = active;
    if ($("btn-generate-local")) $("btn-generate-local").disabled = active;
    $("generate-spinner").classList.toggle("hidden", !active);
    $("generate-btn-label").textContent = active
      ? "Proposition en cours…"
      : "Proposer un planning";
    if ($("btn-cancel-ai")) {
      $("btn-cancel-ai").classList.toggle("hidden", !active);
    }
    updateConfirmButton();
    renderApprovalsCard();
  }

  async function _runProposalGeneration({ forceLocal = false } = {}) {
    const inputEl = $("task-input");
    const pending = inputEl.value.trim();
    if (pending) {
      inputEl.value = "";
      addTask(pending);
    }

    if (state.tasks.length === 0) {
      showToast("Ajoute au moins une tâche avant de lancer la planification.", "warn");
      inputEl.focus();
      return;
    }

    const myToken = ++_generationToken;
    _setGeneratingUi(!forceLocal);

    try {
      const data = forceLocal
        ? await callApi("generate_proposal_local", state.tasks)
        : await callApi("generate_proposal", state.tasks);
      if (myToken !== _generationToken) {
        return; // Une annulation / bascule mode rapide a pris le relais
      }
      state.proposals = data.proposed_events || [];
      state.unscheduledTasks = data.unscheduled_tasks || [];
      state.partyNotes = data.party_context_notes || [];
      state.assistantSummary = data.assistant_summary || "";
      state.fallbackUsed = Boolean(data.fallback_used);
      state.fallbackReason = data.fallback_reason || "";

      if (data.agenda) {
        applyAgendaPayload(data.agenda);
      }
      renderTasksList();
      renderProposalsList();

      if (state.proposals.length > 0) {
        showToast(
          forceLocal
            ? `${state.proposals.length} créneau(x) placé(s) instantanément !`
            : `${state.proposals.length} créneau(x) proposé(s) — vérifie puis valide !`,
          "success"
        );
      } else if (state.unscheduledTasks.length > 0) {
        showToast("Aucune tâche n'a pu être placée sur les créneaux disponibles.", "warn");
      }
    } catch (err) {
      if (myToken !== _generationToken) return;
      showToast(err.message, "error", 6000);
    } finally {
      if (myToken === _generationToken) {
        _setGeneratingUi(false);
      }
    }
  }

  async function handleGenerateAi() {
    await _runProposalGeneration({ forceLocal: false });
  }

  async function handleGenerateLocal() {
    await _runProposalGeneration({ forceLocal: true });
  }

  async function handleCancelAiToFastMode() {
    _generationToken++;
    _setGeneratingUi(false);
    try {
      callApi("cancel_generation").catch(() => {});
    } catch (_e) {
      // ignore
    }
    showToast("Attente IA interrompue — calcul instantané en mode rapide !", "info", 3000);
    await _runProposalGeneration({ forceLocal: true });
  }

  function showPostConfirmToast(data) {
    if (data && data.synced_google) {
      const count = data.pushed_count || data.confirmed_count || 1;
      showToast(`${count} créneau(x) validé(s) et synchronisé(s) sur Google Agenda !`, "success", 3800);
    } else {
      showToast(
        "Ajouté au planning. Connecte Google dans Réglages pour synchroniser ton agenda",
        "info",
        5200,
        {
          label: "Ouvrir les réglages",
          onClick: () => navigate("settings", "agenda"),
        }
      );
    }
  }

  async function handleConfirmProposals() {
    const selectedIds = state.proposals.filter((p) => p.selected).map((p) => p.id);
    if (selectedIds.length === 0) return;

    state.isConfirming = true;
    $("confirm-spinner").classList.remove("hidden");
    updateConfirmButton();

    try {
      const data = await callApi("confirm_proposals", selectedIds);
      state.proposals = data.remaining_proposals || [];
      if (Array.isArray(data.todo_tasks)) {
        state.tasks = data.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
        renderTasksList();
      } else {
        const cleanedIds = new Set(data.cleaned_inbox_event_ids || []);
        if (cleanedIds.size > 0) {
          state.tasks = state.tasks.filter((t) => !t.inbox_event_id || !cleanedIds.has(t.inbox_event_id));
          renderTasksList();
        }
      }
      state.assistantSummary = data.synced_google
        ? `${data.pushed_count} créneau(x) ajouté(s) avec succès à ton Google Agenda !`
        : `${data.confirmed_count || selectedIds.length} créneau(x) confirmé(s) dans ton planning local.`;
      if (data.agenda) {
        applyAgendaPayload(data.agenda);
      }
      renderProposalsList();
      renderApprovalsCard();
      showPostConfirmToast(data);
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      state.isConfirming = false;
      $("confirm-spinner").classList.add("hidden");
      updateConfirmButton();
    }
  }

  // =========================================================================
  // Vue 2 : Planning hebdomadaire (Grille 7 colonnes Lundi → Dimanche)
  // =========================================================================

  function renderWeekNavState() {
    const todayBtn = $("btn-week-today");
    const prevBtn = $("btn-week-prev");
    const nextBtn = $("btn-week-next");
    if (todayBtn) {
      todayBtn.disabled = state.weekOffset === 0 || state.isLoadingWeek;
    }
    if (prevBtn) prevBtn.disabled = state.isLoadingWeek;
    if (nextBtn) nextBtn.disabled = state.isLoadingWeek;
  }

  async function handleChangeWeek(targetOffset) {
    if (state.isLoadingWeek) return;
    state.isLoadingWeek = true;
    renderWeekNavState();
    try {
      const agenda = await callApi("set_week_offset", targetOffset);
      applyAgendaPayload(agenda);
    } catch (err) {
      showToast(err.message, "error", 5000);
    } finally {
      state.isLoadingWeek = false;
      renderWeekNavState();
    }
  }

  function computeFreeGaps(dayOrDateIso) {
    if (!dayOrDateIso) return [];
    let dayObj = null;
    if (typeof dayOrDateIso === "string") {
      const days = (state.agenda && Array.isArray(state.agenda.days)) ? state.agenda.days : [];
      dayObj = days.find((d) => d.date_iso === dayOrDateIso) || null;
    } else if (typeof dayOrDateIso === "object") {
      dayObj = dayOrDateIso;
    }
    if (!dayObj || !Array.isArray(dayObj.free_slots)) return [];
    return dayObj.free_slots;
  }

  function formatFreeGapLabel(fs) {
    if (!fs) return "";
    const rangeStr = formatSlotTimeRange(fs);
    const durStr = formatDurationCompact(fs.duration_minutes);
    const base = rangeStr ? `${rangeStr} · ${durStr}` : durStr;
    const cancelled = Array.isArray(fs.cancelled_courses) ? fs.cancelled_courses.filter(Boolean) : [];
    if (cancelled.length > 0) {
      return `${base} (${cancelled.map((t) => `${t} annulé`).join(", ")})`;
    }
    return base;
  }

  function renderWeekGrid() {
    const grid = $("week-grid");
    const agenda = state.agenda;
    if (!agenda) {
      grid.innerHTML = "";
      return;
    }

    $("planning-range-label").textContent = agenda.range_label || "";
    $("planning-offline-banner").classList.toggle("hidden", Boolean(agenda.google_connected));
    renderWeekNavState();

    const showExtra = $("toggle-extra-constraints").checked;
    const showDismissed = Boolean($("toggle-show-dismissed-courses") && $("toggle-show-dismissed-courses").checked);
    const showAllFreeSlots = Boolean($("toggle-show-all-free-slots") && $("toggle-show-all-free-slots").checked);
    grid.classList.toggle("show-extra", showExtra);

    const weekDismissedCount = (agenda.days || []).reduce(
      (sum, d) => sum + (Array.isArray(d.dismissed_items) ? d.dismissed_items.length : 0),
      0
    );
    const dismissedCountBadge = $("week-dismissed-count-badge");
    if (dismissedCountBadge) {
      dismissedCountBadge.textContent = `${weekDismissedCount} ${weekDismissedCount > 1 ? "annulés" : "annulé"}`;
      dismissedCountBadge.classList.toggle("has-cancelled", weekDismissedCount > 0);
    }

    const nowDate = agenda.now_iso ? new Date(agenda.now_iso) : new Date();
    const nowTimeLabel = `${String(nowDate.getHours()).padStart(2, "0")}:${String(nowDate.getMinutes()).padStart(2, "0")}`;
    const nowMs = nowDate.getTime();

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

        const items = day.items || [];
        const dismissedItems = showDismissed ? (day.dismissed_items || []) : [];
        const allDayFreeSlots = computeFreeGaps(day);
        const dayFreeSlots = showAllFreeSlots
          ? allDayFreeSlots
          : allDayFreeSlots.filter((fs) => Number(fs.duration_minutes || 0) >= 45);
        const visibleItems = items.filter((item) => showExtra || !item.is_extra_constraint);
        const nowLineHtml = `<div class="now-time-line" title="Heure actuelle">Maintenant · ${escapeHtml(nowTimeLabel)}</div>`;

        let itemsHtml = "";
        const dismissedSectionHtml = dismissedItems.length > 0
          ? `
            <div class="day-dismissed-section" aria-label="Cours annulés">
              <div class="day-dismissed-label">Cours annulés (${dismissedItems.length})</div>
              ${dismissedItems.map((dItem) => renderDismissedCoursePillHtml(dItem)).join("")}
            </div>
          `
          : "";

        if (visibleItems.length === 0) {
          const hiddenExtraItems = items.map((item) => renderEventPillHtml(item)).join("");
          const mainFreeSlot = allDayFreeSlots.find((fs) => Number(fs.duration_minutes || 0) >= 45)
            || allDayFreeSlots[0]
            || null;
          const freeDayLineHtml = mainFreeSlot
            ? `<button
                 class="week-free-slot-btn week-free-day-line"
                 type="button"
                 data-free-slot-start="${escapeHtml(mainFreeSlot.start_iso)}"
                 data-free-slot-end="${escapeHtml(mainFreeSlot.end_iso)}"
                 data-free-slot-dur="${escapeHtml(mainFreeSlot.duration_minutes)}"
                 data-free-slot-label="Journée libre (${escapeHtml(formatFreeGapLabel(mainFreeSlot))})"
                 title="Journée libre — cliquer pour placer une tâche"
               >Journée libre</button>`
            : `<div class="day-empty">Journée libre</div>`;
          itemsHtml = `${day.is_today ? nowLineHtml : ""}${hiddenExtraItems}${freeDayLineHtml}${dismissedSectionHtml}`;
        } else {
          const kindRank = { event: 0, free: 1 };
          const timelineEntries = [
            ...items.map((item) => ({
              kind: "event",
              startMs: item.start_iso ? new Date(item.start_iso).getTime() : 0,
              endMs: item.end_iso ? new Date(item.end_iso).getTime() : 0,
              html: renderEventPillHtml(item),
            })),
            ...dayFreeSlots.map((fs) => {
              const gapLabel = formatFreeGapLabel(fs);
              return {
                kind: "free",
                startMs: fs.start_iso ? new Date(fs.start_iso).getTime() : 0,
                endMs: fs.end_iso ? new Date(fs.end_iso).getTime() : 0,
                html: `<button
                  class="week-free-slot-btn"
                  type="button"
                  data-free-slot-start="${escapeHtml(fs.start_iso)}"
                  data-free-slot-end="${escapeHtml(fs.end_iso)}"
                  data-free-slot-dur="${escapeHtml(fs.duration_minutes)}"
                  data-free-slot-label="${escapeHtml(gapLabel)}"
                  title="Cliquer pour placer une tâche (${escapeHtml(gapLabel)})"
                >${escapeHtml(gapLabel)}</button>`,
              };
            }),
          ].sort((a, b) => (
            (a.startMs - b.startMs)
            || (a.endMs - b.endMs)
            || ((kindRank[a.kind] ?? 9) - (kindRank[b.kind] ?? 9))
          ));

          if (day.is_today) {
            let insertedNow = false;
            const chunks = [];
            for (const entry of timelineEntries) {
              if (!insertedNow && !Number.isNaN(entry.startMs) && entry.startMs >= nowMs) {
                chunks.push(nowLineHtml);
                insertedNow = true;
              }
              chunks.push(entry.html);
            }
            if (!insertedNow) chunks.push(nowLineHtml);
            itemsHtml = `${chunks.join("")}${dismissedSectionHtml}`;
          } else {
            itemsHtml = `${timelineEntries.map((entry) => entry.html).join("")}${dismissedSectionHtml}`;
          }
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

  function closeAllEventMenus() {
    document.querySelectorAll("#week-grid .event-more-wrap.is-open").forEach((wrap) => {
      wrap.classList.remove("is-open");
      const m = wrap.querySelector(".event-more-menu");
      if (m) m.classList.add("hidden");
    });
  }

  function renderEventPillHtml(item) {
    const extraCls = item.is_extra_constraint ? "extra-constraint" : "";
    const isProposed = item.status === "proposed" || item.item_kind === "proposal";
    const proposedCls = isProposed ? "is-proposed" : "";
    const proposedBadgeHtml = isProposed ? `<span class="proposed-badge">Proposé</span>` : "";
    const subHtml = item.subtitle
      ? `<div class="event-sub">${escapeHtml(item.subtitle)}</div>`
      : "";
    const menuItems = [];
    if (item.can_dismiss && item.dismiss_key) {
      menuItems.push(
        `<button
           class="event-more-item danger"
           type="button"
           data-action="dismiss-course"
           data-dismiss-key="${escapeHtml(item.dismiss_key)}"
           data-title="${escapeHtml(item.title || item.display_title)}"
           title="Annuler cette séance uniquement"
         >Annuler ce cours</button>`
      );
      if (item.series_key) {
        menuItems.push(
          `<button
             class="event-more-item danger"
             type="button"
             data-action="dismiss-course-series"
             data-series-key="${escapeHtml(item.series_key)}"
             data-title="${escapeHtml(item.title || item.display_title)}"
           >Annuler toutes les séances de ce cours</button>`
        );
      }
    }
    if (isProposed) {
      menuItems.push(
        `<button
           class="event-more-item"
           type="button"
           data-action="confirm-proposal-from-week"
           data-prop-id="${escapeHtml(item.id)}"
         >Valider</button>`,
        `<button
           class="event-more-item"
           type="button"
           data-action="edit-proposal-from-week"
           data-prop-id="${escapeHtml(item.id)}"
         >Modifier</button>`,
        `<button
           class="event-more-item danger"
           type="button"
           data-action="reject-proposal-from-week"
           data-prop-id="${escapeHtml(item.id)}"
         >Refuser</button>`
      );
    } else if (item.can_postpone) {
      menuItems.push(
        `<button
           class="event-more-item"
           type="button"
           data-action="edit-placed-event"
           data-event-id="${escapeHtml(item.id)}"
           data-title="${escapeHtml(item.title || item.display_title)}"
           data-start-iso="${escapeHtml(item.start_iso || "")}"
           data-end-iso="${escapeHtml(item.end_iso || "")}"
         >Modifier l'heure</button>`,
        `<button
           class="event-more-item"
           type="button"
           data-action="postpone-event"
           data-event-id="${escapeHtml(item.id)}"
           data-item-kind="event"
           data-title="${escapeHtml(item.title || item.display_title)}"
           data-start-iso="${escapeHtml(item.start_iso || "")}"
           data-end-iso="${escapeHtml(item.end_iso || "")}"
         >Reporter</button>`,
        `<button
           class="event-more-item"
           type="button"
           data-action="return-placed-task"
           data-event-id="${escapeHtml(item.id)}"
           data-title="${escapeHtml(item.title || item.display_title)}"
         >Remettre dans la liste</button>`,
        `<button
           class="event-more-item"
           type="button"
           data-action="complete-placed-task"
           data-event-id="${escapeHtml(item.id)}"
           data-title="${escapeHtml(item.title || item.display_title)}"
         >Terminé</button>`,
        `<button
           class="event-more-item danger"
           type="button"
           data-action="delete-placed-event"
           data-event-id="${escapeHtml(item.id)}"
           data-title="${escapeHtml(item.title || item.display_title)}"
         >Supprimer</button>`
      );
    }
    const moreMenuHtml = menuItems.length > 0
      ? `
          <div class="event-more-wrap">
            <button class="event-more-btn" type="button" data-action="toggle-event-menu" title="Options" aria-label="Options">···</button>
            <div class="event-more-menu hidden">${menuItems.join("")}</div>
          </div>
        `
      : "";
    const durMin = Number(item.duration_minutes || 0);
    const minHeightStyle = (item.category !== "commute" && !item.is_extra_constraint && durMin >= 30)
      ? ` style="min-height: ${Math.round(Math.max(46, Math.min(136, 28 + durMin * 0.6)))}px;"`
      : "";
    const statusCls = isProposed ? "is-proposed" : "is-confirmed";
    return `
      <div class="event-pill cat-${escapeHtml(item.category)} ${extraCls} ${statusCls}"${minHeightStyle}>
        <div class="event-pill-top">
          <div class="event-time">${escapeHtml(item.time_label)}</div>
          <div class="event-pill-actions">${proposedBadgeHtml}${moreMenuHtml}</div>
        </div>
        <div class="event-title">${escapeHtml(item.display_title)}</div>
        ${subHtml}
      </div>
    `;
  }

  function renderDismissedCoursePillHtml(item) {
    return `
      <div class="event-pill cat-${escapeHtml(item.category || "course")} is-dismissed-course">
        <div class="event-pill-top">
          <div class="event-time">${escapeHtml(item.time_label)}</div>
          <span class="cancelled-badge">Annulé</span>
        </div>
        <div class="event-title">${escapeHtml(item.display_title || item.title)}</div>
        <div class="event-pill-actions dismissed-course-actions">
          <button
            class="btn btn-secondary btn-sm btn-restore-course"
            type="button"
            data-action="restore-course"
            data-dismiss-key="${escapeHtml(item.dismiss_key)}"
            data-title="${escapeHtml(item.title || item.display_title)}"
          >Rétablir</button>
          <button
            class="btn btn-ghost btn-sm btn-hide-dismissed-course"
            type="button"
            data-action="hide-dismissed-course"
            data-dismiss-key="${escapeHtml(item.dismiss_key)}"
            data-title="${escapeHtml(item.title || item.display_title)}"
            title="Masquer complètement de la vue (rétablissable dans Réglages)"
          >Masquer</button>
        </div>
      </div>
    `;
  }

  function renderWorkIntensityPills() {
    const current = state.workIntensity || "balanced";
    document.querySelectorAll("#work-intensity-pills .intensity-pill").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.intensity === current);
    });
  }

  async function handleSetWorkIntensity(intensity) {
    try {
      const data = await callApi("set_work_intensity", intensity);
      state.workIntensity = data.work_intensity || intensity;
      if (data.config) state.config = data.config;
      renderWorkIntensityPills();
      const labels = {
        relax: "Mode Relax activé (week-end préservé, débordement semaine suivante)",
        balanced: "Mode Équilibré activé (~3h max le week-end)",
        productive: "Mode Semaine productive activé",
      };
      showToast(labels[state.workIntensity] || "Rythme mis à jour", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function collectAvailableFreeSlots(afterIso = null) {
    const byStart = new Map();
    const pushSlot = (fs) => {
      if (!fs || !fs.start_iso || !fs.end_iso) return;
      const key = String(fs.start_iso);
      if (!byStart.has(key)) {
        const startHHMM = String(fs.start_iso).slice(11, 16);
        const endHHMM = String(fs.end_iso).slice(11, 16);
        const durMin = Number(fs.duration_minutes || 0);
        const dayLbl = fs.day_label || (() => {
          const d = new Date(fs.start_iso);
          if (Number.isNaN(d.getTime())) return String(fs.start_iso).slice(0, 10);
          return d.toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "short" });
        })();
        byStart.set(key, {
          start_iso: fs.start_iso,
          end_iso: fs.end_iso,
          day_label: dayLbl,
          time_label: fs.time_label || `${startHHMM}–${endHHMM}`,
          duration_minutes: durMin,
          duration_label: fs.duration_label || (durMin >= 60 ? `${Math.floor(durMin / 60)}h${durMin % 60 ? String(durMin % 60).padStart(2, "0") : ""}` : `${durMin} min`),
        });
      }
    };

    if (state.agenda && Array.isArray(state.agenda.week_free_slots)) {
      state.agenda.week_free_slots.forEach(pushSlot);
    }
    if (state.agenda && Array.isArray(state.agenda.upcoming_free_slots)) {
      state.agenda.upcoming_free_slots.forEach(pushSlot);
    }

    let list = Array.from(byStart.values()).sort((a, b) => new Date(a.start_iso) - new Date(b.start_iso));
    if (afterIso) {
      const refMs = new Date(afterIso).getTime();
      if (!Number.isNaN(refMs)) {
        const following = list.filter((s) => new Date(s.start_iso).getTime() >= refMs);
        if (following.length > 0) {
          list = following;
        }
      }
    }
    return list;
  }

  async function handlePostponeItem(itemId, itemKind, payload = null, targetSlotStartIso = "", targetDurationMinutes = null) {
    try {
      const data = await callApi("postpone_task", itemId, itemKind, payload, targetSlotStartIso || "", targetDurationMinutes);
      if (Array.isArray(data.proposed_events)) {
        state.proposals = data.proposed_events;
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderProposalsList();
      renderOverviewPanel();
      const toastPrefix = data.toast_label || "Reporté";
      const prevStart = data.previous_start_iso || "";
      const prevEnd = data.previous_end_iso || "";
      const movedId = data.moved_id || itemId;
      const movedKind = data.moved_kind || itemKind;
      showToast(
        `${toastPrefix} ·`,
        "success",
        8000,
        prevStart
          ? {
              label: "Annuler",
              onClick: async () => {
                try {
                  if (movedKind === "proposal") {
                    const undoRes = await callApi("reschedule_proposal_manual", movedId, prevStart, prevEnd);
                    if (Array.isArray(undoRes.proposed_events)) state.proposals = undoRes.proposed_events;
                    if (undoRes.agenda) applyAgendaPayload(undoRes.agenda);
                  } else {
                    const undoRes = await callApi("edit_placed_event_time", movedId, prevStart, prevEnd);
                    if (undoRes.agenda) applyAgendaPayload(undoRes.agenda);
                  }
                  renderProposalsList();
                  renderOverviewPanel();
                  showToast("Report annulé.", "info", 2800);
                } catch (undoErr) {
                  showToast(undoErr.message, "error", 4500);
                }
              },
            }
          : null
      );
    } catch (err) {
      showToast(err.message, "warn", 6000);
    }
  }

  function openPostponeModal(itemId, itemKind, meta = {}) {
    const bd = $("quick-modal-backdrop");
    const titleEl = $("quick-modal-title");
    const bodyEl = $("quick-modal-body");
    if (!bd || !titleEl || !bodyEl) return;

    const blockDur = (meta.start_iso && meta.end_iso)
      ? Math.max(10, Math.round((new Date(meta.end_iso) - new Date(meta.start_iso)) / 60000))
      : 60;
    const slots = collectAvailableFreeSlots(meta.end_iso || meta.start_iso || null);
    const slotBtnsHtml = slots.length > 0
      ? slots
          .slice(0, 20)
          .map((fs) => {
            const durText = fs.duration_minutes < blockDur
              ? `${fs.duration_label} · ajusté à ${fs.duration_label}`
              : fs.duration_label;
            return `
              <button
                class="free-slot-pick-btn"
                type="button"
                data-postpone-target-start="${escapeHtml(fs.start_iso)}"
              >
                <span>${escapeHtml(fs.day_label || "")} · ${escapeHtml(fs.time_label || "")}</span>
                <span class="hint-text">${escapeHtml(durText)}</span>
              </button>
            `;
          })
          .join("")
      : `<div class="hint-text">Aucun autre créneau libre disponible.</div>`;

    titleEl.textContent = `Reporter « ${meta.title || "ce créneau"} »`;
    bodyEl.innerHTML = `
      <div class="btn-group" style="margin-bottom: 10px;">
        <button class="btn btn-primary" type="button" id="qm-postpone-next">Prochain créneau compatible</button>
      </div>
      <div class="field">
        <label>Ou choisir un créneau libre suivant</label>
        <div class="free-slot-popover-list" id="qm-postpone-slots-list">${slotBtnsHtml}</div>
      </div>
    `;
    bd.classList.remove("hidden");

    const nextBtn = bodyEl.querySelector("#qm-postpone-next");
    if (nextBtn) {
      nextBtn.addEventListener("click", () => {
        closeQuickModal();
        handlePostponeItem(itemId, itemKind, meta, "");
      });
    }
    const listEl = bodyEl.querySelector("#qm-postpone-slots-list");
    if (listEl) {
      listEl.addEventListener("click", (ev) => {
        const pick = ev.target.closest("button[data-postpone-target-start]");
        if (!pick) return;
        closeQuickModal();
        handlePostponeItem(itemId, itemKind, meta, pick.dataset.postponeTargetStart);
      });
    }
  }

  function openEditPlacedEventModal(eventId, meta = {}) {
    const bd = $("quick-modal-backdrop");
    const titleEl = $("quick-modal-title");
    const bodyEl = $("quick-modal-body");
    if (!bd || !titleEl || !bodyEl) return;

    const todayIso = toLocalIsoDate(getNowDateRef());
    const dateVal = meta.start_iso ? String(meta.start_iso).slice(0, 10) : todayIso;
    const startVal = meta.start_iso ? String(meta.start_iso).slice(11, 16) : "14:00";
    const endVal = meta.end_iso ? String(meta.end_iso).slice(11, 16) : "15:00";
    const toMins = (hhmm) => {
      const [h, m] = String(hhmm || "00:00").split(":").map((n) => parseInt(n, 10) || 0);
      return h * 60 + m;
    };
    const fromMins = (total) => {
      const clamped = Math.max(0, Math.min(23 * 60 + 55, total));
      return `${String(Math.floor(clamped / 60)).padStart(2, "0")}:${String(clamped % 60).padStart(2, "0")}`;
    };
    const initialDur = Math.max(10, toMins(endVal) - toMins(startVal));
    const freeSlots = collectAvailableFreeSlots(null).slice(0, 12);
    const freeSlotsHtml = freeSlots.length > 0
      ? `
        <div class="field" style="margin-top: 10px;">
          <label>Ou déplacer sur un créneau libre</label>
          <div class="free-slot-popover-list" id="qm-ev-free-slots">
            ${freeSlots
              .map(
                (fs) => `
                  <button
                    class="free-slot-pick-btn"
                    type="button"
                    data-pick-edit-date="${escapeHtml(String(fs.start_iso).slice(0, 10))}"
                    data-pick-edit-start="${escapeHtml(String(fs.start_iso).slice(11, 16))}"
                    data-pick-edit-end="${escapeHtml(String(fs.end_iso).slice(11, 16))}"
                    data-pick-edit-dur="${escapeHtml(fs.duration_minutes)}"
                  >
                    <span>${escapeHtml(fs.day_label)} · ${escapeHtml(fs.time_label)}</span>
                    <span class="hint-text">${escapeHtml(fs.duration_label)}</span>
                  </button>
                `
              )
              .join("")}
          </div>
        </div>
      `
      : "";

    titleEl.textContent = `Modifier l'horaire — ${meta.title || "Événement"}`;
    bodyEl.innerHTML = `
      <div class="quick-modal-row-2">
        <div class="field">
          <label for="qm-ev-date">Date</label>
          <input type="date" id="qm-ev-date" class="input" value="${escapeHtml(dateVal)}" />
        </div>
        <div class="field">
          <label for="qm-ev-dur">Durée (min)</label>
          <input type="number" id="qm-ev-dur" class="input" min="10" max="480" step="5" value="${escapeHtml(initialDur)}" />
        </div>
      </div>
      <div class="quick-modal-row-2" style="margin-top: 8px;">
        <div class="field">
          <label for="qm-ev-start">Début</label>
          <input type="time" id="qm-ev-start" class="input" value="${escapeHtml(startVal)}" />
        </div>
        <div class="field">
          <label for="qm-ev-end">Fin</label>
          <input type="time" id="qm-ev-end" class="input" value="${escapeHtml(endVal)}" />
        </div>
      </div>
      ${freeSlotsHtml}
      <div class="quick-modal-actions">
        <button class="btn btn-ghost" type="button" id="qm-ev-cancel">Annuler</button>
        <button class="btn btn-primary" type="button" id="qm-ev-save">Enregistrer</button>
      </div>
    `;
    bd.classList.remove("hidden");

    const dateInp = bodyEl.querySelector("#qm-ev-date");
    const startInp = bodyEl.querySelector("#qm-ev-start");
    const endInp = bodyEl.querySelector("#qm-ev-end");
    const durInp = bodyEl.querySelector("#qm-ev-dur");

    startInp.addEventListener("change", () => {
      const dur = parseInt(durInp.value, 10) || initialDur;
      if (dur >= 10) endInp.value = fromMins(toMins(startInp.value) + dur);
    });
    durInp.addEventListener("change", () => {
      const dur = Math.max(10, Math.min(480, parseInt(durInp.value, 10) || initialDur));
      durInp.value = String(dur);
      endInp.value = fromMins(toMins(startInp.value) + dur);
    });
    endInp.addEventListener("change", () => {
      const diff = toMins(endInp.value) - toMins(startInp.value);
      if (diff >= 10) durInp.value = String(diff);
    });

    const freeSlotsList = bodyEl.querySelector("#qm-ev-free-slots");
    if (freeSlotsList) {
      freeSlotsList.addEventListener("click", (ev) => {
        const pick = ev.target.closest("button[data-pick-edit-start]");
        if (!pick) return;
        const slotDur = parseInt(pick.dataset.pickEditDur, 10) || initialDur;
        const currentDur = parseInt(durInp.value, 10) || initialDur;
        const chosenDur = Math.min(currentDur, slotDur);
        dateInp.value = pick.dataset.pickEditDate;
        startInp.value = pick.dataset.pickEditStart;
        durInp.value = String(chosenDur);
        endInp.value = fromMins(toMins(pick.dataset.pickEditStart) + chosenDur);
      });
    }

    const cancelBtn = bodyEl.querySelector("#qm-ev-cancel");
    if (cancelBtn) cancelBtn.addEventListener("click", closeQuickModal);
    const saveBtn = bodyEl.querySelector("#qm-ev-save");
    if (saveBtn) {
      saveBtn.addEventListener("click", async () => {
        const d = dateInp.value;
        const s = startInp.value;
        const e = endInp.value;
        if (!d || !s || !e) {
          showToast("Renseigne la date, le début et la fin.", "warn");
          return;
        }
        try {
          const data = await callApi("edit_placed_event_time", eventId, `${d}T${s}:00`, `${d}T${e}:00`);
          closeQuickModal();
          if (data.agenda) applyAgendaPayload(data.agenda);
          renderOverviewPanel();
          showToast("Horaire mis à jour.", "success", 3200);
        } catch (err) {
          showToast(err.message, "error", 5000);
        }
      });
    }
  }

  async function handleReturnPlacedTaskToList(eventId, title = "") {
    try {
      const data = await callApi("return_placed_task_to_list", eventId);
      if (Array.isArray(data.todo_tasks)) {
        state.tasks = data.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderTasksList();
      renderOverviewPanel();
      showToast(`« ${data.returned_title || title || "Tâche"} » remise dans la liste.`, "info", 3600);
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  async function handleCompletePlacedTask(eventId, title = "") {
    try {
      const data = await callApi("complete_placed_task", eventId);
      if (Array.isArray(data.todo_tasks)) {
        state.tasks = data.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderTasksList();
      renderOverviewPanel();
      showToast(`« ${data.completed_title || title || "Tâche"} » marquée terminée.`, "success", 3200);
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  async function handleDeletePlacedEvent(eventId) {
    try {
      const data = await callApi("delete_placed_event", eventId);
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderOverviewPanel();
      showToast("Bloc supprimé et créneau libéré.", "info", 3200);
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  async function handleRejectProposal(propId) {
    try {
      const data = await callApi("reject_proposal", propId);
      if (Array.isArray(data.remaining_proposals)) state.proposals = data.remaining_proposals;
      if (Array.isArray(data.todo_tasks)) {
        state.tasks = data.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderTasksList();
      renderProposalsList();
      renderApprovalsCard();
      renderOverviewPanel();
      showToast(`Proposition refusée — « ${data.rejected_title || "tâche"} » remise dans la liste.`, "info", 3800);
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  async function handleAdvanceProposal(propId) {
    try {
      const data = await callApi("advance_task", propId);
      if (Array.isArray(data.proposed_events)) {
        state.proposals = data.proposed_events;
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      state.editingProposalId = null;
      renderProposalsList();
      showToast(data.message || "Créneau avancé au plus tôt !", "success", 5000);
    } catch (err) {
      showToast(err.message, "error", 5500);
    }
  }

  async function handleSaveManualProposalTime(propId, dateVal, timeVal) {
    if (!dateVal || !timeVal) {
      showToast("Choisis une date et une heure de début.", "warn");
      return;
    }
    try {
      const isoLocal = `${dateVal}T${timeVal}:00`;
      const data = await callApi("reschedule_proposal_manual", propId, isoLocal);
      if (Array.isArray(data.proposed_events)) {
        state.proposals = data.proposed_events;
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      state.editingProposalId = null;
      renderProposalsList();
      showToast(data.message || "Horaire mis à jour !", "success", 4500);
    } catch (err) {
      showToast(err.message, "error", 5500);
    }
  }

  async function handleAddImpromptuEvent() {
    const inp = $("impromptu-title-input");
    const title = inp ? inp.value.trim() : "";
    if (!title) {
      showToast("Indique un titre (ex. Soirée anniversaire samedi).", "warn");
      if (inp) inp.focus();
      return;
    }
    try {
      const data = await callApi("add_impromptu_event", title, "", "", null);
      if (inp) inp.value = "";
      if (Array.isArray(data.proposed_events)) {
        state.proposals = data.proposed_events;
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderProposalsList();
      const shifted = (data.rescheduled_notices || []).length;
      showToast(
        shifted > 0
          ? `« ${title} » ajouté — ${shifted} tâche(s) en conflit décalée(s) automatiquement !`
          : `« ${title} » ajouté au planning en priorité.`,
        "success",
        5500
      );
    } catch (err) {
      showToast(err.message, "error", 5500);
    }
  }

  // =========================================================================
  // Tracker : Checklist quotidienne d'habitudes (Matin / Midi / Soir)
  // =========================================================================

  const HABIT_SLOTS = [
    { key: "morning", label: "Matin" },
    { key: "noon", label: "Midi" },
    { key: "evening", label: "Soir" },
  ];

  function normalizeHabitSlot(habit) {
    const raw = String((habit && habit.time_slot) || "").toLowerCase();
    if (raw === "noon" || raw === "midi") return "noon";
    if (raw === "evening" || raw === "soir") return "evening";
    return "morning";
  }

  function renderRoutinesPanel() {
    const listEl = $("routines-tracker-list");
    const settingsListEl = $("settings-routines-list");
    const routines = state.routines || [];
    const todayIso = toLocalIsoDate(getNowDateRef());

    const bySlot = { morning: [], noon: [], evening: [] };
    routines.forEach((h) => {
      bySlot[normalizeHabitSlot(h)].push(h);
    });

    if (settingsListEl) {
      if (routines.length === 0) {
        settingsListEl.innerHTML = `<span class="hint-text">Aucune habitude récurrente configurée.</span>`;
      } else {
        settingsListEl.innerHTML = HABIT_SLOTS
          .filter((slot) => bySlot[slot.key].length > 0)
          .map((slot) => {
            const itemsHtml = bySlot[slot.key]
              .map((habit) => {
                const doneToday = Boolean(
                  habit.checked_today || habit.completed_today || (habit.completions && habit.completions[todayIso])
                );
                const streakVal = Number(habit.streak || 0);
                const weekLbl = habit.week_regularity_label || `${habit.week_done || 0}/${habit.week_target || 7}`;
                const daysArr = Array.isArray(habit.target_days) ? habit.target_days : [0, 1, 2, 3, 4, 5, 6];
                const daysLbl =
                  daysArr.length === 7
                    ? "Tous les jours"
                    : daysArr.length === 5 && !daysArr.includes(5) && !daysArr.includes(6)
                      ? "Lun – Ven"
                      : daysArr.map((d) => WEEKDAY_NAMES[d] || "").filter(Boolean).join(" · ");
                return `
                  <div class="settings-routine-item">
                    <div class="settings-routine-meta">
                      <button
                        class="habit-today-btn ${doneToday ? "checked" : ""}"
                        type="button"
                        data-routine-today-toggle="${escapeHtml(habit.id)}"
                        title="Cocher / décocher pour aujourd'hui"
                        aria-pressed="${doneToday ? "true" : "false"}"
                      >✓</button>
                      <strong class="${doneToday ? "habit-title-done" : ""}">${escapeHtml(habit.title)}</strong>
                      <span class="task-meta-badge">${escapeHtml(habit.duration_minutes)} min</span>
                      <span class="task-meta-badge">${escapeHtml(daysLbl)}</span>
                      <span class="task-meta-badge" title="Régularité sur la semaine">${escapeHtml(weekLbl)} sem.</span>
                      <span class="routine-streak-badge" title="Jours consécutifs">🔥 ${streakVal} j</span>
                    </div>
                    <button class="icon-btn danger" type="button" data-routine-del="${escapeHtml(habit.id)}" title="Supprimer">✕</button>
                  </div>
                `;
              })
              .join("");
            return `
              <div class="habit-slot-group">
                <div class="habit-slot-heading">${slot.label}</div>
                ${itemsHtml}
              </div>
            `;
          })
          .join("");
      }
    }

    if (!listEl) return;

    if (routines.length === 0) {
      listEl.innerHTML = `<div class="routines-empty">Aucune habitude suivie pour le moment.</div>`;
      return;
    }

    const weekDays = (state.agenda && state.agenda.days) ? state.agenda.days : [];
    const dayLetters = ["L", "M", "M", "J", "V", "S", "D"];

    listEl.innerHTML = HABIT_SLOTS
      .filter((slot) => bySlot[slot.key].length > 0)
      .map((slot) => {
        const rowsHtml = bySlot[slot.key]
          .map((habit) => {
            const comps = habit.completions || {};
            const doneToday = Boolean(habit.checked_today || habit.completed_today || comps[todayIso]);
            const targets = new Set(Array.isArray(habit.target_days) ? habit.target_days : [0, 1, 2, 3, 4, 5, 6]);
            const streakVal = Number(habit.streak || 0);
            const weekLbl = habit.week_regularity_label || `${habit.week_done || 0}/${habit.week_target || targets.size}`;
            const autoPill = habit.auto_schedule
              ? `<span class="task-meta-badge">Auto · ${habit.duration_minutes}m</span>`
              : `<span class="task-meta-badge">${habit.duration_minutes}m</span>`;

            const checksHtml = weekDays
              .map((d, idx) => {
                const done = Boolean(comps[d.date_iso]);
                const isTarget = targets.has(idx);
                const cls = [
                  "routine-day-btn",
                  done ? "done" : "",
                  d.is_today ? "is-today" : "",
                  !isTarget ? "off-target" : "",
                ]
                  .filter(Boolean)
                  .join(" ");
                return `<button class="${cls}" type="button" data-routine-toggle="${escapeHtml(habit.id)}" data-date-iso="${escapeHtml(d.date_iso)}" title="${escapeHtml(d.full_label)}">${done ? "✓" : dayLetters[idx]}</button>`;
              })
              .join("");

            return `
              <div class="routine-row">
                <div class="routine-info">
                  <button
                    class="habit-today-btn ${doneToday ? "checked" : ""}"
                    type="button"
                    data-routine-today-toggle="${escapeHtml(habit.id)}"
                    title="Cocher / décocher aujourd'hui"
                    aria-pressed="${doneToday ? "true" : "false"}"
                  >✓</button>
                  <span class="routine-title ${doneToday ? "habit-title-done" : ""}">${escapeHtml(habit.title)}</span>
                  ${autoPill}
                  <span class="task-meta-badge" title="Régularité cette semaine">${escapeHtml(weekLbl)}</span>
                  <span class="routine-streak-badge" title="Jours consécutifs">🔥 ${streakVal} j</span>
                </div>
                <div class="routine-days-checks">${checksHtml}</div>
                <button class="icon-btn danger" type="button" data-routine-del="${escapeHtml(habit.id)}" title="Supprimer">✕</button>
              </div>
            `;
          })
          .join("");
        return `
          <div class="habit-slot-group">
            <div class="habit-slot-heading">${slot.label}</div>
            ${rowsHtml}
          </div>
        `;
      })
      .join("");
  }

  async function handleAddRoutine(fromSettings = false) {
    const titleEl = fromSettings ? $("settings-routine-title") : $("routine-title-input");
    const durEl = fromSettings ? $("settings-routine-duration") : $("routine-duration-input");
    const daysEl = fromSettings ? $("settings-routine-days") : $("routine-days-select");
    const slotEl = fromSettings ? $("settings-routine-slot") : $("routine-slot-select");
    const autoEl = fromSettings ? null : $("routine-auto-schedule");
    const title = titleEl ? titleEl.value.trim() : "";
    if (!title) {
      showToast("Indique le nom de la routine (ex : 5 min de planche).", "warn");
      return;
    }

    const duration = Math.max(5, Math.min(120, parseInt(durEl ? durEl.value : "10", 10) || 10));
    const daysMode = daysEl ? daysEl.value : "all";
    const targetDays =
      daysMode === "weekdays" ? [0, 1, 2, 3, 4] : daysMode === "weekend" ? [5, 6] : [0, 1, 2, 3, 4, 5, 6];
    const timeSlot = slotEl ? slotEl.value : "morning";
    const defaultTimeBySlot = { morning: "08:30", noon: "12:30", evening: "20:30" };
    const autoSchedule = Boolean(autoEl && autoEl.checked);

    const nextRoutines = [
      ...(state.routines || []).map((r) => ({
        id: r.id,
        title: r.title,
        time_slot: normalizeHabitSlot(r),
        duration_minutes: r.duration_minutes,
        target_days: r.target_days,
        completions: r.completions || {},
        checked_today: Boolean(r.checked_today || r.completed_today),
        auto_schedule: Boolean(r.auto_schedule),
        preferred_time: r.preferred_time || "08:30",
        enabled: r.enabled !== false,
      })),
      {
        title,
        time_slot: timeSlot,
        duration_minutes: duration,
        target_days: targetDays,
        completions: {},
        checked_today: false,
        auto_schedule: autoSchedule,
        preferred_time: defaultTimeBySlot[timeSlot] || "08:30",
        enabled: true,
      },
    ];

    try {
      const data = await callApi("save_routines", nextRoutines);
      if (data.routines) state.routines = data.routines;
      if (data.agenda) applyAgendaPayload(data.agenda);
      if (titleEl) titleEl.value = "";
      renderRoutinesPanel();
      showToast(`Routine « ${title} » ajoutée !`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleDeleteRoutine(habitId) {
    const nextRoutines = (state.routines || [])
      .filter((r) => r.id !== habitId)
      .map((r) => ({
        id: r.id,
        title: r.title,
        time_slot: normalizeHabitSlot(r),
        duration_minutes: r.duration_minutes,
        target_days: r.target_days,
        completions: r.completions || {},
        checked_today: Boolean(r.checked_today || r.completed_today),
        auto_schedule: Boolean(r.auto_schedule),
        preferred_time: r.preferred_time || "08:30",
        enabled: r.enabled !== false,
      }));
    try {
      const data = await callApi("save_routines", nextRoutines);
      if (data.routines) state.routines = data.routines;
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderRoutinesPanel();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleToggleRoutineDay(habitId, dateIso) {
    try {
      const data = await callApi("toggle_routine_completion", habitId, dateIso);
      if (data.routines) {
        state.routines = data.routines;
        renderRoutinesPanel();
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // =========================================================================
  // Vue 3 : Réglages
  // =========================================================================

  function renderTransportSummary() {
    const t = (state.config && state.config.transport) || {};
    const c = (state.config && state.config.constraints) || {};
    const ui = state.profileUi || {};
    const isMatteo = ui.profile_id === "matteo";
    const homeAddr = t.home_address || "14 rue Jean Bernier, Valenciennes";
    const stopName = t.nearest_tram_stop || "Nungesser";
    const walkToStop = t.walk_to_tram_minutes ?? 9;
    const rideMin = t.tram_ride_minutes ?? 9;
    const campusWalk = t.campus_walk_minutes ?? 4;
    const commuteMode = t.commute_mode || "tram";
    const walkByDest = t.walk_minutes_by_destination || {};
    const walkCarpeaux = walkByDest.carpeaux ?? 8;
    const walkClaudin = walkByDest.claudin_lejeune ?? 15;
    const totalDoor = walkToStop + rideMin + campusWalk;

    const shortHome = homeAddr.split(",")[0].trim() || homeAddr;
    if ($("home-address-pill")) $("home-address-pill").textContent = homeAddr;
    if ($("home-commute-pill")) {
      if (isMatteo || commuteMode === "auto") {
        $("home-commute-pill").textContent =
          `Carpeaux : ${walkCarpeaux} min à pied · Claudin Lejeune : ${walkClaudin} min à pied · Tram ${stopName} à ${walkToStop} min`;
      } else if (commuteMode === "walk") {
        $("home-commute-pill").textContent =
          `À pied : Carpeaux (${walkCarpeaux} min) · Claudin Lejeune (${walkClaudin} min)`;
      } else {
        $("home-commute-pill").textContent = `${totalDoor} min porte-à-porte (${walkToStop}m + ${rideMin}m tram + ${campusWalk}m)`;
      }
    }
    if ($("home-noisy-rule-desc")) {
      const noisyStart = c.noisy_task_start || "09:00";
      const noisyEnd = c.noisy_task_end || "20:00";
      $("home-noisy-rule-desc").innerHTML =
        `Autorisées entre <strong>${escapeHtml(noisyStart)}</strong> et <strong>${escapeHtml(noisyEnd)}</strong> (aspirateur, bricolage, appels).`;
    }
    if ($("opt-grocery-departure-home")) {
      $("opt-grocery-departure-home").textContent = `Départ : ${shortHome}`;
    }
    if ($("transit-step-home")) $("transit-step-home").textContent = shortHome;
    if ($("transit-step-stop")) {
      $("transit-step-stop").innerHTML = `Arrêt ${escapeHtml(stopName)} <strong>(${escapeHtml(walkToStop)} min à pied)</strong>`;
    }
    if ($("transit-step-ride")) {
      $("transit-step-ride").innerHTML = (isMatteo || commuteMode === "auto" || commuteMode === "walk")
        ? `À pied : Carpeaux <strong>(${escapeHtml(walkCarpeaux)} min)</strong> · Claudin Lejeune <strong>(${escapeHtml(walkClaudin)} min)</strong>`
        : `Tram T1 / T2 <strong>(${escapeHtml(rideMin)} min)</strong>`;
    }
    if ($("transit-step-campus")) {
      $("transit-step-campus").innerHTML = (isMatteo || commuteMode === "auto" || commuteMode === "walk")
        ? `ou Tram T1 / T2 depuis ${escapeHtml(stopName)} <strong>(${escapeHtml(rideMin)} min)</strong>`
        : `Campus Mont Houy INSA <strong>(${escapeHtml(campusWalk)} min)</strong>`;
    }
    const selClaudin = $("sel-mode-claudin");
    if (selClaudin) {
      const walkOpt = selClaudin.querySelector('option[value="walk"]');
      const tramOpt = selClaudin.querySelector('option[value="tram"]');
      if (walkOpt) walkOpt.textContent = `À pied (${walkClaudin} min)`;
      if (tramOpt) tramOpt.textContent = `En tram depuis ${stopName} (T1 / T2)`;
    }
    const selCarpeaux = $("sel-mode-carpeaux");
    if (selCarpeaux) {
      const walkOpt = selCarpeaux.querySelector('option[value="walk"]');
      const tramOpt = selCarpeaux.querySelector('option[value="tram"]');
      if (walkOpt) walkOpt.textContent = `À pied (${walkCarpeaux} min)`;
      if (tramOpt) tramOpt.textContent = `En tram depuis ${stopName} (T1 / T2)`;
    }
    if ($("transport-dest-modes-row")) {
      $("transport-dest-modes-row").classList.toggle("hidden", commuteMode !== "auto");
    }
    if ($("field-train-station-margin")) {
      $("field-train-station-margin").classList.toggle("hidden", !isMatteo);
    }
  }

  function applyProfileUi() {
    const ui = state.profileUi;
    if (!ui) return;

    const brandSub = document.querySelector(".brand-sub");
    if (brandSub) {
      brandSub.textContent = ui.profile_label
        ? `Assistant planning · ${ui.profile_label}`
        : "Assistant planning";
    }
    if ($("sidebar-profile-label")) {
      $("sidebar-profile-label").textContent = `Profil : ${ui.profile_label || "Chloé"}`;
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
    const driveTabBtn = document.querySelector('#groceries-subtabs .subtab-btn[data-groceries-subtab="drive"]');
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
    renderProactiveAppointments();
    renderProfilePickerModal();
  }

  function renderProfilePickerModal() {
    const grid = $("profile-picker-grid");
    if (!grid) return;
    const currentId = (state.profileUi && state.profileUi.profile_id) || "default";
    const profiles = (Array.isArray(state.availableProfiles) && state.availableProfiles.length > 0)
      ? state.availableProfiles
      : [
          { id: "matteo", label: "Mattéo", subtitle: "14 Rue Michel Moriamez · Aulnoy-lez-Valenciennes" },
          { id: "default", label: "Chloé", subtitle: "14 rue Jean Bernier · Valenciennes" },
        ];
    grid.innerHTML = profiles
      .map((p) => {
        const isCurrent = p.id === currentId;
        const btnCls = isCurrent ? "btn btn-primary profile-choice-btn active" : "btn btn-secondary profile-choice-btn";
        const badge = isCurrent ? " · Actif" : "";
        return `
          <button
            class="${btnCls}"
            type="button"
            data-profile-id="${escapeHtml(p.id)}"
            ${state.isSwitchingProfile ? "disabled" : ""}
          >
            <span class="profile-choice-name">${escapeHtml(p.label)}${badge}</span>
            <span class="profile-choice-sub">${escapeHtml(p.subtitle || "")}</span>
          </button>
        `;
      })
      .join("");
  }

  function openProfilePickerModal(allowClose = true) {
    const bd = $("profile-launch-backdrop");
    if (!bd) return;
    renderProfilePickerModal();
    const closeBtn = $("btn-profile-modal-close");
    if (closeBtn) closeBtn.classList.toggle("hidden", !allowClose);
    bd.classList.remove("hidden");
  }

  function closeProfilePickerModal() {
    const bd = $("profile-launch-backdrop");
    if (bd) bd.classList.add("hidden");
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
      state.weekOffset = 0;
      state.tasks = [];
      state.ideaNotes = [];
      state.mobileInbox = [];
      state.editingTaskId = null;
      state.proposals = [];
      state.unscheduledTasks = [];
      state.partyNotes = [];
      state.assistantSummary = "";
      state.fallbackUsed = false;
      state.fallbackReason = "";
      state.groceryPlan = null;
      state.mealPreviewItems = [];
      state.mealPreviewSummary = "";
      state.appointmentMatches = [];
      state.bannerAppointmentMatch = null;
      state.voiceInboxTasks = [];
      state.dismissedInboxIds = new Set();
      state.proactiveAppointments = [];
      state.routines = [];

      state.config = initData.config;
      state.profileUi = initData.profile_ui || null;
      state.availableProfiles = initData.available_profiles || state.availableProfiles;
      state.themePresets = initData.theme_presets || state.themePresets;
      state.googleConnected = Boolean(initData.google_connected);
      state.googleEmail = initData.google_email || null;
      state.calendars = initData.calendars || [];

      populateSettingsForm(state.config);
      if (initData.agenda) {
        applyAgendaPayload(initData.agenda);
      }
      applyProfileUi();
      renderTasksList();
      renderProposalsList();
      renderGroceryQuickAdds();
      renderGroceryPlan();
      renderRoutinesPanel();
      renderOverviewPanel();
      renderSidebarStatus();
      closeProfilePickerModal();

      const lbl = (state.profileUi && state.profileUi.profile_label) || profileId;
      showToast(`Profil « ${lbl} » chargé (données isolées).`, "success", 3200);

      if (initData.sync_pending) {
        callApi("refresh_agenda", state.weekOffset)
          .then((freshAgenda) => {
            if (freshAgenda) {
              applyAgendaPayload(freshAgenda);
              renderSettingsGoogleStatus();
            }
          })
          .catch(() => {
            renderSidebarStatus();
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
    const commuteMin = Number(act.commute_minutes || 0);
    const minNeeded = dur + (commuteMin * 2);
    // Ajoute en tâche souple puis ouvre le sélecteur de créneau libre si disponible,
    // afin que l'utilisateur place l'activité à la main quand il veut (zéro automatisation rigide).
    addTask(act.title, { duration_minutes: dur, description: act.location || "" });
    const created = (state.tasks || []).find((t) => t.raw_text === act.title);
    const freeSlots = collectAvailableFreeSlots(null);
    if (created && freeSlots.length > 0) {
      const idealSlot = (minNeeded > dur ? freeSlots.find((s) => Number(s.duration_minutes || 0) >= minNeeded) : null) || freeSlots[0];
      openPlaceTaskInGapModal(created.id, idealSlot.start_iso, idealSlot.end_iso, idealSlot.duration_minutes);
    } else {
      showToast(`« ${act.title} » ajoutée à ta liste — place-la quand tu veux.`, "info", 3200);
    }
  }

  function renderTransvillesStatus() {
    const badge = $("settings-transvilles-badge");
    const statusEl = $("settings-transvilles-status");
    const btn = $("btn-update-transvilles");
    const label = $("transvilles-btn-label");
    if (!badge || !statusEl) return;

    const info = state.transvillesStatus;
    if (btn && label) {
      btn.disabled = state.isUpdatingTransvilles;
      label.textContent = state.isUpdatingTransvilles
        ? "Mise à jour Transvilles T1 / T2…"
        : "Mettre à jour les horaires Transvilles T1 / T2";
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
    const stopLabel = t.nearest_tram_stop || info.origin_stop || "Nungesser";
    const rideLabel = t.tram_ride_minutes ?? info.ride_minutes ?? 9;
    const updatedPart = info.updated_at ? ` · Mis à jour : ${info.updated_at.replace("T", " ")}` : "";
    statusEl.textContent =
      `${info.weekday_outbound_count || 0} passages/jour en semaine (${rideLabel} min ${stopLabel} → Mont Houy)${updatedPart}. ` +
      "Bâtiments couverts : Campus Mont Houy (INSA — Claudin Le Jeune, Abel de Pujol, Carpeaux).";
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
    fillSelect($("sel-sleep-start"), TIME_OPTIONS.sleepStart, c.sleep_start);
    fillSelect($("sel-sleep-end"), TIME_OPTIONS.sleepEnd, c.sleep_end);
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
    if ($("input-transport-tram-stop")) $("input-transport-tram-stop").value = t.nearest_tram_stop || "Nungesser";
    if ($("sel-transport-commute-mode")) $("sel-transport-commute-mode").value = t.commute_mode || "tram";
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
      $("sel-drive-provider").value = cfg.last_drive_provider;
    }
    if (Array.isArray(cfg.todo_tasks) && cfg.todo_tasks.length > 0 && state.tasks.length === 0) {
      state.tasks = cfg.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
      renderTasksList();
    }

    $("input-gemini-key").value = cfg.gemini_api_key || "";
    $("settings-model-badge").textContent = cfg.gemini_model || "gemini-3.5-flash-lite";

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
    if ($("input-id-firstname")) $("input-id-firstname").value = ident.first_name || "";
    if ($("input-id-lastname")) $("input-id-lastname").value = ident.last_name || "";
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
    }
  }

  // =========================================================================
  // Thèmes, Presets & Couleurs des catégories
  // =========================================================================

  function hexToRgb(hex) {
    const clean = String(hex || "").replace("#", "");
    if (clean.length !== 6) return [101, 25, 38];
    return [
      parseInt(clean.slice(0, 2), 16),
      parseInt(clean.slice(2, 4), 16),
      parseInt(clean.slice(4, 6), 16),
    ];
  }

  function tintHex(hex, factor = 0.55) {
    const [r, g, b] = hexToRgb(hex);
    const lr = Math.round(r + (255 - r) * factor);
    const lg = Math.round(g + (255 - g) * factor);
    const lb = Math.round(b + (255 - b) * factor);
    return `rgb(${lr}, ${lg}, ${lb})`;
  }

  function shadeHex(hex, factor = 0.32) {
    const [r, g, b] = hexToRgb(hex);
    const dr = Math.round(r * (1 - factor));
    const dg = Math.round(g * (1 - factor));
    const db = Math.round(b * (1 - factor));
    return `rgb(${dr}, ${dg}, ${db})`;
  }

  const CATEGORY_TO_CSS_PREFIX = {
    cours: "course",
    cours_particulier: "dynamic",
    perso: "personal",
    trajet: "commute",
    courses: "courses",
    ia_proposal: "ai",
    routine: "routine",
    soiree: "party",
  };

  function applyThemeAndColors(presetKey, categoryColors) {
    const root = document.documentElement;
    const validKey = (state.themePresets && state.themePresets[presetKey]) ? presetKey : "night-bordeaux";
    const preset = (state.themePresets && state.themePresets[validKey]) || null;
    const isLight = Boolean(preset && preset.mode === "light");

    // Appliquer le thème complet via l'attribut CSS [data-theme="..."] et synchroniser localStorage
    root.setAttribute("data-theme", validKey);
    try {
      window.localStorage.setItem("smartplanner_theme", validKey);
    } catch (_e) {}

    // Nettoyer les éventuels overrides inline d'accent hérités pour laisser [data-theme] piloter la palette
    root.style.removeProperty("--accent");
    root.style.removeProperty("--accent-hover");
    root.style.removeProperty("--accent-soft");
    root.style.removeProperty("--accent-text");

    if (preset) {
      const badge = $("settings-preset-badge");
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
      const bgAlpha = isLight ? 0.16 : 0.16;
      const borderAlpha = isLight ? 0.42 : 0.38;
      root.style.setProperty(`--${cssPrefix}`, hex);
      root.style.setProperty(`--${cssPrefix}-bg`, `rgba(${r}, ${g}, ${b}, ${bgAlpha})`);
      root.style.setProperty(`--${cssPrefix}-border`, `rgba(${r}, ${g}, ${b}, ${borderAlpha})`);
      root.style.setProperty(`--${cssPrefix}-text`, isLight ? shadeHex(hex, 0.34) : tintHex(hex, 0.56));

      const picker = document.querySelector(`.color-picker-input[data-cat-key="${catKey}"]`);
      if (picker && picker.value.toLowerCase() !== hex.toLowerCase()) {
        picker.value = hex;
      }
    });
  }

  // =========================================================================
  // Vue : Courses & Trajet multi-magasins
  // =========================================================================

  // =========================================================================
  // Vue : Rendez-vous externes intelligents & Bannière prioritaire
  // =========================================================================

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
      container.innerHTML = `
        <div class="empty-state">
          <p>Aucune demande de rendez-vous pour le moment.</p>
        </div>
      `;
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
      container.innerHTML = `<div class="empty-state"><p>Aucun créneau proposé pour le moment.</p></div>`;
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

  let _mealSeq = 1;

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

  const GROCERY_AISLE_ORDER = ["Frais", "Épicerie", "Hygiène", "Autre"];

  function classifyGroceryAisle(name, store = "") {
    const low = String(name || "").trim().toLowerCase();
    const st = String(store || "").trim().toLowerCase();
    const hygieneKw = [
      "savon", "shampoing", "shampooing", "gel douche", "dentifrice", "brosse à dents", "brosse a dents",
      "papier toilette", "pq", "sopalin", "essuie-tout", "lessive", "liquide vaisselle", "vaisselle",
      "éponge", "eponge", "déodorant", "deodorant", "coton", "mouchoir", "rasoir", "nettoyant", "javel", "sac poubelle",
    ];
    if (hygieneKw.some((k) => low.includes(k))) return "Hygiène";

    const fraisKw = [
      "lait", "beurre", "yaourt", "fromage", "crème fraîche", "creme fraiche", "crème liquide", "œuf", "oeuf",
      "poulet", "dinde", "viande", "jambon", "steak", "bœuf", "boeuf", "porc", "lardon", "poisson", "saumon",
      "fruit", "légume", "legume", "tomate", "salade", "banane", "pomme", "poire", "orange", "citron", "fraise",
      "carotte", "courgette", "oignon", "ail", "avocat", "champignon", "brocoli", "poivron", "concombre",
      "charcuterie", "surgelé", "surgele", "baguette",
    ];
    if (fraisKw.some((k) => low.includes(k)) || st.includes("otera") || st.includes("picard")) return "Frais";

    const epicerieKw = [
      "pâte", "pate", "riz", "farine", "sucre", "sel", "poivre", "huile", "vinaigre", "sauce", "conserve",
      "café", "cafe", "thé", "the", "chocolat", "biscuit", "gâteau", "gateau", "céréale", "cereale",
      "confiture", "miel", "eau", "jus", "soda", "pain", "épice", "epice", "lentille", "thon", "maïs",
      "chips", "noix", "compote", "avoine", "quinoa", "moutarde", "ketchup",
    ];
    if (epicerieKw.some((k) => low.includes(k))) return "Épicerie";

    return "Autre";
  }

  const GROCERY_HISTORY_KEY = "smartplanner_grocery_history_v1";

  function getGroceryHistoryKey() {
    const pid = state.profileUi && state.profileUi.profile_id;
    return pid && pid !== "default" ? `${GROCERY_HISTORY_KEY}_${pid}` : GROCERY_HISTORY_KEY;
  }

  function loadGroceryHistory() {
    try {
      const raw = window.localStorage.getItem(getGroceryHistoryKey());
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.filter((x) => x && x.name) : [];
    } catch (_e) {
      return [];
    }
  }

  function recordGroceryHistory(name, store, quantity = "") {
    const cleanName = String(name || "").trim();
    const cleanStore = String(store || "").trim();
    const cleanQty = String(quantity || "").trim();
    if (!cleanName) return;
    const key = `${cleanName.toLowerCase()}|${cleanStore.toLowerCase()}`;
    const list = loadGroceryHistory();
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
      window.localStorage.setItem(getGroceryHistoryKey(), JSON.stringify(trimmed));
    } catch (_e) {
      // Ignore storage quota errors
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
      container.innerHTML = `
        <div class="empty-state">
          <p>Ta liste de courses est vide.</p>
        </div>
      `;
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
      container.innerHTML = `
        <div class="empty-state">
          <p>Aucun itinéraire calculé pour le moment.</p>
        </div>
      `;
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

    const personalBox = $("settings-personal-calendars");
    if (personalBox) {
      personalBox.innerHTML = selectableCalendars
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
        .join("");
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
      showToast("Calendrier dédié « EDT INSA / UPHF (SmartPlanner) » créé et sélectionné !", "success", 4500);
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
    navigate("settings", "daily");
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
        const addr = $("input-transport-home-address").value.trim();
        if (addr) transportPayload.home_address = addr;
      }
      if ($("input-transport-tram-stop")) {
        const stop = $("input-transport-tram-stop").value.trim();
        if (stop) transportPayload.nearest_tram_stop = stop;
      }
      if ($("sel-transport-commute-mode")) {
        transportPayload.commute_mode = $("sel-transport-commute-mode").value || "tram";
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

      const payload = {
        ics_url: $("input-ics-url").value.trim(),
        google_personal_calendar_ids: personalIds.length > 0 ? personalIds : ["primary"],
        google_timetable_calendar_ids: timetableIds,
        google_ics_sync_calendar_id: ($("sel-ics-sync-calendar") && $("sel-ics-sync-calendar").value) || "primary",
        auto_sync_ics_to_google: Boolean($("toggle-auto-sync-ics-google") && $("toggle-auto-sync-ics-google").checked),
        gemini_api_key: $("input-gemini-key").value.trim(),
        course_start_grace_minutes: parseInt($("input-course-grace").value || "5", 10),
        constraints: {
          sleep_start: $("sel-sleep-start").value,
          sleep_end: $("sel-sleep-end").value,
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
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderTransportSummary();
      renderTransvillesStatus();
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
      if ($("btn-add-dynamic-rule")) $("btn-add-dynamic-rule").textContent = "+ Ajouter la règle";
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

  async function handleAddPresetLouanne() {
    const preset = (state.profileUi && state.profileUi.recurring_preset) || null;
    const rule = preset
      ? {
          id: `preset-${Date.now().toString(36)}`,
          title: preset.title || "Cours Complétude avec Louanne",
          enabled: true,
          days_of_week: Array.isArray(preset.days_of_week) ? preset.days_of_week : [0],
          duration_minutes: Number(preset.duration_minutes || 60),
          anchor_mode: preset.anchor_mode || "after_last_course",
          offset_minutes: Number(preset.offset_minutes || 0),
          fallback_start_time: preset.fallback_start_time || "17:30",
          location: preset.location || "",
          description: preset.description || "",
        }
      : {
          id: `louanne-${Date.now().toString(36)}`,
          title: "Cours Complétude avec Louanne",
          enabled: true,
          days_of_week: [0],
          duration_minutes: 60,
          anchor_mode: "after_last_course",
          offset_minutes: 30,
          fallback_start_time: "17:30",
          location: "",
          description: "Chaque lundi après le dernier cours ENT (+30 min de trajet)",
        };
    state.dynamicRules.push(rule);
    renderDynamicRulesList();
    await persistDynamicRules();
    showToast(`« ${rule.title} » ajouté aux récurrents !`, "success");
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

  // =========================================================================
  // Écran « Aujourd'hui » : Focus immédiat, Priorités & Agenda épuré
  // =========================================================================

  function isCommuteEvent(ev) {
    if (!ev) return false;
    if (ev.category === "train") return false;
    if (ev.category === "commute") return true;
    const t = String(ev.display_title || ev.title || "");
    if (/\b(sncf|tgv|inoui|ouigo|ter|train|lorraine\s+tgv|lille\s+europe)\b/i.test(t)) return false;
    return /\b(tram|trajet|marche|nungesser|chemin\s+vert|transvilles)\b/i.test(t);
  }

  function extractEventRoomAndIcs(ev) {
    const rawLoc = String(ev.location || "").trim();
    const rawSub = String(ev.subtitle || "").trim();
    const hasIcsMeta = /(enseignement|prof|enseignant|groupe|salle|matière|matiere|type)\s*:/i.test(rawSub)
      || rawSub.includes("\n")
      || rawSub.length > 52;

    let room = rawLoc;
    if (!room && rawSub) {
      const salleMatch = rawSub.match(/salle\s*:\s*([^\n·|;]+)/i);
      if (salleMatch) {
        room = salleMatch[1].trim();
      } else if (!hasIcsMeta) {
        room = rawSub;
      }
    }

    let details = "";
    if (rawSub && (hasIcsMeta || (room && rawSub !== room))) {
      details = rawSub;
    }
    return { room, details };
  }

  function classifyTodoBucket(task, nowDate) {
    const imp = task.importance || "normal";
    if (imp === "high") return "urgent";
    if (task.due_date) {
      const due = new Date(`${task.due_date}T23:59:59`);
      if (!Number.isNaN(due.getTime())) {
        const diffDays = (due.getTime() - nowDate.getTime()) / (1000 * 60 * 60 * 24);
        if (diffDays <= 2) return "urgent";
        if (diffDays <= 7) return "week";
        return "later";
      }
    }
    return imp === "low" ? "later" : "week";
  }

  function formatRelativeMinutes(mins) {
    if (mins <= 1) return "Imminent";
    if (mins < 60) return `Dans ${mins} min`;
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    return m > 0 ? `Dans ${h}h${String(m).padStart(2, "0")}` : `Dans ${h}h`;
  }

  function findCompatibleFreeSlotForTask(task) {
    if (!task) return null;
    const neededDur = getTaskRemainingDuration(task);
    const candidates = (state.upcomingFreeSlots && state.upcomingFreeSlots.length > 0)
      ? state.upcomingFreeSlots
      : (state.nextFreeSlot ? [state.nextFreeSlot] : []);
    for (const slot of candidates) {
      if (!slot || Number(slot.duration_minutes || 0) < neededDur) continue;
      if (task.due_date && /^\d{4}-\d{2}-\d{2}$/.test(String(task.due_date))) {
        const slotDate = String(slot.start_iso || "").slice(0, 10);
        if (slotDate && slotDate > String(task.due_date)) continue;
      }
      return slot;
    }
    return null;
  }

  function renderTodayTodoRowHtml(task, isPrimaryCta, isTopSection) {
    let durHtml = `<span class="task-dur-muted">durée à estimer</span>`;
    if (
      task.remaining_minutes &&
      Number(task.remaining_minutes) > 0 &&
      task.duration_minutes &&
      Number(task.remaining_minutes) < Number(task.duration_minutes)
    ) {
      durHtml = `<span>${escapeHtml(formatDurationCompact(task.remaining_minutes))} rest.</span>`;
    } else if (task.duration_minutes && Number(task.duration_minutes) > 0) {
      durHtml = `<span>${escapeHtml(formatDurationCompact(task.duration_minutes))}</span>`;
    }
    const deadlineBadgeHtml = task.due_date ? renderDeadlineBadgeHtml(task.due_date) : "";
    const descHtml = task.description
      ? `<div class="task-desc-sub">${escapeHtml(task.description)}</div>`
      : "";
    const compatSlot = findCompatibleFreeSlotForTask(task);
    const btnVariant = isPrimaryCta ? "btn-primary" : (isTopSection ? "btn-secondary" : "btn-ghost");
    const ctaBtnHtml = compatSlot
      ? `<button
           class="btn ${btnVariant} btn-sm overview-todo-primary-cta"
           type="button"
           data-overview-action="place-slot"
           data-todo-id="${escapeHtml(task.id)}"
           data-slot-start="${escapeHtml(compatSlot.start_iso)}"
           data-slot-end="${escapeHtml(compatSlot.end_iso)}"
           title="Placer sur ${escapeHtml(formatShortDayNumber(compatSlot.start_iso))} · ${escapeHtml(formatSlotTimeRange(compatSlot))}"
         >Placer</button>`
      : `<button
           class="btn ${btnVariant} btn-sm overview-todo-primary-cta"
           type="button"
           data-overview-action="plan"
           data-todo-id="${escapeHtml(task.id)}"
           title="Ouvrir dans Tâches pour planifier"
         >Planifier</button>`;

    return `
      <div class="overview-todo-item ${isPrimaryCta ? "is-top-priority" : ""}" data-todo-id="${escapeHtml(task.id)}">
        <div class="overview-todo-top">
          <div class="overview-todo-main">
            <div class="overview-todo-title">${escapeHtml(task.raw_text)}</div>
            <div class="overview-todo-meta-line">
              ${durHtml}
              ${deadlineBadgeHtml}
            </div>
            ${descHtml}
          </div>
          ${ctaBtnHtml}
        </div>
        <div class="overview-todo-controls">
          <select class="input input-compact overview-imp-select" data-todo-id="${escapeHtml(task.id)}" title="Importance">
            <option value="high" ${task.importance === "high" ? "selected" : ""}>Haute</option>
            <option value="normal" ${(task.importance || "normal") === "normal" ? "selected" : ""}>Normale</option>
            <option value="low" ${task.importance === "low" ? "selected" : ""}>Basse</option>
          </select>
          <input type="date" class="input input-compact overview-due-input" data-todo-id="${escapeHtml(task.id)}" value="${escapeHtml(task.due_date || "")}" title="Échéance" />
          <button class="btn btn-ghost btn-sm" type="button" data-overview-action="complete" data-todo-id="${escapeHtml(task.id)}" title="Marquer terminée">
            ✓ Terminer
          </button>
        </div>
      </div>
    `;
  }

  function renderOverviewPanel() {
    const todosContainer = $("overview-todos-list");
    const todosTitle = $("overview-todos-title");
    const upcomingContainer = $("overview-upcoming-list");
    const upcomingBadge = $("overview-upcoming-count");
    const focusCard = $("overview-next-slot-card");
    renderOverviewSyncBadge();
    if (!todosContainer || !upcomingContainer) return;

    const nowDate = state.agenda && state.agenda.now_iso ? new Date(state.agenda.now_iso) : new Date();
    const nowMs = nowDate.getTime();
    const todayIso = `${nowDate.getFullYear()}-${String(nowDate.getMonth() + 1).padStart(2, "0")}-${String(nowDate.getDate()).padStart(2, "0")}`;

    const impOrder = { high: 0, normal: 1, low: 2 };
    const pending = (state.tasks || [])
      .filter((t) => !t.completed)
      .slice()
      .sort((a, b) => {
        const ia = impOrder[a.importance || "normal"] ?? 1;
        const ib = impOrder[b.importance || "normal"] ?? 1;
        if (ia !== ib) return ia - ib;
        if (a.due_date && b.due_date) return a.due_date.localeCompare(b.due_date);
        if (a.due_date) return -1;
        if (b.due_date) return 1;
        return 0;
      });

    const upcoming = state.upcoming14dEvents || [];

    // 1. Carte Focus immédiat : Prochain événement confirmé (exclut les propositions non validées)
    if (focusCard) {
      const confirmedUpcoming = upcoming.filter(
        (ev) => ev.status !== "proposed" && ev.item_kind !== "proposal"
      );
      const nextMainEvent = confirmedUpcoming.find((ev) => {
        if (isCommuteEvent(ev)) return false;
        const endMs = ev.end_iso ? new Date(ev.end_iso).getTime() : NaN;
        return Number.isNaN(endMs) || endMs > nowMs;
      }) || confirmedUpcoming[0] || null;

      if (nextMainEvent) {
        const startMs = nextMainEvent.start_iso ? new Date(nextMainEvent.start_iso).getTime() : NaN;
        const endMs = nextMainEvent.end_iso ? new Date(nextMainEvent.end_iso).getTime() : NaN;
        const { room } = extractEventRoomAndIcs(nextMainEvent);
        const isOngoing = !Number.isNaN(startMs) && !Number.isNaN(endMs) && startMs <= nowMs && nowMs < endMs;
        const minsUntil = !Number.isNaN(startMs) ? Math.max(0, Math.round((startMs - nowMs) / 60000)) : null;
        const minsLeft = !Number.isNaN(endMs) ? Math.max(1, Math.round((endMs - nowMs) / 60000)) : null;

        const kicker = isOngoing ? "En cours maintenant" : "Prochain événement";
        const statusPill = isOngoing
          ? `Encore ${minsLeft} min`
          : (minsUntil !== null && minsUntil <= 12 * 60
            ? formatRelativeMinutes(minsUntil)
            : escapeHtml(nextMainEvent.day_label || "À venir"));

        const timeText = `${nextMainEvent.day_label || ""} · ${nextMainEvent.time_label || ""}`.replace(/^ · /, "");

        focusCard.innerHTML = `
          <div class="today-focus-left">
            <span class="today-focus-kicker">${escapeHtml(kicker)}</span>
            <div class="today-focus-title">${escapeHtml(nextMainEvent.display_title || nextMainEvent.title)}</div>
            <div class="today-focus-meta">
              <span class="today-focus-time">${escapeHtml(timeText)}</span>
              ${room ? `<span class="today-focus-room">· ${escapeHtml(room)}</span>` : ""}
            </div>
          </div>
          <div class="today-focus-right">
            <span class="pill pill-neutral">${escapeHtml(statusPill)}</span>
          </div>
        `;
      } else {
        focusCard.innerHTML = `
          <div class="today-focus-left">
            <span class="today-focus-kicker">Prochain créneau</span>
            <div class="today-focus-title">Aucun événement imminent</div>
            <div class="today-focus-meta">Créneau libre disponible — choisis une priorité ci-dessous pour avancer maintenant.</div>
          </div>
          <div class="today-focus-right">
            <span class="pill pill-neutral">Libre</span>
          </div>
        `;
      }
    }

    // 2. Liste unique « Priorités » + info du prochain créneau libre en une ligne dans l'en-tête
    if (todosTitle) todosTitle.textContent = `Priorités (${pending.length})`;
    const nextFreeLine = $("overview-next-free-line");
    if (nextFreeLine) {
      const slot = state.nextFreeSlot;
      if (slot) {
        const range = formatSlotTimeRange(slot);
        const dur = formatDurationCompact(slot.duration_minutes);
        const slotDateIso = String(slot.start_iso || "").slice(0, 10);
        const dayPrefix = (slotDateIso && slotDateIso !== todayIso)
          ? `${formatShortDayNumber(slotDateIso)} · `
          : "";
        nextFreeLine.textContent = `Prochain créneau libre : ${dayPrefix}${range} (${dur})`;
        nextFreeLine.classList.remove("hidden");
      } else {
        nextFreeLine.textContent = "";
        nextFreeLine.classList.add("hidden");
      }
    }

    if (pending.length === 0) {
      todosContainer.innerHTML = `
        <div class="empty-state">
          <p>Rien à faire pour l'instant.</p>
          <button class="btn btn-secondary btn-sm" type="button" data-empty-focus="today-quick-task-input">+ Ajouter une tâche</button>
        </div>
      `;
    } else {
      const topTasks = pending.slice(0, 3);
      const restTasks = pending.slice(3);

      const topHtml = `
        <div class="today-priority-section">
          ${topTasks.map((task, idx) => renderTodayTodoRowHtml(task, idx === 0, true)).join("")}
        </div>
      `;

      let backlogHtml = "";
      if (restTasks.length > 0) {
        const groups = { urgent: [], week: [], later: [] };
        for (const t of restTasks) {
          groups[classifyTodoBucket(t, nowDate)].push(t);
        }
        const groupDefs = [
          { key: "urgent", label: "Urgent" },
          { key: "week", label: "Cette semaine" },
          { key: "later", label: "Plus tard" },
        ];
        const groupsHtml = groupDefs
          .filter((g) => groups[g.key].length > 0)
          .map(
            (g) => `
              <div class="today-priority-group">
                <div class="today-group-heading">${escapeHtml(g.label)} (${groups[g.key].length})</div>
                ${groups[g.key].map((t) => renderTodayTodoRowHtml(t, false, false)).join("")}
              </div>
            `
          )
          .join("");

        backlogHtml = `
          <details class="today-backlog-details">
            <summary class="today-backlog-summary">
              <span>Autres tâches par priorité (${restTasks.length})</span>
            </summary>
            <div class="today-backlog-body">${groupsHtml}</div>
          </details>
        `;
      }

      todosContainer.innerHTML = `${topHtml}${backlogHtml}`;
    }

    // Planche d'idées en vrac (si des idées existent)
    const ideas = state.ideaNotes || [];
    if (ideas.length > 0) {
      const ideasRows = ideas
        .map(
          (note) => `
            <div class="idea-row" data-idea-id="${escapeHtml(note.id)}">
              <span class="idea-text">${escapeHtml(note.text)}</span>
              <div class="idea-actions">
                <button class="btn btn-ghost btn-sm" type="button" data-idea-action="promote" data-idea-id="${escapeHtml(note.id)}" title="Transformer en tâche">En tâche</button>
                <button class="icon-btn danger" type="button" data-idea-action="delete" data-idea-id="${escapeHtml(note.id)}" title="Supprimer">✕</button>
              </div>
            </div>
          `
        )
        .join("");
      todosContainer.insertAdjacentHTML(
        "beforeend",
        `
          <details class="today-ideas-details" open>
            <summary class="today-backlog-summary">
              <span>Idées en vrac (${ideas.length})</span>
            </summary>
            <div class="today-backlog-body">${ideasRows}</div>
          </details>
        `
      );
    }

    // Carte unifiée « À valider »
    renderApprovalsCard();

    // 3. Colonne droite : Agenda du jour (2 lignes propres + détails ICS en accordéon + trajets 28px)
    const nonCommuteCount = upcoming.filter((ev) => !isCommuteEvent(ev) && !ev.is_dismissed).length;
    if (upcomingBadge) {
      upcomingBadge.textContent = `${nonCommuteCount} événement${nonCommuteCount > 1 ? "s" : ""}`;
    }
    if (upcoming.length === 0) {
      upcomingContainer.innerHTML = `
        <div class="empty-state">
          <p>Aucun événement prévu sur les 14 prochains jours.</p>
          <button class="btn btn-secondary btn-sm" type="button" data-empty-nav="settings:agenda">Configurer l'agenda</button>
        </div>
      `;
    } else {
      const chunks = [];
      let lastDayKey = "";
      for (const ev of upcoming) {
        const evDateIso = ev.start_iso ? String(ev.start_iso).slice(0, 10) : "";
        const dayKey = evDateIso || ev.day_label || "";
        if (dayKey && dayKey !== lastDayKey) {
          lastDayKey = dayKey;
          const dayHeading = evDateIso === todayIso
            ? `Aujourd'hui · ${ev.day_label || ""}`.replace(/ · $/, "")
            : (ev.day_label || dayKey);
          chunks.push(`<div class="agenda-day-heading">${escapeHtml(dayHeading)}</div>`);
        }

        if (isCommuteEvent(ev)) {
          const compactTitle = ev.display_title || ev.title || "Trajet";
          const commuteTip = [ev.time_label || "", compactTitle, ev.subtitle || ""].filter(Boolean).join(" · ");
          chunks.push(`
            <div class="commute-compact-line" title="${escapeHtml(commuteTip)}">
              <span class="commute-compact-icon" aria-hidden="true">🚊</span>
              <span class="commute-compact-time">${escapeHtml(ev.time_label || "")}</span>
              <span class="commute-compact-label">· ${escapeHtml(compactTitle)}</span>
            </div>
          `);
          continue;
        }

        if (ev.is_dismissed) {
          const showDismissed = !($("toggle-show-dismissed-courses")) || Boolean($("toggle-show-dismissed-courses").checked);
          if (!showDismissed) continue;
          const ghostMeta = [ev.time_label || "", ev.location || ""].filter(Boolean).join(" · ");
          chunks.push(`
            <div class="overview-event-row cat-${escapeHtml(ev.category || "course")} is-dismissed-course">
              <div class="overview-event-line1">
                <div class="event-title">${escapeHtml(ev.display_title || ev.title)}</div>
                <div class="overview-event-actions dismissed-course-actions">
                  <span class="cancelled-badge">Annulé</span>
                  <button
                    class="btn btn-secondary btn-sm btn-restore-course"
                    type="button"
                    data-action="restore-course"
                    data-dismiss-key="${escapeHtml(ev.dismiss_key)}"
                    data-title="${escapeHtml(ev.title || ev.display_title)}"
                  >Rétablir</button>
                  <button
                    class="btn btn-ghost btn-sm"
                    type="button"
                    data-action="hide-dismissed-course"
                    data-dismiss-key="${escapeHtml(ev.dismiss_key)}"
                    data-title="${escapeHtml(ev.title || ev.display_title)}"
                    title="Masquer complètement de la vue"
                  >Masquer</button>
                </div>
              </div>
              <div class="overview-event-meta">
                <span class="overview-event-room">${escapeHtml(ghostMeta)}</span>
              </div>
            </div>
          `);
          continue;
        }

        const { room, details } = extractEventRoomAndIcs(ev);
        const dismissBtn = ev.can_dismiss && ev.dismiss_key
          ? `<button
               class="btn btn-ghost btn-sm btn-dismiss-course"
               type="button"
               data-action="dismiss-course"
               data-dismiss-key="${escapeHtml(ev.dismiss_key)}"
               data-title="${escapeHtml(ev.title || ev.display_title)}"
               title="Annuler ce cours de l'emploi du temps et libérer le créneau"
             >Annuler ce cours</button>`
          : "";
        const line2Parts = [ev.time_label || ""];
        if (room) line2Parts.push(room);
        const detailsHtml = details
          ? `
              <details class="agenda-ics-details">
                <summary class="agenda-ics-summary">Détails ▾</summary>
                <div class="agenda-ics-body">${escapeHtml(details)}</div>
              </details>
            `
          : "";

        const isProposed = ev.status === "proposed" || ev.item_kind === "proposal";
        const proposedCls = isProposed ? "is-proposed" : "";
        const proposedBadge = isProposed ? `<span class="proposed-badge">Proposé</span>` : "";

        chunks.push(`
          <div class="overview-event-row cat-${escapeHtml(ev.category || "accent")} ${proposedCls}">
            <div class="overview-event-line1">
              <div class="event-title">${escapeHtml(ev.display_title || ev.title)}</div>
              <div class="overview-event-actions">${proposedBadge}${dismissBtn}</div>
            </div>
            <div class="overview-event-meta">
              <span class="overview-event-room">${escapeHtml(line2Parts.filter(Boolean).join(" · "))}</span>
            </div>
            ${detailsHtml}
          </div>
        `);
      }
      upcomingContainer.innerHTML = chunks.join("");
    }
    renderTasksFreeSlots();
  }

  function renderIdeasBoard() {
    const listEl = $("ideas-board-list");
    const titleEl = $("ideas-board-title");
    const tabCount = $("ideas-tab-count");
    const ideas = state.ideaNotes || [];
    if (tabCount) tabCount.textContent = String(ideas.length);
    if (titleEl) titleEl.textContent = `Idées en vrac (${ideas.length})`;
    if (!listEl) return;
    if (ideas.length === 0) {
      listEl.innerHTML = `
        <div class="empty-state">
          <p>Aucune idée enregistrée pour le moment.</p>
          <button class="btn btn-secondary btn-sm" type="button" data-empty-focus="idea-quick-input">+ Noter une idée</button>
        </div>
      `;
      return;
    }
    listEl.innerHTML = ideas
      .map(
        (note) => `
          <div class="idea-row" data-idea-id="${escapeHtml(note.id)}">
            <span class="idea-text">${escapeHtml(note.text)}</span>
            <div class="idea-actions">
              <button class="btn btn-secondary btn-sm" type="button" data-idea-action="promote" data-idea-id="${escapeHtml(note.id)}">Convertir en tâche</button>
              <button class="icon-btn danger" type="button" data-idea-action="delete" data-idea-id="${escapeHtml(note.id)}" title="Supprimer">✕</button>
            </div>
          </div>
        `
      )
      .join("");
  }

  // =========================================================================
  // Carte unifiée « À valider » (Inbox Mobile + Créneaux IA + RDV + Drive)
  // =========================================================================

  const MOBILE_KIND_LABELS = {
    grocery: "Courses",
    event: "Agenda",
    task: "Tâche",
    idea: "Idée",
  };

  function formatMobileInboxSubtitle(item) {
    const parts = [];
    if (item.kind === "grocery") {
      if (item.quantity) parts.push(item.quantity);
      if (item.store) parts.push(item.store);
    } else if (item.kind === "event") {
      if (item.date_iso) parts.push(item.date_iso);
      if (item.start_time) parts.push(item.start_time);
      if (item.duration_minutes) parts.push(`${item.duration_minutes} min`);
    } else if (item.kind === "task") {
      if (item.due_date) parts.push(`Avant le ${item.due_date}`);
      if (item.duration_minutes) parts.push(`~${item.duration_minutes} min`);
    } else if (item.kind === "idea") {
      parts.push("Planche d'idées");
    }
    if (item.raw_text && item.raw_text.toLowerCase() !== String(item.title || "").toLowerCase()) {
      parts.push(`« ${item.raw_text} »`);
    }
    return parts.join(" · ") || item.rationale || "Prêt à être classé.";
  }

  function renderApprovalsCard() {
    const card = $("overview-approvals-card");
    const titleEl = $("overview-approvals-title");
    const listEl = $("overview-approvals-list");
    const confirmAllAiBtn = $("btn-approvals-confirm-all-ai");
    if (!card || !titleEl || !listEl) return;

    const rows = [];
    const mobileItems = state.mobileInbox || [];
    const aiProps = state.proposals || [];
    const proactiveAppts = state.proactiveAppointments || [];
    const showDriveTab = !(state.profileUi && state.profileUi.show_drive_auto_tab === false);
    const driveRem = showDriveTab && state.driveReminder && state.driveReminder.should_remind
      ? state.driveReminder
      : null;

    mobileItems.forEach((item) => {
      const kindLabel = MOBILE_KIND_LABELS[item.kind] || "Tâche";
      const sourceLabel = item.source_label || "Mobile";
      const subText = formatMobileInboxSubtitle(item);
      rows.push(`
        <div class="approval-row" data-mobile-inbox-id="${escapeHtml(item.id)}">
          <div class="approval-main">
            <div class="approval-top-line">
              <span class="approval-source-badge">${escapeHtml(sourceLabel)}</span>
              <span class="approval-kind-tag">${escapeHtml(kindLabel)}</span>
              <span class="approval-title">${escapeHtml(item.title)}</span>
            </div>
            <div class="approval-sub">${escapeHtml(subText)}</div>
          </div>
          <div class="approval-actions">
            <button class="btn btn-secondary btn-sm" type="button" data-approval-action="validate-mobile" data-mobile-id="${escapeHtml(item.id)}">Valider</button>
            <button class="btn btn-ghost btn-sm" type="button" data-approval-action="edit-mobile" data-mobile-id="${escapeHtml(item.id)}">Modifier / Ignorer</button>
          </div>
        </div>
      `);
    });

    aiProps.forEach((prop) => {
      rows.push(`
        <div class="approval-row">
          <div class="approval-main">
            <div class="approval-top-line">
              <span class="approval-kind-tag">Créneau IA</span>
              <span class="approval-title">${escapeHtml(prop.title)}</span>
            </div>
            <div class="approval-sub">${escapeHtml(prop.day_label || "")} · ${escapeHtml(prop.time_range || "")}${prop.rationale ? ` — ${escapeHtml(prop.rationale)}` : ""}</div>
          </div>
          <div class="approval-actions">
            <button class="btn btn-secondary btn-sm" type="button" data-approval-action="confirm-proposal" data-prop-id="${escapeHtml(prop.id)}">Valider</button>
            <button class="btn btn-ghost btn-sm" type="button" data-approval-action="edit-proposal" data-prop-id="${escapeHtml(prop.id)}">Modifier</button>
          </div>
        </div>
      `);
    });

    proactiveAppts.forEach((prop, idx) => {
      rows.push(`
        <div class="approval-row">
          <div class="approval-main">
            <div class="approval-top-line">
              <span class="approval-kind-tag">Rendez-vous</span>
              <span class="approval-title">${escapeHtml(prop.headline || prop.request_title)}</span>
            </div>
            <div class="approval-sub">${escapeHtml(prop.request_title || "")}${prop.provider_name ? ` · ${escapeHtml(prop.provider_name)}` : ""}${prop.rationale ? ` — ${escapeHtml(prop.rationale)}` : ""}</div>
          </div>
          <div class="approval-actions">
            <button class="btn btn-secondary btn-sm" type="button" data-approval-action="confirm-proactive-appt" data-idx="${idx}">Confirmer</button>
            <button class="btn btn-ghost btn-sm" type="button" data-approval-action="other-appt-slot" data-req-id="${escapeHtml(prop.request_id || "")}">Autre créneau</button>
          </div>
        </div>
      `);
    });

    if (driveRem) {
      rows.push(`
        <div class="approval-row">
          <div class="approval-main">
            <div class="approval-top-line">
              <span class="approval-kind-tag">Drive récurrent</span>
              <span class="approval-title">${escapeHtml(driveRem.provider || "Commande Drive")}</span>
            </div>
            <div class="approval-sub">${escapeHtml(driveRem.message || "Panier récurrent prêt à être lancé.")}</div>
          </div>
          <div class="approval-actions">
            <button class="btn btn-secondary btn-sm" type="button" data-approval-action="confirm-drive">Confirmer</button>
            <button class="btn btn-ghost btn-sm" type="button" data-approval-action="edit-drive">Modifier la liste</button>
          </div>
        </div>
      `);
    }

    const totalCount = rows.length;
    titleEl.textContent = `À valider (${totalCount})`;
    if (confirmAllAiBtn) {
      confirmAllAiBtn.classList.toggle("hidden", aiProps.length < 2);
    }
    if (totalCount === 0) {
      card.classList.add("hidden");
      listEl.innerHTML = "";
      return;
    }
    card.classList.remove("hidden");
    listEl.innerHTML = rows.join("");
  }

  async function handleValidateMobileCapture(itemId, overrides = null) {
    try {
      const data = await callApi("validate_mobile_capture", itemId, overrides || {});
      state.mobileInbox = data.mobile_inbox || [];
      if (Array.isArray(data.todo_tasks)) {
        state.tasks = data.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
        renderTasksList();
      }
      if (Array.isArray(data.idea_notes)) {
        state.ideaNotes = data.idea_notes;
        renderIdeasBoard();
      }
      if (Array.isArray(data.grocery_items)) {
        state.groceryItems = data.grocery_items;
        renderGroceryList();
      }
      if (data.agenda) {
        applyAgendaPayload(data.agenda);
      } else {
        renderOverviewPanel();
        renderApprovalsCard();
      }
      const kindMsg = {
        grocery: "Ajouté à ta liste de courses !",
        event: "Événement ajouté à ton agenda !",
        task: "Tâche ajoutée dans « À faire » !",
        idea: "Idée enregistrée dans la planche d'idées !",
      };
      showToast(kindMsg[data.validated_kind] || "Capture mobile validée !", "success", 3200);
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  async function handleDismissMobileCapture(itemId) {
    try {
      const data = await callApi("dismiss_mobile_capture", itemId);
      state.mobileInbox = data.mobile_inbox || [];
      renderApprovalsCard();
      showToast("Capture mobile ignorée.", "info", 2400);
    } catch (err) {
      showToast(err.message, "error", 4500);
    }
  }

  async function handleConfirmSingleProposal(propId) {
    try {
      const data = await callApi("confirm_proposals", [propId]);
      state.proposals = data.remaining_proposals || state.proposals.filter((p) => p.id !== propId);
      if (Array.isArray(data.todo_tasks)) {
        state.tasks = data.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
        renderTasksList();
      }
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderProposalsList();
      renderApprovalsCard();
      showPostConfirmToast(data);
    } catch (err) {
      showToast(err.message, "error", 5500);
    }
  }

  function getTaskRemainingDuration(task) {
    if (!task) return 30;
    if (task.remaining_minutes && Number(task.remaining_minutes) > 0) {
      return Number(task.remaining_minutes);
    }
    if (task.duration_minutes && Number(task.duration_minutes) > 0) {
      return Number(task.duration_minutes);
    }
    return 30;
  }

  function getCompatibleTasksForSlot(slotDurationMinutes, includeLonger = false) {
    const avail = Number(slotDurationMinutes || 0);
    const impOrder = { high: 0, normal: 1, low: 2 };
    return (state.tasks || [])
      .filter((t) => {
        if (t.completed || t.status === "done") return false;
        if (isFixedEventTitle(t.raw_text)) return false;
        const dur = getTaskRemainingDuration(t);
        return includeLonger ? true : dur <= avail;
      })
      .slice()
      .sort((a, b) => {
        if (a.due_date && b.due_date && a.due_date !== b.due_date) {
          return a.due_date.localeCompare(b.due_date);
        }
        if (a.due_date && !b.due_date) return -1;
        if (!a.due_date && b.due_date) return 1;
        const ia = impOrder[a.importance || "normal"] ?? 1;
        const ib = impOrder[b.importance || "normal"] ?? 1;
        return ia - ib;
      });
  }

  function closeFreeSlotPopover() {
    const pop = $("free-slot-popover");
    if (pop) pop.classList.add("hidden");
    state.activeFreeSlotTarget = null;
  }

  function openFreeSlotPopover(anchorEl, startIso, endIso, durationMin, label) {
    const pop = $("free-slot-popover");
    const titleEl = $("free-slot-popover-title");
    const listEl = $("free-slot-popover-list");
    if (!pop || !titleEl || !listEl) return;

    state.activeFreeSlotTarget = { startIso, endIso, durationMin };
    titleEl.textContent = label || `${durationMin} min libres`;

    const allPending = getCompatibleTasksForSlot(durationMin, true);
    const fitting = allPending.filter((t) => getTaskRemainingDuration(t) <= durationMin);
    const longer = allPending.filter((t) => getTaskRemainingDuration(t) > durationMin);
    const ordered = [...fitting, ...longer];

    if (ordered.length === 0) {
      listEl.innerHTML = `<div class="approvals-empty-line">Aucune tâche en attente à placer.</div>`;
    } else {
      listEl.innerHTML = ordered
        .map((t) => {
          const dur = getTaskRemainingDuration(t);
          const isPartial = dur > durationMin;
          const durHint = isPartial
            ? `Placer ${durationMin} min maintenant (reste ${dur - durationMin} min)`
            : `${dur} min`;
          return `
            <button
              class="free-slot-pick-btn"
              type="button"
              data-pick-free-task="${escapeHtml(t.id)}"
            >
              <span>${escapeHtml(t.raw_text)}</span>
              <span class="hint-text">${escapeHtml(durHint)}</span>
            </button>
          `;
        })
        .join("");
    }

    pop.classList.remove("hidden");
    const rect = anchorEl.getBoundingClientRect();
    const popW = 320;
    const left = Math.max(12, Math.min(window.innerWidth - popW - 12, rect.left));
    const top = Math.min(window.innerHeight - 260, rect.bottom + 6);
    pop.style.left = `${left}px`;
    pop.style.top = `${Math.max(12, top)}px`;
  }

  function openPlaceTaskInGapModal(taskId, startIso, endIso, gapDurationMin) {
    const taskObj = (state.tasks || []).find((t) => t.id === taskId);
    if (!taskObj) return;
    closeFreeSlotPopover();

    const bd = $("quick-modal-backdrop");
    const titleEl = $("quick-modal-title");
    const bodyEl = $("quick-modal-body");
    if (!bd || !titleEl || !bodyEl) return;

    let activeStartIso = startIso;
    let activeEndIso = endIso;
    let activeGapDur = Math.max(10, Number(gapDurationMin || 30));
    const isMatteoProfile = Boolean(state.profileUi && state.profileUi.profile_id === "matteo");
    const isMatteoBasicFit = isMatteoProfile && /\bbasic[\s-]?fit\b/i.test(taskObj.raw_text || "");
    const bfCommuteMin = isMatteoBasicFit ? 27 : 0;
    const rawTaskDur = getTaskRemainingDuration(taskObj);
    const taskDur = isMatteoBasicFit && !taskObj.duration_minutes && !taskObj.remaining_minutes ? 70 : rawTaskDur;
    const defaultDur = isMatteoBasicFit ? taskDur : Math.min(taskDur, activeGapDur);

    const toMins = (hhmm) => {
      const [h, m] = String(hhmm || "00:00").split(":").map((n) => parseInt(n, 10) || 0);
      return h * 60 + m;
    };
    const fromMins = (totalM) => {
      const clamped = Math.max(0, Math.min(23 * 60 + 59, totalM));
      const hh = String(Math.floor(clamped / 60)).padStart(2, "0");
      const mm = String(clamped % 60).padStart(2, "0");
      return `${hh}:${mm}`;
    };
    const allSlots = collectAvailableFreeSlots(null).slice(0, 16);
    const slotOptionsHtml = allSlots
      .map((fs) => {
        const isSel = fs.start_iso === activeStartIso ? "selected" : "";
        return `<option value="${escapeHtml(fs.start_iso)}" data-end="${escapeHtml(fs.end_iso)}" data-dur="${escapeHtml(fs.duration_minutes)}" ${isSel}>${escapeHtml(fs.day_label)} · ${escapeHtml(fs.time_label)} (${escapeHtml(fs.duration_label)})</option>`;
      })
      .join("");

    const gapStartHHMM = String(activeStartIso || "").slice(11, 16) || "14:00";
    const gapEndHHMM = String(activeEndIso || "").slice(11, 16) || "15:00";
    const initialStartHHMM =
      isMatteoBasicFit && activeGapDur >= defaultDur + (bfCommuteMin * 2)
        ? fromMins(toMins(gapStartHHMM) + bfCommuteMin)
        : gapStartHHMM;

    titleEl.textContent = `Placer « ${taskObj.raw_text} »`;
    bodyEl.innerHTML = `
      ${allSlots.length > 1 ? `
        <div class="field" style="margin-bottom:8px;">
          <label for="qm-place-slot-select">Créneau libre</label>
          <select id="qm-place-slot-select" class="input">${slotOptionsHtml}</select>
        </div>
      ` : `
        <div class="hint-text" style="margin-bottom:8px;">
          Créneau disponible : ${escapeHtml(gapStartHHMM)} – ${escapeHtml(gapEndHHMM)} (${escapeHtml(activeGapDur)} min)
        </div>
      `}
      <div class="quick-modal-row-2">
        <div class="field">
          <label for="qm-place-start">${isMatteoBasicFit ? "Début de la séance" : "Début"}</label>
          <input type="time" id="qm-place-start" class="input" value="${escapeHtml(initialStartHHMM)}" />
        </div>
        <div class="field">
          <label for="qm-place-dur">Durée (min)</label>
          <input type="number" id="qm-place-dur" class="input" min="10" max="480" step="5" value="${escapeHtml(defaultDur)}" />
        </div>
      </div>
      <div class="btn-group" style="margin-top:8px; flex-wrap:wrap;" id="qm-place-dur-presets">
        <button class="btn btn-ghost btn-sm" type="button" data-dur-preset="30">30 min</button>
        <button class="btn btn-ghost btn-sm" type="button" data-dur-preset="45">45 min</button>
        <button class="btn btn-ghost btn-sm" type="button" data-dur-preset="60">1h</button>
        ${isMatteoBasicFit ? `<button class="btn btn-ghost btn-sm" type="button" data-dur-preset="70">70 min</button>` : ""}
        <button class="btn btn-ghost btn-sm" type="button" data-dur-preset="90">1h30</button>
        <button class="btn btn-ghost btn-sm" type="button" data-dur-preset="120">2h</button>
      </div>
      ${isMatteoBasicFit ? `
        <div class="field" style="margin-top:8px;">
          <label for="qm-place-hevy-note">Entraînement Hevy (optionnel)</label>
          <input type="text" id="qm-place-hevy-note" class="input input-compact" placeholder="Ex : Push A, Pull B, Legs, Upper…" autocomplete="off" />
        </div>
      ` : ""}
      <div class="hint-text" id="qm-place-remaining-note" style="margin-top:8px;"></div>
      <div class="quick-modal-actions">
        <button class="btn btn-ghost" type="button" id="qm-place-cancel">Annuler</button>
        <button class="btn btn-primary" type="button" id="qm-place-confirm">Placer</button>
      </div>
    `;
    bd.classList.remove("hidden");

    const slotSel = bodyEl.querySelector("#qm-place-slot-select");
    const startInp = bodyEl.querySelector("#qm-place-start");
    const durInp = bodyEl.querySelector("#qm-place-dur");
    const hevyInp = bodyEl.querySelector("#qm-place-hevy-note");
    const presetsEl = bodyEl.querySelector("#qm-place-dur-presets");
    const remNote = bodyEl.querySelector("#qm-place-remaining-note");
    const confirmBtn = bodyEl.querySelector("#qm-place-confirm");
    const cancelBtn = bodyEl.querySelector("#qm-place-cancel");

    const refreshSummary = () => {
      const gapStartM = toMins(String(activeStartIso || "").slice(11, 16) || "00:00");
      const gapEndM = toMins(String(activeEndIso || "").slice(11, 16) || "23:59");
      const chosenStartM = toMins(startInp.value);
      const maxInGap = Math.max(0, gapEndM - chosenStartM);
      const rawDur = parseInt(durInp.value, 10);
      const chosenDur = Number.isFinite(rawDur) && rawDur > 0 ? rawDur : defaultDur;
      const exceedsGap =
        (chosenStartM - bfCommuteMin) < gapStartM || (chosenDur + bfCommuteMin) > maxInGap;
      const rem = Math.max(0, taskDur - chosenDur);

      if (isMatteoBasicFit) {
        const depM = chosenStartM - bfCommuteMin;
        const retEndM = chosenStartM + chosenDur + bfCommuteMin;
        const totalMin = chosenDur + (bfCommuteMin * 2);
        const overflowHint = exceedsGap ? " · placement libre (déborde du créneau)" : "";
        remNote.textContent =
          `Aller ${fromMins(depM)}–${startInp.value} (27 min : Chemin Vert → Porte de Paris + 15 min) · ` +
          `Séance ${chosenDur} min · Retour ${fromMins(chosenStartM + chosenDur)}–${fromMins(retEndM)} (27 min) — total ${totalMin} min${overflowHint}.`;
        confirmBtn.textContent = `Placer (${chosenDur} min + trajets)`;
      } else if (exceedsGap) {
        remNote.textContent = `Placement libre (${chosenDur} min à partir de ${startInp.value}) — sans découpage forcé.`;
        confirmBtn.textContent = `Placer ${chosenDur} min`;
      } else if (rem > 0) {
        remNote.textContent = `Il restera ${rem} min à planifier sur cette tâche (elle restera dans la liste).`;
        confirmBtn.textContent = `Placer ${chosenDur} min maintenant`;
      } else {
        remNote.textContent = "";
        confirmBtn.textContent = "Placer";
      }
    };

    if (slotSel) {
      slotSel.addEventListener("change", () => {
        const opt = slotSel.options[slotSel.selectedIndex];
        if (!opt) return;
        activeStartIso = opt.value;
        activeEndIso = opt.dataset.end || activeEndIso;
        activeGapDur = Math.max(10, parseInt(opt.dataset.dur, 10) || activeGapDur);
        const sHHMM = String(activeStartIso).slice(11, 16);
        const nextDur = isMatteoBasicFit ? taskDur : Math.min(taskDur, activeGapDur);
        startInp.value = isMatteoBasicFit && activeGapDur >= nextDur + (bfCommuteMin * 2)
          ? fromMins(toMins(sHHMM) + bfCommuteMin)
          : sHHMM;
        durInp.value = String(nextDur);
        refreshSummary();
      });
    }
    if (presetsEl) {
      presetsEl.addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-dur-preset]");
        if (!btn) return;
        durInp.value = btn.dataset.durPreset;
        refreshSummary();
      });
    }
    refreshSummary();
    startInp.addEventListener("change", refreshSummary);
    durInp.addEventListener("input", refreshSummary);
    cancelBtn.addEventListener("click", closeQuickModal);
    confirmBtn.addEventListener("click", () => {
      const datePart = String(activeStartIso || "").slice(0, 10);
      const tzSuffix = String(activeStartIso || "").slice(19) || "";
      const chosenStartIso = `${datePart}T${startInp.value}:00${tzSuffix}`;
      const chosenDur = Math.max(10, Math.min(480, parseInt(durInp.value, 10) || defaultDur));
      const gapStartM = toMins(String(activeStartIso || "").slice(11, 16) || "00:00");
      const gapEndM = toMins(String(activeEndIso || "").slice(11, 16) || "23:59");
      const chosenStartM = toMins(startInp.value);
      const allowOverflow =
        (chosenStartM - bfCommuteMin) < gapStartM || (chosenDur + bfCommuteMin) > Math.max(0, gapEndM - chosenStartM);
      if (hevyInp) {
        const hevyNote = (hevyInp.value || "").trim();
        if (hevyNote) {
          const baseDesc = String(taskObj.description || "").trim();
          taskObj.description = baseDesc ? `${baseDesc} · Hevy : ${hevyNote}` : `Hevy : ${hevyNote}`;
        }
      }
      closeQuickModal();
      handleAssignTaskToFreeSlot(taskObj.id, chosenStartIso, activeEndIso, chosenDur, allowOverflow);
    });
  }

  async function handleAssignTaskToFreeSlot(taskId, startIso, endIso, durationMinutes = null, allowOverflow = false) {
    const taskObj = (state.tasks || []).find((t) => t.id === taskId) || taskId;
    try {
      const data = await callApi("assign_task_to_free_slot", taskObj, startIso, endIso || "", durationMinutes, allowOverflow);
      if (Array.isArray(data.todo_tasks)) {
        state.tasks = data.todo_tasks.filter((t) => !t.completed).map((t) => ({ ...t }));
      } else {
        state.tasks = (state.tasks || []).filter((t) => t.id !== taskId);
      }
      if (Array.isArray(data.remaining_proposals)) {
        state.proposals = data.remaining_proposals;
      }
      closeFreeSlotPopover();
      if (data.agenda) {
        applyAgendaPayload(data.agenda);
      }
      renderTasksList();
      renderProposalsList();
      renderOverviewPanel();
      const placedId = data.placed_event && data.placed_event.id ? data.placed_event.id : "";
      const placedTitle = data.placed_event && data.placed_event.title ? data.placed_event.title : "";
      const toastMsg = data.toast_label ? `${data.toast_label} ·` : "Tâche placée ·";
      showToast(
        toastMsg,
        "success",
        8000,
        placedId
          ? {
              label: "Annuler",
              onClick: () => handleReturnPlacedTaskToList(placedId, placedTitle),
            }
          : null
      );
    } catch (err) {
      showToast(err.message, "error", 5000);
    }
  }

  async function handleIdeaAction(action, ideaId) {
    try {
      if (action === "delete") {
        const data = await callApi("delete_idea_note", ideaId);
        state.ideaNotes = data.idea_notes || [];
        renderOverviewPanel();
        renderIdeasBoard();
        showToast("Idée supprimée.", "info", 2200);
      } else if (action === "promote") {
        const data = await callApi("promote_idea_to_task", ideaId);
        state.ideaNotes = data.idea_notes || [];
        if (data.task) {
          state.tasks.push(data.task);
        }
        renderTasksList();
        renderOverviewPanel();
        renderIdeasBoard();
        showToast("Idée convertie en tâche dans « À faire » !", "success", 2800);
      }
    } catch (err) {
      showToast(err.message, "error", 4500);
    }
  }

  // =========================================================================
  // Bouton « + » global & Mini-modale d'actions rapides (5 actions)
  // =========================================================================

  function closeGlobalQuickMenu() {
    const menu = $("global-quick-menu");
    const btn = $("btn-global-quick-add");
    if (menu) menu.classList.add("hidden");
    if (btn) btn.setAttribute("aria-expanded", "false");
  }

  function closeQuickModal() {
    const bd = $("quick-modal-backdrop");
    if (bd) bd.classList.add("hidden");
  }

  function openQuickModal(kind, payload = null) {
    closeGlobalQuickMenu();
    const bd = $("quick-modal-backdrop");
    const titleEl = $("quick-modal-title");
    const bodyEl = $("quick-modal-body");
    if (!bd || !titleEl || !bodyEl) return;

    const todayIso = toLocalIsoDate(getNowDateRef());
    const q = (sel) => bodyEl.querySelector(sel);

    if (kind === "edit-proposal" && payload) {
      const prop = payload;
      titleEl.textContent = "Modifier le créneau proposé";
      const startDateVal = prop.start_iso ? String(prop.start_iso).slice(0, 10) : todayIso;
      const startTimeVal = prop.start_iso ? String(prop.start_iso).slice(11, 16) : "14:00";
      const endTimeVal = prop.end_iso ? String(prop.end_iso).slice(11, 16) : "15:00";
      bodyEl.innerHTML = `
        <div class="field">
          <label>Proposition</label>
          <div class="readonly-info-pill">${escapeHtml(prop.title || "")}</div>
        </div>
        <div class="quick-modal-row-3">
          <div class="field">
            <label for="qm-prop-date">Date</label>
            <input type="date" id="qm-prop-date" class="input" value="${escapeHtml(startDateVal)}" />
          </div>
          <div class="field">
            <label for="qm-prop-start">Heure de début</label>
            <input type="time" id="qm-prop-start" class="input" value="${escapeHtml(startTimeVal)}" step="300" />
          </div>
          <div class="field">
            <label for="qm-prop-end">Heure de fin</label>
            <input type="time" id="qm-prop-end" class="input" value="${escapeHtml(endTimeVal)}" step="300" />
          </div>
        </div>
        <div class="quick-modal-footer">
          <button class="btn btn-ghost" type="button" data-qm-close>Annuler</button>
          <button class="btn btn-primary" type="button" id="qm-prop-save">Enregistrer</button>
        </div>
      `;
      bd.classList.remove("hidden");
      q("#qm-prop-save").addEventListener("click", async () => {
        const dVal = q("#qm-prop-date").value;
        const sVal = q("#qm-prop-start").value;
        const eVal = q("#qm-prop-end").value;
        if (!dVal || !sVal || !eVal) {
          showToast("Indique la date, l'heure de début et l'heure de fin.", "warn");
          return;
        }
        const [sh, sm] = sVal.split(":").map((n) => parseInt(n, 10));
        const [eh, em] = eVal.split(":").map((n) => parseInt(n, 10));
        let durMin = (eh * 60 + em) - (sh * 60 + sm);
        if (durMin <= 0) durMin += 24 * 60;
        try {
          const data = await callApi("reschedule_proposal_manual", prop.id, `${dVal}T${sVal}:00`, durMin);
          state.proposals = data.proposed_events || state.proposals;
          if (data.agenda) applyAgendaPayload(data.agenda);
          renderProposalsList();
          renderApprovalsCard();
          closeQuickModal();
          showToast("Créneau proposé mis à jour !", "success", 2600);
        } catch (err) {
          showToast(err.message, "error", 5000);
        }
      });
      q("#qm-prop-start").focus();
      return;
    }

    if (kind === "mobile-capture") {
      titleEl.textContent = "Capture rapide (Inbox mobile IA)";
      bodyEl.innerHTML = `
        <div class="field">
          <label for="qm-mobile-raw">Phrase libre capturée sur mobile</label>
          <input type="text" id="qm-mobile-raw" class="input" placeholder="Ex : ajouter lait à la liste de courses, dentiste jeudi 14h..." autocomplete="off" />
        </div>
        <p class="hint-text">L'IA détecte automatiquement s'il s'agit d'un article de courses, d'un événement, d'une tâche ou d'une idée et l'ajoute dans « À valider ».</p>
        <div class="quick-modal-footer">
          <button class="btn btn-ghost" type="button" data-qm-close>Annuler</button>
          <button class="btn btn-primary" type="button" id="qm-submit-mobile-raw">Trier vers « À valider »</button>
        </div>
      `;
      bd.classList.remove("hidden");
      const rawInp = q("#qm-mobile-raw");
      const submitRaw = async () => {
        const text = (rawInp.value || "").trim();
        if (!text) {
          rawInp.focus();
          return;
        }
        try {
          const data = await callApi("ingest_mobile_capture", text, "Mobile");
          state.mobileInbox = data.mobile_inbox || [];
          renderApprovalsCard();
          closeQuickModal();
          navigate("overview");
          showToast("Capture triée et ajoutée dans « À valider » !", "success", 3000);
        } catch (err) {
          showToast(err.message, "error", 5000);
        }
      };
      q("#qm-submit-mobile-raw").addEventListener("click", submitRaw);
      rawInp.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          submitRaw();
        }
      });
      rawInp.focus();
      return;
    }

    if (kind === "edit-mobile" && payload) {
      titleEl.textContent = "Modifier ou ignorer la capture mobile";
      const item = payload;
      bodyEl.innerHTML = `
        <div class="field">
          <label for="qm-mob-kind">Destination</label>
          <select id="qm-mob-kind" class="input">
            <option value="grocery" ${item.kind === "grocery" ? "selected" : ""}>Liste de courses</option>
            <option value="event" ${item.kind === "event" ? "selected" : ""}>Agenda (événement)</option>
            <option value="task" ${item.kind === "task" ? "selected" : ""}>Tâches à faire</option>
            <option value="idea" ${item.kind === "idea" ? "selected" : ""}>Planche d'idées</option>
          </select>
        </div>
        <div class="field">
          <label for="qm-mob-title">Titre</label>
          <input type="text" id="qm-mob-title" class="input" value="${escapeHtml(item.title || "")}" autocomplete="off" />
        </div>
        <div class="quick-modal-row-3">
          <div class="field">
            <label for="qm-mob-date">Date / Échéance</label>
            <input type="date" id="qm-mob-date" class="input" value="${escapeHtml(item.date_iso || item.due_date || "")}" />
          </div>
          <div class="field">
            <label for="qm-mob-time">Heure (agenda)</label>
            <input type="time" id="qm-mob-time" class="input" value="${escapeHtml(item.start_time || "")}" />
          </div>
          <div class="field">
            <label for="qm-mob-dur">Durée (min)</label>
            <input type="number" id="qm-mob-dur" class="input" min="5" max="480" step="5" value="${escapeHtml(item.duration_minutes || "")}" placeholder="60" />
          </div>
        </div>
        <div class="quick-modal-row-2">
          <div class="field">
            <label for="qm-mob-qty">Quantité (courses)</label>
            <input type="text" id="qm-mob-qty" class="input" value="${escapeHtml(item.quantity || "")}" placeholder="Ex : 1 L, 6 œufs" />
          </div>
          <div class="field">
            <label for="qm-mob-store">Magasin (courses)</label>
            <input type="text" id="qm-mob-store" class="input" value="${escapeHtml(item.store || (state.favoriteStores && state.favoriteStores[0] && state.favoriteStores[0].name) || (state.profileUi && state.profileUi.grocery_default_store) || "E.Leclerc Express")}" />
          </div>
        </div>
        <div class="quick-modal-footer">
          <button class="btn btn-danger-soft" type="button" id="qm-mob-dismiss">Ignorer</button>
          <button class="btn btn-primary" type="button" id="qm-mob-validate">Valider et classer</button>
        </div>
      `;
      bd.classList.remove("hidden");
      q("#qm-mob-dismiss").addEventListener("click", async () => {
        await handleDismissMobileCapture(item.id);
        closeQuickModal();
      });
      q("#qm-mob-validate").addEventListener("click", async () => {
        const chosenKind = q("#qm-mob-kind").value;
        const chosenDate = q("#qm-mob-date").value || null;
        const defaultMobStore =
          (state.favoriteStores && state.favoriteStores[0] && state.favoriteStores[0].name)
            || (state.profileUi && state.profileUi.grocery_default_store)
            || "E.Leclerc Express";
        const overrides = {
          kind: chosenKind,
          title: (q("#qm-mob-title").value || "").trim() || item.title,
          date_iso: chosenKind === "event" ? chosenDate : null,
          due_date: chosenKind === "task" ? chosenDate : null,
          start_time: q("#qm-mob-time").value || null,
          duration_minutes: q("#qm-mob-dur").value ? parseInt(q("#qm-mob-dur").value, 10) : null,
          quantity: (q("#qm-mob-qty").value || "").trim(),
          store: (q("#qm-mob-store").value || "").trim() || defaultMobStore,
        };
        await handleValidateMobileCapture(item.id, overrides);
        closeQuickModal();
      });
      q("#qm-mob-title").focus();
      return;
    }

    if (kind === "task") {
      titleEl.textContent = "Nouvelle tâche rapide";
      bodyEl.innerHTML = `
        <div class="field">
          <label for="qm-task-title">Tâche</label>
          <input type="text" id="qm-task-title" class="input" placeholder="Ex : Relire le TP d'automatique" autocomplete="off" />
        </div>
        <div class="field">
          <label for="qm-task-desc">Description / contrainte (optionnel)</label>
          <input type="text" id="qm-task-desc" class="input" placeholder="Ex : Avant le cours de jeudi" autocomplete="off" />
        </div>
        <div class="quick-modal-row-3">
          <div class="field">
            <label>Échéance</label>
            <div class="deadline-pill-wrap" id="qm-deadline-wrap">
              <button class="deadline-pill" id="qm-deadline-btn" type="button" aria-haspopup="true" aria-expanded="false">
                <span id="qm-deadline-label">Pour le…</span>
                <span class="deadline-pill-clear hidden" id="qm-deadline-clear" title="Effacer">×</span>
              </button>
              <div class="deadline-popover hidden" id="qm-deadline-popover">
                <button class="deadline-opt" type="button" data-qm-preset="today">Aujourd'hui</button>
                <button class="deadline-opt" type="button" data-qm-preset="tomorrow">Demain</button>
                <button class="deadline-opt" type="button" data-qm-preset="weekend">Ce week-end</button>
                <button class="deadline-opt" type="button" data-qm-preset="custom">Choisir une date…</button>
              </div>
              <input type="date" id="qm-task-due" class="deadline-native-input" />
            </div>
          </div>
          <div class="field">
            <label for="qm-task-imp">Importance</label>
            <select id="qm-task-imp" class="input">
              <option value="high">Haute</option>
              <option value="normal" selected>Normale</option>
              <option value="low">Basse</option>
            </select>
          </div>
          <div class="field">
            <label for="qm-task-dur">Durée (min)</label>
            <input type="number" id="qm-task-dur" class="input" min="5" max="480" step="5" placeholder="Auto" />
          </div>
        </div>
        <div class="quick-modal-footer">
          <button class="btn btn-ghost" type="button" data-qm-close>Annuler</button>
          <button class="btn btn-primary" type="button" id="qm-submit-task">Ajouter la tâche</button>
        </div>
      `;
      bd.classList.remove("hidden");
      const inpTitle = q("#qm-task-title");
      const dueInp = q("#qm-task-due");
      const dlBtn = q("#qm-deadline-btn");
      const dlPop = q("#qm-deadline-popover");
      const dlLbl = q("#qm-deadline-label");
      const dlClr = q("#qm-deadline-clear");

      const syncQmDl = () => syncDeadlinePillElement(dueInp, dlLbl, dlClr, dlBtn);
      dlBtn.addEventListener("click", (ev) => {
        if (ev.target === dlClr) {
          dueInp.value = "";
          syncQmDl();
          dlPop.classList.add("hidden");
          return;
        }
        dlPop.classList.toggle("hidden");
      });
      dlPop.addEventListener("click", (ev) => {
        const opt = ev.target.closest("button[data-qm-preset]");
        if (!opt) return;
        const p = opt.dataset.qmPreset;
        dlPop.classList.add("hidden");
        if (p === "custom") {
          if (typeof dueInp.showPicker === "function") dueInp.showPicker();
          else dueInp.focus();
          return;
        }
        dueInp.value = computeDeadlinePresetIso(p);
        syncQmDl();
      });
      dueInp.addEventListener("change", syncQmDl);

      const submitTask = () => {
        const raw = (inpTitle.value || "").trim();
        if (!raw) {
          showToast("Indique un intitulé de tâche.", "warn");
          inpTitle.focus();
          return;
        }
        const durNum = parseInt((q("#qm-task-dur").value || "").trim(), 10);
        addTask(raw, {
          description: (q("#qm-task-desc").value || "").trim(),
          importance: q("#qm-task-imp").value || "normal",
          due_date: (dueInp.value || "").trim() || null,
          duration_minutes: Number.isFinite(durNum) && durNum >= 5 ? durNum : null,
        });
        closeQuickModal();
        showToast(`Tâche « ${raw} » ajoutée.`, "success", 2800);
      };
      q("#qm-submit-task").addEventListener("click", submitTask);
      inpTitle.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); submitTask(); } });
      inpTitle.focus();
      return;
    }

    if (kind === "idea") {
      titleEl.textContent = "Idée en vrac";
      bodyEl.innerHTML = `
        <div class="field">
          <label for="qm-idea-text">Note rapide (planche d'idées)</label>
          <textarea id="qm-idea-text" class="input" rows="3" style="height:auto; padding:10px 12px;" placeholder="Ex : Penser à réviser le chapitre 4, idée de cadeau, projet audio..."></textarea>
        </div>
        <div class="quick-modal-footer">
          <button class="btn btn-ghost" type="button" data-qm-close>Annuler</button>
          <button class="btn btn-primary" type="button" id="qm-submit-idea">Enregistrer l'idée</button>
        </div>
      `;
      bd.classList.remove("hidden");
      const ta = q("#qm-idea-text");
      const submitIdea = async () => {
        const text = (ta.value || "").trim();
        if (!text) {
          showToast("Écris une idée avant d'enregistrer.", "warn");
          ta.focus();
          return;
        }
        try {
          const data = await callApi("add_idea_note", text);
          state.ideaNotes = data.idea_notes || [];
          renderOverviewPanel();
          renderIdeasBoard();
          closeQuickModal();
          showToast("Idée ajoutée à la planche d'idées !", "success", 2600);
        } catch (err) {
          showToast(err.message, "error", 4500);
        }
      };
      q("#qm-submit-idea").addEventListener("click", submitIdea);
      ta.focus();
      return;
    }

    if (kind === "impromptu") {
      titleEl.textContent = "Soirée / imprévu";
      bodyEl.innerHTML = `
        <div class="field">
          <label for="qm-imp-title">Titre</label>
          <input type="text" id="qm-imp-title" class="input" placeholder="Ex : Soirée anniversaire, Dîner imprévu..." autocomplete="off" />
        </div>
        <div class="quick-modal-row-3">
          <div class="field">
            <label for="qm-imp-date">Date</label>
            <input type="date" id="qm-imp-date" class="input" value="${escapeHtml(todayIso)}" />
          </div>
          <div class="field">
            <label for="qm-imp-start">Heure début</label>
            <input type="time" id="qm-imp-start" class="input" value="20:00" />
          </div>
          <div class="field">
            <label for="qm-imp-end">Heure fin</label>
            <input type="time" id="qm-imp-end" class="input" value="23:30" />
          </div>
        </div>
        <label class="task-check-opt">
          <input type="checkbox" id="qm-imp-is-party" checked />
          <span>Appliquer le lendemain de soirée</span>
        </label>
        <div class="quick-modal-footer">
          <button class="btn btn-ghost" type="button" data-qm-close>Annuler</button>
          <button class="btn btn-primary" type="button" id="qm-submit-impromptu">Ajouter au planning</button>
        </div>
      `;
      bd.classList.remove("hidden");
      const titleInp = q("#qm-imp-title");
      const submitImpromptu = async () => {
        const title = (titleInp.value || "").trim();
        const dt = (q("#qm-imp-date").value || "").trim();
        const st = (q("#qm-imp-start").value || "").trim();
        const en = (q("#qm-imp-end").value || "").trim();
        if (!title || !dt || !st || !en) {
          showToast("Renseigne le titre, la date, l'heure de début et l'heure de fin.", "warn");
          return;
        }
        const startIso = `${dt}T${st}:00`;
        let endDateStr = dt;
        if (en <= st) {
          const dObj = new Date(`${dt}T12:00:00`);
          dObj.setDate(dObj.getDate() + 1);
          endDateStr = toLocalIsoDate(dObj);
        }
        const endIso = `${endDateStr}T${en}:00`;
        const isParty = Boolean(q("#qm-imp-is-party").checked);
        try {
          const data = await callApi("add_impromptu_event", title, startIso, endIso, isParty);
          if (Array.isArray(data.proposed_events)) state.proposals = data.proposed_events;
          if (data.agenda) applyAgendaPayload(data.agenda);
          renderProposalsList();
          closeQuickModal();
          const shifted = (data.rescheduled_notices || []).length;
          showToast(
            shifted > 0
              ? `« ${title} » (${st}–${en}) ajouté — ${shifted} tâche(s) décalée(s) !`
              : `« ${title} » (${st}–${en}) ajouté au planning.`,
            "success",
            4800
          );
        } catch (err) {
          showToast(err.message, "error", 5500);
        }
      };
      q("#qm-submit-impromptu").addEventListener("click", submitImpromptu);
      titleInp.focus();
      return;
    }

    if (kind === "event") {
      titleEl.textContent = "Nouvel événement";
      bodyEl.innerHTML = `
        <div class="field">
          <label for="qm-ev-title">Titre</label>
          <input type="text" id="qm-ev-title" class="input" placeholder="Ex : Réunion, Sport, Dentiste..." autocomplete="off" />
        </div>
        <div class="quick-modal-row-3">
          <div class="field">
            <label for="qm-ev-date">Date</label>
            <input type="date" id="qm-ev-date" class="input" value="${escapeHtml(todayIso)}" />
          </div>
          <div class="field">
            <label for="qm-ev-start">Heure début</label>
            <input type="time" id="qm-ev-start" class="input" value="14:00" />
          </div>
          <div class="field">
            <label for="qm-ev-end">Heure fin</label>
            <input type="time" id="qm-ev-end" class="input" value="15:00" />
          </div>
        </div>
        <div class="quick-modal-footer">
          <button class="btn btn-ghost" type="button" data-qm-close>Annuler</button>
          <button class="btn btn-primary" type="button" id="qm-submit-ev">Ajouter l'événement</button>
        </div>
      `;
      bd.classList.remove("hidden");
      const titleInp = q("#qm-ev-title");
      const submitEv = async () => {
        const title = (titleInp.value || "").trim();
        const dt = (q("#qm-ev-date").value || "").trim();
        const st = (q("#qm-ev-start").value || "").trim();
        const en = (q("#qm-ev-end").value || "").trim();
        if (!title || !dt || !st || !en) {
          showToast("Renseigne le titre, la date, l'heure de début et l'heure de fin.", "warn");
          return;
        }
        let endDateStr = dt;
        if (en <= st) {
          const dObj = new Date(`${dt}T12:00:00`);
          dObj.setDate(dObj.getDate() + 1);
          endDateStr = toLocalIsoDate(dObj);
        }
        try {
          const data = await callApi("add_impromptu_event", title, `${dt}T${st}:00`, `${endDateStr}T${en}:00`, false);
          if (Array.isArray(data.proposed_events)) state.proposals = data.proposed_events;
          if (data.agenda) applyAgendaPayload(data.agenda);
          renderProposalsList();
          closeQuickModal();
          showToast(`Événement « ${title} » (${st}–${en}) ajouté au planning !`, "success", 3600);
        } catch (err) {
          showToast(err.message, "error", 5000);
        }
      };
      q("#qm-submit-ev").addEventListener("click", submitEv);
      titleInp.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); submitEv(); } });
      titleInp.focus();
      return;
    }

    if (kind === "dismiss-course") {
      titleEl.textContent = "Cours à annuler";
      const dismissible = (state.upcoming14dEvents || [])
        .filter((ev) => ev.can_dismiss && ev.dismiss_key)
        .slice(0, 14);
      if (dismissible.length === 0) {
        bodyEl.innerHTML = `
          <div class="empty-state"><p>Aucun cours ENT à venir à annuler.</p></div>
          <div class="quick-modal-footer">
            <button class="btn btn-secondary" type="button" data-qm-close>Fermer</button>
          </div>
        `;
      } else {
        bodyEl.innerHTML = `
          <div class="quick-course-pick-list" id="qm-course-list">
            ${dismissible
              .map(
                (ev) => `
                  <div class="quick-course-pick-row">
                    <div>
                      <div class="overview-todo-title">${escapeHtml(ev.display_title || ev.title)}</div>
                      <div class="hint-text">${escapeHtml(ev.day_label)} · ${escapeHtml(ev.time_label)}</div>
                    </div>
                    <button
                      class="btn btn-ghost btn-sm"
                      type="button"
                      data-qm-dismiss-key="${escapeHtml(ev.dismiss_key)}"
                      data-qm-dismiss-title="${escapeHtml(ev.title || ev.display_title)}"
                    >Annuler ce cours</button>
                  </div>
                `
              )
              .join("")}
          </div>
          <div class="quick-modal-footer">
            <button class="btn btn-ghost" type="button" data-qm-close>Fermer</button>
          </div>
        `;
        q("#qm-course-list").addEventListener("click", async (ev) => {
          const btn = ev.target.closest("button[data-qm-dismiss-key]");
          if (!btn) return;
          await handleDismissIcsCourse(btn.dataset.qmDismissKey, btn.dataset.qmDismissTitle || "");
          closeQuickModal();
        });
      }
      bd.classList.remove("hidden");
      return;
    }

    if (kind === "grocery") {
      titleEl.textContent = "Article de courses";
      bodyEl.innerHTML = `
        <div class="field">
          <label for="qm-groc-name">Nom de l'article</label>
          <input type="text" id="qm-groc-name" class="input" placeholder="Ex : Lait demi-écrémé, Pâtes, Savon..." autocomplete="off" />
        </div>
        <div class="field">
          <label for="qm-groc-aisle">Rayon</label>
          <select id="qm-groc-aisle" class="input">
            <option value="">Auto (détection intelligente)</option>
            <option value="Frais">Frais</option>
            <option value="Épicerie">Épicerie</option>
            <option value="Hygiène">Hygiène</option>
            <option value="Autre">Autre</option>
          </select>
        </div>
        <div class="quick-modal-footer">
          <button class="btn btn-ghost" type="button" data-qm-close>Annuler</button>
          <button class="btn btn-primary" type="button" id="qm-submit-groc">Ajouter aux courses</button>
        </div>
      `;
      bd.classList.remove("hidden");
      const nameInp = q("#qm-groc-name");
      const submitGroc = () => {
        const cleanName = (nameInp.value || "").trim();
        if (!cleanName) {
          showToast("Indique un nom d'article.", "warn");
          nameInp.focus();
          return;
        }
        const defaultQuickStore =
          (state.favoriteStores && state.favoriteStores[0] && state.favoriteStores[0].name)
            || (state.profileUi && state.profileUi.grocery_default_store)
            || "E.Leclerc Express";
        const chosenAisle = q("#qm-groc-aisle").value || classifyGroceryAisle(cleanName, defaultQuickStore);
        state.groceryItems.push({
          id: `g-${_grocerySeq++}`,
          name: cleanName,
          store: defaultQuickStore,
          quantity: "",
          aisle: chosenAisle,
          checked: false,
        });
        renderGroceryList();
        persistGroceryItemsAsync();
        closeQuickModal();
        showToast(`« ${cleanName} » ajouté au rayon ${chosenAisle} !`, "success", 2800);
      };
      q("#qm-submit-groc").addEventListener("click", submitGroc);
      nameInp.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); submitGroc(); } });
      nameInp.focus();
      return;
    }

    if (kind === "recurring") {
      const recPreset = (state.profileUi && state.profileUi.recurring_preset) || {
        button_label: "+ Cours Complétude avec Louanne (Lun +30m)",
        title: "Cours Complétude avec Louanne",
        days_of_week: [0],
        duration_minutes: 60,
        anchor_mode: "after_last_course",
        offset_minutes: 30,
        fallback_start_time: "17:30",
      };
      const recPlaceholder = (state.profileUi && state.profileUi.recurring_title_placeholder) || "Ex : Cours Complétude avec Louanne";
      titleEl.textContent = "Nouveau créneau récurrent";
      bodyEl.innerHTML = `
        <div class="btn-group" style="justify-content:space-between;">
          <span class="hint-text">Actif en local dans Semaine (sans Google requis)</span>
          <button class="btn btn-secondary btn-sm" type="button" id="qm-rec-preset-louanne">${escapeHtml(recPreset.button_label)}</button>
        </div>
        <div class="field">
          <label for="qm-rec-title">Titre</label>
          <input type="text" id="qm-rec-title" class="input" placeholder="${escapeHtml(recPlaceholder)}" autocomplete="off" />
        </div>
        <div class="field">
          <label>Jours</label>
          <div class="weekday-picker" id="qm-rec-days">
            <button class="weekday-chip active" type="button" data-day="0">Lun</button>
            <button class="weekday-chip" type="button" data-day="1">Mar</button>
            <button class="weekday-chip" type="button" data-day="2">Mer</button>
            <button class="weekday-chip" type="button" data-day="3">Jeu</button>
            <button class="weekday-chip" type="button" data-day="4">Ven</button>
            <button class="weekday-chip" type="button" data-day="5">Sam</button>
            <button class="weekday-chip" type="button" data-day="6">Dim</button>
          </div>
        </div>
        <div class="quick-modal-row-2">
          <div class="field">
            <label for="qm-rec-anchor">Ancrage horaire</label>
            <select id="qm-rec-anchor" class="input">
              <option value="after_last_course" selected>Après le dernier cours</option>
              <option value="fixed_time">Heure fixe</option>
            </select>
          </div>
          <div class="field">
            <label for="qm-rec-offset">Décalage (min)</label>
            <input type="number" id="qm-rec-offset" class="input" min="0" max="240" step="5" value="30" />
          </div>
        </div>
        <div class="quick-modal-row-2">
          <div class="field">
            <label for="qm-rec-dur">Durée (min)</label>
            <input type="number" id="qm-rec-dur" class="input" min="15" max="480" step="15" value="60" />
          </div>
          <div class="field">
            <label for="qm-rec-fallback">Repli si aucun cours (HH:MM)</label>
            <input type="text" id="qm-rec-fallback" class="input" value="17:30" />
          </div>
        </div>
        <div class="quick-modal-footer">
          <button class="btn btn-ghost" type="button" data-qm-close>Annuler</button>
          <button class="btn btn-primary" type="button" id="qm-submit-rec">Enregistrer la règle</button>
        </div>
      `;
      bd.classList.remove("hidden");
      const titleInp = q("#qm-rec-title");
      q("#qm-rec-days").addEventListener("click", (ev) => {
        const chip = ev.target.closest(".weekday-chip");
        if (chip) chip.classList.toggle("active");
      });
      q("#qm-rec-preset-louanne").addEventListener("click", () => {
        titleInp.value = recPreset.title;
        q("#qm-rec-anchor").value = recPreset.anchor_mode || "after_last_course";
        q("#qm-rec-offset").value = String(recPreset.offset_minutes ?? 30);
        q("#qm-rec-dur").value = String(recPreset.duration_minutes ?? 60);
        q("#qm-rec-fallback").value = recPreset.fallback_start_time || "17:30";
        const presetDays = new Set((recPreset.days_of_week || [0]).map((d) => String(d)));
        q("#qm-rec-days").querySelectorAll(".weekday-chip").forEach((c) => {
          c.classList.toggle("active", presetDays.has(c.dataset.day));
        });
      });
      q("#qm-submit-rec").addEventListener("click", async () => {
        const title = (titleInp.value || "").trim();
        if (!title) {
          showToast("Indique un titre pour la règle récurrente.", "warn");
          titleInp.focus();
          return;
        }
        const days = Array.from(q("#qm-rec-days").querySelectorAll(".weekday-chip.active"))
          .map((b) => parseInt(b.dataset.day, 10))
          .filter((n) => !Number.isNaN(n));
        if (days.length === 0) {
          showToast("Sélectionne au moins un jour.", "warn");
          return;
        }
        state.dynamicRules.push({
          id: `dyn-${Date.now().toString(36)}`,
          title,
          enabled: true,
          days_of_week: days,
          duration_minutes: Math.max(15, parseInt(q("#qm-rec-dur").value, 10) || 60),
          anchor_mode: q("#qm-rec-anchor").value || "after_last_course",
          offset_minutes: Math.max(0, parseInt(q("#qm-rec-offset").value, 10) || 0),
          fallback_start_time: (q("#qm-rec-fallback").value || "").trim() || "17:30",
          location: "",
          description: "",
        });
        renderDynamicRulesList();
        await persistDynamicRules();
        closeQuickModal();
        showToast(`Règle récurrente « ${title} » ajoutée au planning !`, "success", 3200);
      });
      titleInp.focus();
      return;
    }

    if (kind === "appointment") {
      const apptPh = (state.profileUi && state.profileUi.appointment_placeholder) || "Ex : Coiffeur, Esthéticienne, Dentiste...";
      const provPh = (state.profileUi && state.profileUi.appointment_provider_placeholder) || "Ex : Institut Valenciennes";
      titleEl.textContent = "Demander un rendez-vous";
      bodyEl.innerHTML = `
        <div class="field">
          <label for="qm-appt-title">Intitulé du RDV</label>
          <input type="text" id="qm-appt-title" class="input" placeholder="${escapeHtml(apptPh)}" autocomplete="off" />
        </div>
        <div class="quick-modal-row-2">
          <div class="field">
            <label for="qm-appt-dur">Durée (min)</label>
            <input type="number" id="qm-appt-dur" class="input" min="15" max="240" step="5" value="45" />
          </div>
          <div class="field">
            <label for="qm-appt-provider">Prestataire (optionnel)</label>
            <input type="text" id="qm-appt-provider" class="input" placeholder="${escapeHtml(provPh)}" autocomplete="off" />
          </div>
        </div>
        <div class="quick-modal-footer">
          <button class="btn btn-ghost" type="button" data-qm-close>Annuler</button>
          <button class="btn btn-primary" type="button" id="qm-submit-appt">Enregistrer le RDV</button>
        </div>
      `;
      bd.classList.remove("hidden");
      const titleInp = q("#qm-appt-title");
      const submitAppt = async () => {
        const title = (titleInp.value || "").trim();
        const dur = Math.max(15, parseInt(q("#qm-appt-dur").value, 10) || 45);
        const provider = (q("#qm-appt-provider").value || "").trim();
        if (!title) {
          showToast("Indique un intitulé de rendez-vous.", "warn");
          titleInp.focus();
          return;
        }
        const req = {
          title,
          provider_name: provider,
          duration_minutes: dur,
          target_window_days: 14,
          min_gap_before_next_event_minutes: 60,
          preferred_time_range: ["09:30", "18:30"],
          no_courses_same_day: true,
        };
        try {
          const data = await callApi("save_appointment_requests", [...(state.appointmentRequests || []), req]);
          state.appointmentRequests = data.appointment_requests || [];
          renderAppointmentRequests();
          await refreshAgenda(true);
          closeQuickModal();
          showToast(`Demande « ${title} » (${dur} min) enregistrée !`, "success", 3500);
        } catch (err) {
          showToast(err.message, "error", 5000);
        }
      };
      q("#qm-submit-appt").addEventListener("click", submitAppt);
      titleInp.focus();
    }
  }

  async function handleScheduleTaskNow(taskId) {
    const target = state.tasks.find((t) => t.id === taskId);
    if (!target) return;
    try {
      const data = await callApi("schedule_task_now", target);
      state.tasks = state.tasks.filter((t) => t.id !== taskId);
      if (data.agenda) applyAgendaPayload(data.agenda);
      renderTasksList();
      renderOverviewPanel();
      const extra = data.pushed_to_google ? " (ajouté sur Google Agenda)" : " (ajouté sur ton planning local)";
      showToast(`${data.message || "Tâche placée !"}${extra}`, "success", 4800);
    } catch (err) {
      showToast(err.message, "error", 6000);
    }
  }

  // =========================================================================
  // Propositions proactives de RDV & réservation assistée
  // =========================================================================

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
      container.innerHTML = `<div class="empty-state"><p>Aucun article récurrent pour le moment.</p></div>`;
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

  async function handleRestoreDefaultKey() {
    try {
      const data = await callApi("restore_default_gemini_key");
      $("input-gemini-key").value = data.gemini_api_key || "";
      if (data.gemini_api_key) {
        await handleSaveSettings({ auto: true });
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
    $("sidebar-status-card").addEventListener("click", () => navigate("settings", "agenda"));
    if ($("btn-switch-profile")) {
      $("btn-switch-profile").addEventListener("click", () => openProfilePickerModal(true));
    }
    if ($("btn-profile-modal-close")) {
      $("btn-profile-modal-close").addEventListener("click", closeProfilePickerModal);
    }
    if ($("profile-launch-backdrop")) {
      $("profile-launch-backdrop").addEventListener("click", (ev) => {
        if (ev.target === $("profile-launch-backdrop")) {
          closeProfilePickerModal();
        }
      });
    }
    if ($("profile-picker-grid")) {
      $("profile-picker-grid").addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-profile-id]");
        if (btn && btn.dataset.profileId) {
          handleSwitchProfile(btn.dataset.profileId);
        }
      });
    }
    $("btn-planning-open-settings").addEventListener("click", () => navigate("settings", "agenda"));
    $("btn-refresh-agenda").addEventListener("click", () => refreshAgenda(false));

    // Actions des états vides compacts (1 phrase + 1 bouton)
    document.addEventListener("click", (ev) => {
      const focusBtn = ev.target.closest("button[data-empty-focus]");
      if (focusBtn) {
        const target = document.getElementById(focusBtn.dataset.emptyFocus);
        if (target) target.focus();
        return;
      }
      const clickBtn = ev.target.closest("button[data-empty-click]");
      if (clickBtn) {
        const target = document.getElementById(clickBtn.dataset.emptyClick);
        if (target) target.click();
        return;
      }
      const navBtn = ev.target.closest("button[data-empty-nav]");
      if (navBtn) {
        const [viewKey, subKey] = String(navBtn.dataset.emptyNav || "").split(":");
        if (viewKey) navigate(viewKey, subKey || null);
      }
    });

    // Vue Tâches & IA
    $("btn-add-task").addEventListener("click", () => {
      const inp = $("task-input");
      addTask(inp.value);
      inp.value = "";
      inp.focus();
    });
    $("task-input").addEventListener("input", updateTaskActionButtons);
    $("task-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        addTask(ev.target.value);
        ev.target.value = "";
        updateTaskActionButtons();
      }
    });
    document.querySelectorAll("#task-duration-pills .dur-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        document.querySelectorAll("#task-duration-pills .dur-pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        $("task-duration-input").value = pill.dataset.dur || "";
      });
    });
    document.querySelectorAll("#task-weekday-pills .dur-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        document.querySelectorAll("#task-weekday-pills .dur-pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
      });
    });
    $("task-duration-input").addEventListener("input", () => {
      const val = $("task-duration-input").value.trim();
      document.querySelectorAll("#task-duration-pills .dur-pill").forEach((p) => {
        p.classList.toggle("active", (p.dataset.dur || "") === val);
      });
    });
    $("task-cognitive-load").addEventListener("change", (ev) => {
      if (ev.target.value === "heavy") {
        $("task-avoid-after-courses").checked = true;
      }
    });
    if ($("task-examples-bar")) {
      $("task-examples-bar").addEventListener("click", (ev) => {
        const chip = ev.target.closest(".chip[data-example]");
        if (chip) addTask(chip.dataset.example, {});
      });
    } else {
      document.querySelectorAll(".chip:not(.grocery-chip):not(.meal-chip)").forEach((chip) => {
        chip.addEventListener("click", () => addTask(chip.dataset.example, {}));
      });
    }
    if ($("profile-flexible-activities")) {
      $("profile-flexible-activities").addEventListener("click", (ev) => {
        const chip = ev.target.closest(".flexible-activity-chip[data-flex-id]");
        if (chip) handlePickFlexibleActivity(chip.dataset.flexId);
      });
    }
    $("btn-clear-tasks").addEventListener("click", () => {
      state.tasks = [];
      state.editingTaskId = null;
      renderTasksList();
      renderOverviewPanel();
      persistTodoTasks();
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
        const descInp = document.querySelector(`.task-edit-desc-input[data-id="${id}"]`);
        commitEditTask(id, inp ? inp.value : "", descInp ? descInp.value : null);
      }
    });
    $("tasks-list-container").addEventListener("keydown", (ev) => {
      if (ev.target.classList.contains("task-edit-input") || ev.target.classList.contains("task-edit-desc-input")) {
        const tid = ev.target.dataset.id;
        if (ev.key === "Enter") {
          const inp = document.querySelector(`.task-edit-input[data-id="${tid}"]`);
          const descInp = document.querySelector(`.task-edit-desc-input[data-id="${tid}"]`);
          commitEditTask(tid, inp ? inp.value : "", descInp ? descInp.value : null);
        } else if (ev.key === "Escape") {
          state.editingTaskId = null;
          renderTasksList();
        }
      }
    });

    $("btn-generate-ai").addEventListener("click", handleGenerateAi);
    if ($("btn-generate-local")) {
      $("btn-generate-local").addEventListener("click", handleGenerateLocal);
    }
    if ($("btn-cancel-ai")) {
      $("btn-cancel-ai").addEventListener("click", handleCancelAiToFastMode);
    }
    $("btn-confirm-proposals").addEventListener("click", handleConfirmProposals);
    if ($("ai-summary-banner")) {
      $("ai-summary-banner").addEventListener("click", (ev) => {
        if (ev.target.closest('button[data-action="retry-ai"]')) {
          handleGenerateAi();
        }
      });
    }

    // Délégation cases à cocher et bouton Reporter des propositions IA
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
    $("proposals-list-container").addEventListener("click", (ev) => {
      const btn = ev.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;
      const pid = btn.dataset.propId;
      if (action === "confirm-proposal") {
        ev.preventDefault();
        ev.stopPropagation();
        handleConfirmSingleProposal(pid);
      } else if (action === "reject-proposal") {
        ev.preventDefault();
        ev.stopPropagation();
        handleRejectProposal(pid);
      } else if (action === "postpone-proposal") {
        ev.preventDefault();
        ev.stopPropagation();
        handlePostponeItem(pid, "proposal");
      } else if (action === "edit-proposal-time") {
        ev.preventDefault();
        ev.stopPropagation();
        state.editingProposalId = state.editingProposalId === pid ? null : pid;
        renderProposalsList();
      } else if (action === "cancel-proposal-time") {
        ev.preventDefault();
        ev.stopPropagation();
        state.editingProposalId = null;
        renderProposalsList();
      } else if (action === "save-proposal-time") {
        ev.preventDefault();
        ev.stopPropagation();
        const editor = btn.closest(".proposal-time-editor");
        const dateVal = editor ? editor.querySelector(".prop-edit-date").value : "";
        const timeVal = editor ? editor.querySelector(".prop-edit-time").value : "";
        handleSaveManualProposalTime(pid, dateVal, timeVal);
      }
    });

    // Sélecteur de rythme hebdomadaire (Relax / Équilibré / Productive)
    document.querySelectorAll("#work-intensity-pills .intensity-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        if (pill.dataset.intensity) handleSetWorkIntensity(pill.dataset.intensity);
      });
    });

    $("btn-toggle-all-proposals").addEventListener("click", () => {
      if (state.proposals.length === 0) return;
      const allChecked = state.proposals.every((p) => p.selected);
      state.proposals = state.proposals.map((p) => ({ ...p, selected: !allChecked }));
      renderProposalsList();
    });

    // Vue Planning hebdomadaire (Lundi → Dimanche + navigation semaines + Reporter + Imprévu)
    $("toggle-extra-constraints").addEventListener("change", () => {
      renderWeekGrid();
    });
    if ($("toggle-show-dismissed-courses")) {
      $("toggle-show-dismissed-courses").addEventListener("change", () => {
        const checked = Boolean($("toggle-show-dismissed-courses").checked);
        renderWeekGrid();
        renderOverviewPanel();
        callApi("set_show_dismissed_courses", checked).catch(() => {});
      });
    }
    if ($("toggle-show-all-free-slots")) {
      $("toggle-show-all-free-slots").addEventListener("change", () => {
        renderWeekGrid();
      });
    }
    $("btn-week-prev").addEventListener("click", () => handleChangeWeek(state.weekOffset - 1));
    $("btn-week-today").addEventListener("click", () => handleChangeWeek(0));
    $("btn-week-next").addEventListener("click", () => handleChangeWeek(state.weekOffset + 1));
    $("btn-planning-sync-dynamic").addEventListener("click", handleSyncDynamicRules);
    if ($("btn-planning-permanent-rules")) {
      $("btn-planning-permanent-rules").addEventListener("click", openPermanentRulesSettings);
    }
    if ($("btn-add-impromptu")) {
      $("btn-add-impromptu").addEventListener("click", handleAddImpromptuEvent);
    }
    if ($("impromptu-title-input")) {
      $("impromptu-title-input").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          handleAddImpromptuEvent();
        }
      });
    }
    // Panneau latéral repliable sur Semaine
    if ($("btn-toggle-week-drawer")) {
      $("btn-toggle-week-drawer").addEventListener("click", () => {
        const isHidden = $("planning-side-drawer") && $("planning-side-drawer").classList.contains("hidden");
        setWeekDrawerOpen(isHidden, true);
      });
    }
    if ($("btn-close-week-drawer")) {
      $("btn-close-week-drawer").addEventListener("click", () => setWeekDrawerOpen(false, true));
    }

    $("week-grid").addEventListener("click", (ev) => {
      const freeBtn = ev.target.closest("button[data-free-slot-start]");
      if (freeBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        closeAllEventMenus();
        openFreeSlotPopover(
          freeBtn,
          freeBtn.dataset.freeSlotStart,
          freeBtn.dataset.freeSlotEnd,
          parseInt(freeBtn.dataset.freeSlotDur || "30", 10),
          freeBtn.dataset.freeSlotLabel || ""
        );
        return;
      }
      const moreBtn = ev.target.closest('button[data-action="toggle-event-menu"]');
      if (moreBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        const wrap = moreBtn.closest(".event-more-wrap");
        const menu = wrap ? wrap.querySelector(".event-more-menu") : null;
        const wasOpen = wrap && wrap.classList.contains("is-open");
        closeAllEventMenus();
        if (wrap && menu && !wasOpen) {
          wrap.classList.add("is-open");
          menu.classList.remove("hidden");
        }
        return;
      }
      const restoreBtn = ev.target.closest('button[data-action="restore-course"]');
      if (restoreBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        handleRestoreSingleIcsCourse(restoreBtn.dataset.dismissKey, restoreBtn.dataset.title || "");
        return;
      }
      const hideDismissedBtn = ev.target.closest('button[data-action="hide-dismissed-course"]');
      if (hideDismissedBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        handleHideDismissedIcsCourse(hideDismissedBtn.dataset.dismissKey, hideDismissedBtn.dataset.title || "");
        return;
      }
      const dismissBtn = ev.target.closest('button[data-action="dismiss-course"]');
      if (dismissBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        closeAllEventMenus();
        handleDismissIcsCourse(dismissBtn.dataset.dismissKey, dismissBtn.dataset.title || "");
        return;
      }
      const dismissSeriesBtn = ev.target.closest('button[data-action="dismiss-course-series"]');
      if (dismissSeriesBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        closeAllEventMenus();
        handleDismissIcsCourse(dismissSeriesBtn.dataset.seriesKey, dismissSeriesBtn.dataset.title || "");
        return;
      }
      const confirmPropBtn = ev.target.closest('button[data-action="confirm-proposal-from-week"]');
      if (confirmPropBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        closeAllEventMenus();
        handleConfirmSingleProposal(confirmPropBtn.dataset.propId);
        return;
      }
      const editPropBtn = ev.target.closest('button[data-action="edit-proposal-from-week"]');
      if (editPropBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        closeAllEventMenus();
        const prop = (state.proposals || []).find((p) => p.id === editPropBtn.dataset.propId);
        if (prop) openQuickModal("edit-proposal", prop);
        return;
      }
      const rejectPropBtn = ev.target.closest('button[data-action="reject-proposal-from-week"]');
      if (rejectPropBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        closeAllEventMenus();
        handleRejectProposal(rejectPropBtn.dataset.propId);
        return;
      }
      const editPlacedBtn = ev.target.closest('button[data-action="edit-placed-event"]');
      if (editPlacedBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        closeAllEventMenus();
        openEditPlacedEventModal(editPlacedBtn.dataset.eventId, {
          title: editPlacedBtn.dataset.title || "",
          start_iso: editPlacedBtn.dataset.startIso || "",
          end_iso: editPlacedBtn.dataset.endIso || "",
        });
        return;
      }
      const returnBtn = ev.target.closest('button[data-action="return-placed-task"]');
      if (returnBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        closeAllEventMenus();
        handleReturnPlacedTaskToList(returnBtn.dataset.eventId, returnBtn.dataset.title || "");
        return;
      }
      const completeBtn = ev.target.closest('button[data-action="complete-placed-task"]');
      if (completeBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        closeAllEventMenus();
        handleCompletePlacedTask(completeBtn.dataset.eventId, completeBtn.dataset.title || "");
        return;
      }
      const delPlacedBtn = ev.target.closest('button[data-action="delete-placed-event"]');
      if (delPlacedBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        closeAllEventMenus();
        handleDeletePlacedEvent(delPlacedBtn.dataset.eventId);
        return;
      }
      const btn = ev.target.closest('button[data-action="postpone-event"]');
      if (!btn) return;
      ev.preventDefault();
      ev.stopPropagation();
      closeAllEventMenus();
      openPostponeModal(btn.dataset.eventId, btn.dataset.itemKind || "event", {
        title: btn.dataset.title || "",
        start_iso: btn.dataset.startIso || "",
        end_iso: btn.dataset.endIso || "",
      });
    });

    // Tracker Routines & Habitudes (Semaine + Réglages)
    $("btn-add-routine").addEventListener("click", () => handleAddRoutine(false));
    $("routine-title-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        handleAddRoutine(false);
      }
    });
    if ($("btn-settings-add-routine")) {
      $("btn-settings-add-routine").addEventListener("click", () => handleAddRoutine(true));
    }
    if ($("settings-routine-title")) {
      $("settings-routine-title").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          handleAddRoutine(true);
        }
      });
    }
    if ($("settings-routines-list")) {
      $("settings-routines-list").addEventListener("click", (ev) => {
        const todayBtn = ev.target.closest("button[data-routine-today-toggle]");
        if (todayBtn) {
          handleToggleRoutineDay(todayBtn.dataset.routineTodayToggle, "");
          return;
        }
        const delBtn = ev.target.closest("button[data-routine-del]");
        if (delBtn) handleDeleteRoutine(delBtn.dataset.routineDel);
      });
    }
    if ($("btn-settings-open-routines-week")) {
      $("btn-settings-open-routines-week").addEventListener("click", () => {
        navigate("planning");
        setWeekDrawerOpen(true, true);
      });
    }
    $("routines-tracker-list").addEventListener("click", (ev) => {
      const todayBtn = ev.target.closest("button[data-routine-today-toggle]");
      if (todayBtn) {
        handleToggleRoutineDay(todayBtn.dataset.routineTodayToggle, "");
        return;
      }
      const toggleBtn = ev.target.closest("button[data-routine-toggle]");
      if (toggleBtn) {
        handleToggleRoutineDay(toggleBtn.dataset.routineToggle, toggleBtn.dataset.dateIso);
        return;
      }
      const delBtn = ev.target.closest("button[data-routine-del]");
      if (delBtn) {
        handleDeleteRoutine(delBtn.dataset.routineDel);
      }
    });

    // Vue Réglages : 5 sous-onglets
    if ($("settings-subtabs")) {
      $("settings-subtabs").addEventListener("click", (ev) => {
        const tabBtn = ev.target.closest("button[data-settings-subtab]");
        if (tabBtn) setSettingsSubtab(tabBtn.dataset.settingsSubtab);
      });
    }
    $("btn-connect-google").addEventListener("click", handleConnectGoogle);
    $("btn-disconnect-google").addEventListener("click", handleDisconnectGoogle);
    $("btn-refresh-calendars").addEventListener("click", () => refreshAgenda(false));
    if ($("btn-sync-ics-google")) {
      $("btn-sync-ics-google").addEventListener("click", handleSyncIcsCoursesToGoogle);
    }
    if ($("btn-sync-all-google")) {
      $("btn-sync-all-google").addEventListener("click", handleSyncAllToGoogle);
    }
    if ($("btn-create-ics-calendar")) {
      $("btn-create-ics-calendar").addEventListener("click", handleCreateIcsSyncCalendar);
    }
    $("btn-create-voice-inbox").addEventListener("click", handleCreateVoiceInbox);
    $("btn-update-transvilles").addEventListener("click", handleUpdateTransvilles);
    $("btn-import-ics").addEventListener("click", handleImportLocalIcs);
    $("btn-open-uphf").addEventListener("click", () => callApi("open_uphf_portal").catch((e) => showToast(e.message, "error")));
    if ($("btn-restore-dismissed-ics")) {
      $("btn-restore-dismissed-ics").addEventListener("click", () => {
        const panel = $("settings-dismissed-courses-panel");
        if (!panel) return;
        const willShow = panel.classList.contains("hidden");
        panel.classList.toggle("hidden", !willShow);
        $("btn-restore-dismissed-ics").setAttribute("aria-expanded", willShow ? "true" : "false");
      });
    }
    if ($("btn-restore-all-dismissed-ics")) {
      $("btn-restore-all-dismissed-ics").addEventListener("click", handleRestoreDismissedIcs);
    }
    if ($("settings-dismissed-courses-list")) {
      $("settings-dismissed-courses-list").addEventListener("click", (ev) => {
        const btn = ev.target.closest('button[data-action="restore-course"]');
        if (!btn) return;
        ev.preventDefault();
        handleRestoreSingleIcsCourse(btn.dataset.dismissKey, btn.dataset.title || "");
      });
    }
    if ($("btn-settings-quick-louanne")) {
      $("btn-settings-quick-louanne").addEventListener("click", handleAddPresetLouanne);
    }
    $("btn-restore-key").addEventListener("click", handleRestoreDefaultKey);
    $("btn-save-settings").addEventListener("click", () => handleSaveSettings({ auto: false }));

    // Enregistrement automatique des réglages (selects, toggles, cases à cocher, champs texte)
    [
      "sel-sleep-start",
      "sel-sleep-end",
      "sel-lunch-start",
      "sel-lunch-end",
      "sel-dinner-start",
      "sel-dinner-end",
      "sel-party-wake",
      "toggle-party-enabled",
      "toggle-tram-enabled",
      "toggle-auto-sync-ics-google",
      "sel-ics-sync-calendar",
      "sel-transport-commute-mode",
      "sel-mode-claudin",
      "sel-mode-carpeaux",
      "sel-train-station-margin",
      "input-course-grace",
    ].forEach((id) => {
      const el = $(id);
      if (el) {
        el.addEventListener("change", () => {
          if (id === "sel-transport-commute-mode") {
            const destRow = $("transport-dest-modes-row");
            if (destRow) destRow.classList.toggle("hidden", el.value !== "auto");
          }
          handleSaveSettings({ auto: true });
        });
      }
    });
    if ($("settings-subcalendars")) {
      $("settings-subcalendars").addEventListener("change", (ev) => {
        if (ev.target.classList.contains("subcal-checkbox")) {
          handleSaveSettings({ auto: true });
        }
      });
    }
    if ($("settings-personal-calendars")) {
      $("settings-personal-calendars").addEventListener("change", (ev) => {
        if (ev.target.classList.contains("personal-cal-checkbox")) {
          handleSaveSettings({ auto: true });
        }
      });
    }
    [
      "input-ics-url",
      "input-gemini-key",
      "input-party-keywords",
      "input-transport-home-address",
      "input-transport-tram-stop",
      "input-parents-home-address",
      "input-main-train-route",
      "input-id-firstname",
      "input-id-lastname",
      "input-id-phone",
      "input-id-email",
    ].forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.addEventListener("input", () => {
        if (!state.isPopulatingSettings) setSettingsDirty(true);
      });
      el.addEventListener("change", () => {
        if (!state.isPopulatingSettings && state.settingsDirty) {
          handleSaveSettings({ auto: true });
        }
      });
      el.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          handleSaveSettings({ auto: true });
        }
      });
    });

    // Règles récurrentes dynamiques
    $("dyn-weekdays-picker").addEventListener("click", (ev) => {
      const chip = ev.target.closest(".weekday-chip");
      if (chip) chip.classList.toggle("active");
    });
    $("btn-add-dynamic-rule").addEventListener("click", handleAddDynamicRule);
    $("btn-sync-dynamic-rules").addEventListener("click", handleSyncDynamicRules);
    $("dynamic-rules-list").addEventListener("change", async (ev) => {
      const toggle = ev.target.closest(".dyn-rule-toggle");
      if (!toggle) return;
      const rid = toggle.dataset.ruleId;
      state.dynamicRules = state.dynamicRules.map((r) =>
        r.id === rid ? { ...r, enabled: toggle.checked } : r
      );
      renderDynamicRulesList();
      await persistDynamicRules();
    });
    $("dynamic-rules-list").addEventListener("click", async (ev) => {
      const editBtn = ev.target.closest(".dyn-rule-edit");
      if (editBtn) {
        startEditDynamicRule(editBtn.dataset.ruleId);
        return;
      }
      const delBtn = ev.target.closest(".dyn-rule-delete");
      if (!delBtn) return;
      const rid = delBtn.dataset.ruleId;
      state.dynamicRules = state.dynamicRules.filter((r) => r.id !== rid);
      renderDynamicRulesList();
      await persistDynamicRules();
      showToast("Règle dynamique supprimée.", "info");
    });

    $("btn-toggle-key").addEventListener("click", () => {
      const inp = $("input-gemini-key");
      const hidden = inp.type === "password";
      inp.type = hidden ? "text" : "password";
      $("btn-toggle-key").textContent = hidden ? "Masquer" : "Afficher";
    });

    // Vue Menu de la semaine & Courses & Trajet
    const submitMealInput = () => {
      const inp = $("meal-dish-input");
      addMealEntry(inp.value, $("meal-type-select").value, $("meal-servings-input").value);
      inp.value = "";
      inp.focus();
    };
    $("btn-add-meal").addEventListener("click", submitMealInput);
    $("meal-dish-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        submitMealInput();
      }
    });
    document.querySelectorAll(".meal-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        addMealEntry(chip.dataset.dish, chip.dataset.type || "dinner", chip.dataset.servings || 2);
      });
    });
    $("meals-list-container").addEventListener("click", (ev) => {
      const del = ev.target.closest("button[data-meal-del]");
      if (del) removeMealEntry(del.dataset.mealDel);
    });
    $("btn-suggest-meals").addEventListener("click", handleSuggestWeeklyMeals);
    $("btn-meals-to-groceries").addEventListener("click", handleGenerateGroceriesFromMeals);
    $("btn-confirm-meal-groceries").addEventListener("click", handleConfirmMealGroceries);
    $("btn-cancel-meal-preview").addEventListener("click", () => {
      state.mealPreviewItems = [];
      state.mealPreviewSummary = "";
      renderMealIngredientsPreview();
    });
    $("meal-preview-list").addEventListener("change", (ev) => {
      if (!ev.target.classList.contains("meal-preview-check")) return;
      const pid = ev.target.dataset.previewId;
      state.mealPreviewItems = state.mealPreviewItems.map((it) =>
        it.id === pid ? { ...it, selected: ev.target.checked } : it
      );
    });

    const submitGroceryInput = () => {
      const inp = $("grocery-item-input");
      const qty = $("grocery-qty-input");
      const storeSel = $("grocery-store-select");
      const customStoreInp = $("grocery-store-custom");
      let store = storeSel ? storeSel.value : "";
      if (store === "__custom__") {
        store = customStoreInp ? customStoreInp.value.trim() : "";
        if (!store) store = "Libre";
      }
      addGroceryItem(inp.value, store, qty.value);
      inp.value = "";
      qty.value = "";
      if (customStoreInp && storeSel && storeSel.value !== "__custom__") {
        customStoreInp.value = "";
      }
      inp.focus();
    };
    $("btn-add-grocery").addEventListener("click", submitGroceryInput);
    if ($("grocery-store-select")) {
      $("grocery-store-select").addEventListener("change", () => {
        const customInp = $("grocery-store-custom");
        if (!customInp) return;
        const isCustom = $("grocery-store-select").value === "__custom__";
        customInp.classList.toggle("hidden", !isCustom);
        if (isCustom) customInp.focus();
      });
    }
    if ($("grocery-store-custom")) {
      $("grocery-store-custom").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          submitGroceryInput();
        }
      });
    }
    $("grocery-item-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        submitGroceryInput();
      }
    });
    $("grocery-qty-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        submitGroceryInput();
      }
    });
    if ($("grocery-quick-adds-bar")) {
      $("grocery-quick-adds-bar").addEventListener("click", (ev) => {
        const chip = ev.target.closest(".grocery-chip");
        if (!chip) return;
        addGroceryItem(chip.dataset.item, chip.dataset.store, chip.dataset.qty || "");
      });
    }
    $("btn-clear-groceries").addEventListener("click", () => {
      state.groceryItems = [];
      state.groceryPlan = null;
      renderGroceryList();
      renderGroceryPlan();
      persistGroceryItemsAsync();
    });
    if ($("btn-grocery-group-mode")) {
      $("btn-grocery-group-mode").addEventListener("click", () => {
        state.groceryGroupMode = state.groceryGroupMode === "aisle" ? "store" : "aisle";
        renderGroceryList();
      });
    }
    $("groceries-list-container").addEventListener("change", (ev) => {
      const chk = ev.target.closest("input[data-grocery-check]");
      if (chk) toggleGroceryItemChecked(chk.dataset.groceryCheck);
    });
    $("groceries-list-container").addEventListener("click", (ev) => {
      if (ev.target.closest("button[data-grocery-empty-focus]")) {
        if ($("grocery-item-input")) $("grocery-item-input").focus();
        return;
      }
      const addStoreBtn = ev.target.closest("button[data-add-in-store]");
      if (addStoreBtn) {
        focusAddInStore(addStoreBtn.dataset.addInStore);
        return;
      }
      const del = ev.target.closest("button[data-grocery-del]");
      if (del) removeGroceryItem(del.dataset.groceryDel);
    });
    $("btn-optimize-groceries").addEventListener("click", handleOptimizeGroceries);
    $("groceries-plan-container").addEventListener("click", (ev) => {
      const addStoreBtn = ev.target.closest("button[data-add-in-store]");
      if (addStoreBtn) {
        focusAddInStore(addStoreBtn.dataset.addInStore);
        return;
      }
      const btn = ev.target.closest(".btn-confirm-grocery-slot");
      if (btn) handleConfirmGrocerySlot(parseInt(btn.dataset.slotIdx, 10));
    });

    // Vue Rendez-vous externes, propositions proactives & bannière prioritaire
    if ($("btn-preset-estheticienne")) {
      $("btn-preset-estheticienne").addEventListener("click", handleAddPresetEstheticienne);
    }
    if ($("proactive-appointments-list")) {
      $("proactive-appointments-list").addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-proactive-book-idx]");
        if (btn) handleAssistBookAppointment(parseInt(btn.dataset.proactiveBookIdx, 10));
      });
    }
    $("btn-add-appointment-req").addEventListener("click", handleAddAppointmentRequest);
    if ($("appt-title-input")) {
      $("appt-title-input").addEventListener("input", updateAppointmentAddButton);
    }

    // Vue d'ensemble : À faire & Agenda 14 jours
    if ($("btn-overview-add-redirect")) {
      $("btn-overview-add-redirect").addEventListener("click", () => {
        navigate("tasks");
        if ($("task-input")) $("task-input").focus();
      });
    }
    if ($("overview-upcoming-list")) {
      $("overview-upcoming-list").addEventListener("click", (ev) => {
        const restoreBtn = ev.target.closest('button[data-action="restore-course"]');
      if (restoreBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        handleRestoreSingleIcsCourse(restoreBtn.dataset.dismissKey, restoreBtn.dataset.title || "");
        return;
      }
      const hideDismissedBtn = ev.target.closest('button[data-action="hide-dismissed-course"]');
      if (hideDismissedBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        handleHideDismissedIcsCourse(hideDismissedBtn.dataset.dismissKey, hideDismissedBtn.dataset.title || "");
        return;
      }
      const dismissBtn = ev.target.closest('button[data-action="dismiss-course"]');
        if (!dismissBtn) return;
        ev.preventDefault();
        ev.stopPropagation();
        handleDismissIcsCourse(dismissBtn.dataset.dismissKey, dismissBtn.dataset.title || "");
      });
    }
    if ($("overview-todos-list")) {
      $("overview-todos-list").addEventListener("change", (ev) => {
        const impSel = ev.target.closest(".overview-imp-select");
        if (impSel) {
          const tid = impSel.dataset.todoId;
          state.tasks = state.tasks.map((t) => (t.id === tid ? { ...t, importance: impSel.value } : t));
          renderTasksList();
          renderOverviewPanel();
          persistTodoTasks();
          return;
        }
        const dueInp = ev.target.closest(".overview-due-input");
        if (dueInp) {
          const tid = dueInp.dataset.todoId;
          state.tasks = state.tasks.map((t) => (t.id === tid ? { ...t, due_date: dueInp.value || null } : t));
          renderTasksList();
          renderOverviewPanel();
          persistTodoTasks();
        }
      });
      $("overview-todos-list").addEventListener("click", (ev) => {
        const ideaBtn = ev.target.closest("button[data-idea-action]");
        if (ideaBtn) {
          handleIdeaAction(ideaBtn.dataset.ideaAction, ideaBtn.dataset.ideaId);
          return;
        }
        const btn = ev.target.closest("button[data-overview-action]");
        if (btn) {
          const action = btn.dataset.overviewAction;
          const tid = btn.dataset.todoId;
          if (action === "place-slot") {
            handleAssignTaskToFreeSlot(tid, btn.dataset.slotStart, btn.dataset.slotEnd);
          } else if (action === "plan") {
            navigate("tasks", "todo");
          } else if (action === "do-now") {
            handleScheduleTaskNow(tid);
          } else if (action === "complete") {
            removeTask(tid);
            showToast("Tâche marquée comme terminée ✓", "success", 2400);
          }
          return;
        }
        if (ev.target.closest("select, input, button, summary, a")) return;
        const row = ev.target.closest(".overview-todo-item");
        if (row) {
          row.classList.toggle("is-expanded");
        }
      });
    }

    // Carte unifiée « À valider » (IA + RDV proactifs + Drive)
    if ($("btn-approvals-confirm-all-ai")) {
      $("btn-approvals-confirm-all-ai").addEventListener("click", () => handleConfirmProposals());
    }
    if ($("btn-close-free-slot-popover")) {
      $("btn-close-free-slot-popover").addEventListener("click", closeFreeSlotPopover);
    }
    if ($("free-slot-popover-list")) {
      $("free-slot-popover-list").addEventListener("click", (ev) => {
        const pickBtn = ev.target.closest("button[data-pick-free-task]");
        if (pickBtn && state.activeFreeSlotTarget) {
          openPlaceTaskInGapModal(
            pickBtn.dataset.pickFreeTask,
            state.activeFreeSlotTarget.startIso,
            state.activeFreeSlotTarget.endIso,
            state.activeFreeSlotTarget.durationMin
          );
        }
      });
    }
    document.addEventListener("click", (ev) => {
      const pop = $("free-slot-popover");
      if (pop && !pop.classList.contains("hidden")) {
        if (!pop.contains(ev.target) && !ev.target.closest("button[data-free-slot-start]")) {
          closeFreeSlotPopover();
        }
      }
    });
    if ($("overview-approvals-list")) {
      $("overview-approvals-list").addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-approval-action]");
        if (!btn) return;
        const action = btn.dataset.approvalAction;
        if (action === "validate-mobile") {
          handleValidateMobileCapture(btn.dataset.mobileId);
        } else if (action === "edit-mobile") {
          const item = (state.mobileInbox || []).find((m) => m.id === btn.dataset.mobileId);
          if (item) openQuickModal("edit-mobile", item);
        } else if (action === "confirm-proposal") {
          handleConfirmSingleProposal(btn.dataset.propId);
        } else if (action === "edit-proposal") {
          const prop = (state.proposals || []).find((p) => p.id === btn.dataset.propId);
          if (prop) {
            openQuickModal("edit-proposal", prop);
          }
        } else if (action === "confirm-proactive-appt") {
          handleAssistBookAppointment(parseInt(btn.dataset.idx, 10));
        } else if (action === "other-appt-slot") {
          const reqId = btn.dataset.reqId;
          navigate("groceries", "appointments");
          if (reqId) handleSearchAppointmentSlots(reqId);
        } else if (action === "confirm-drive") {
          handleLaunchDriveCart();
        } else if (action === "edit-drive") {
          navigate("groceries", "drive");
        }
      });
    }

    // Sous-onglets Tâches (À faire / Idées) & Courses & RDV (Liste / Drive auto / Rendez-vous)
    document.querySelectorAll("#tasks-subtabs .subtab-btn").forEach((btn) => {
      btn.addEventListener("click", () => setTasksSubtab(btn.dataset.tasksSubtab));
    });
    document.querySelectorAll("#groceries-subtabs .subtab-btn").forEach((btn) => {
      btn.addEventListener("click", () => setGroceriesSubtab(btn.dataset.groceriesSubtab));
    });

    // Toggle « + Plus d'options » dans Tâches → À faire
    if ($("btn-toggle-task-options") && $("task-advanced-drawer")) {
      $("btn-toggle-task-options").addEventListener("click", () => {
        const drawer = $("task-advanced-drawer");
        const willOpen = drawer.classList.contains("hidden");
        drawer.classList.toggle("hidden", !willOpen);
        $("btn-toggle-task-options").setAttribute("aria-expanded", willOpen ? "true" : "false");
        $("btn-toggle-task-options").textContent = willOpen ? "− Moins d'options" : "+ Plus d'options";
      });
    }

    // Saisie rapide sur Aujourd'hui
    if ($("btn-today-quick-add") && $("today-quick-task-input")) {
      const doTodayQuickAdd = () => {
        const inp = $("today-quick-task-input");
        const val = (inp.value || "").trim();
        if (!val) {
          inp.focus();
          return;
        }
        addTask(val, {});
        inp.value = "";
        showToast(`Tâche « ${val} » ajoutée.`, "success", 2400);
      };
      $("btn-today-quick-add").addEventListener("click", doTodayQuickAdd);
      $("today-quick-task-input").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          doTodayQuickAdd();
        }
      });
    }

    // Planche d'idées (Tâches → Idées)
    if ($("btn-add-idea-inline") && $("idea-quick-input")) {
      const submitInlineIdea = async () => {
        const inp = $("idea-quick-input");
        const text = (inp.value || "").trim();
        if (!text) {
          inp.focus();
          return;
        }
        try {
          const data = await callApi("add_idea_note", text);
          state.ideaNotes = data.idea_notes || [];
          inp.value = "";
          updateIdeaAddButton();
          renderIdeasBoard();
          renderOverviewPanel();
          showToast("Idée enregistrée !", "success", 2200);
        } catch (err) {
          showToast(err.message, "error", 4500);
        }
      };
      $("btn-add-idea-inline").addEventListener("click", submitInlineIdea);
      $("idea-quick-input").addEventListener("input", updateIdeaAddButton);
      $("idea-quick-input").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          submitInlineIdea();
        }
      });
    }
    if ($("ideas-board-list")) {
      $("ideas-board-list").addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-idea-action]");
        if (btn) handleIdeaAction(btn.dataset.ideaAction, btn.dataset.ideaId);
      });
    }
    if ($("tasks-upcoming-list")) {
      $("tasks-upcoming-list").addEventListener("click", (ev) => {
        const freeBtn = ev.target.closest("button[data-free-slot-start]");
        if (freeBtn) {
          ev.preventDefault();
          ev.stopPropagation();
          openFreeSlotPopover(
            freeBtn,
            freeBtn.dataset.freeSlotStart,
            freeBtn.dataset.freeSlotEnd,
            parseInt(freeBtn.dataset.freeSlotDur || "30", 10),
            freeBtn.dataset.freeSlotLabel || ""
          );
          return;
        }
      });
    }

    // Pastille Deadline explicite « Pour le… » dans Tâches & IA
    if ($("btn-task-deadline-pill") && $("task-deadline-popover") && $("task-due-date-input")) {
      const dlBtn = $("btn-task-deadline-pill");
      const dlPop = $("task-deadline-popover");
      const dlClr = $("btn-task-deadline-clear");
      const dlInp = $("task-due-date-input");

      dlBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (ev.target === dlClr) {
          dlInp.value = "";
          syncTaskDeadlinePill();
          dlPop.classList.add("hidden");
          dlBtn.setAttribute("aria-expanded", "false");
          return;
        }
        const willOpen = dlPop.classList.contains("hidden");
        dlPop.classList.toggle("hidden", !willOpen);
        dlBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
      });
      dlPop.addEventListener("click", (ev) => {
        const opt = ev.target.closest("button[data-deadline-preset]");
        if (!opt) return;
        const preset = opt.dataset.deadlinePreset;
        dlPop.classList.add("hidden");
        dlBtn.setAttribute("aria-expanded", "false");
        if (preset === "custom") {
          if (typeof dlInp.showPicker === "function") dlInp.showPicker();
          else dlInp.focus();
          return;
        }
        dlInp.value = computeDeadlinePresetIso(preset);
        syncTaskDeadlinePill();
      });
      dlInp.addEventListener("change", syncTaskDeadlinePill);
      syncTaskDeadlinePill();
    }

    // Bouton « + Ajouter » global & raccourci clavier N (8 actions)
    if ($("btn-global-quick-add") && $("global-quick-menu")) {
      const plusBtn = $("btn-global-quick-add");
      const qMenu = $("global-quick-menu");
      const toggleGlobalMenu = (forceOpen = null) => {
        const willOpen = forceOpen !== null ? forceOpen : qMenu.classList.contains("hidden");
        qMenu.classList.toggle("hidden", !willOpen);
        plusBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
      };
      plusBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        toggleGlobalMenu();
      });
      qMenu.addEventListener("click", (ev) => {
        const item = ev.target.closest("button[data-quick-action]");
        if (!item) return;
        openQuickModal(item.dataset.quickAction);
      });
      document.addEventListener("keydown", (ev) => {
        if (ev.defaultPrevented || ev.ctrlKey || ev.metaKey || ev.altKey) return;
        if (ev.key !== "n" && ev.key !== "N") return;
        const active = document.activeElement;
        if (
          active &&
          (active.tagName === "INPUT" ||
            active.tagName === "TEXTAREA" ||
            active.tagName === "SELECT" ||
            active.isContentEditable)
        ) {
          return;
        }
        const modalOpen = $("quick-modal-backdrop") && !$("quick-modal-backdrop").classList.contains("hidden");
        if (modalOpen) return;
        ev.preventDefault();
        toggleGlobalMenu();
      });
    }
    if ($("btn-quick-modal-close")) {
      $("btn-quick-modal-close").addEventListener("click", closeQuickModal);
    }
    if ($("quick-modal-backdrop")) {
      $("quick-modal-backdrop").addEventListener("click", (ev) => {
        if (ev.target === $("quick-modal-backdrop") || ev.target.closest("[data-qm-close]")) {
          closeQuickModal();
        }
      });
    }
    document.addEventListener("click", (ev) => {
      if (!ev.target.closest("#global-quick-add-wrap")) {
        closeGlobalQuickMenu();
      }
      if (!ev.target.closest(".event-more-wrap")) {
        closeAllEventMenus();
      }
      if (!ev.target.closest("#task-deadline-wrap")) {
        const dlPop = $("task-deadline-popover");
        const dlBtn = $("btn-task-deadline-pill");
        if (dlPop) dlPop.classList.add("hidden");
        if (dlBtn) dlBtn.setAttribute("aria-expanded", "false");
      }
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        closeGlobalQuickMenu();
        closeQuickModal();
        closeProfilePickerModal();
        closeAllEventMenus();
        const dlPop = $("task-deadline-popover");
        if (dlPop) dlPop.classList.add("hidden");
      }
    });

    // Panier récurrent & Drive (Picnic / E.Leclerc Drive)
    if ($("btn-add-rec-grocery")) {
      $("btn-add-rec-grocery").addEventListener("click", handleAddRecurringGrocery);
    }
    if ($("btn-drive-add-last-minute")) {
      $("btn-drive-add-last-minute").addEventListener("click", handleDriveAddLastMinute);
    }
    if ($("btn-launch-drive-cart")) {
      $("btn-launch-drive-cart").addEventListener("click", handleLaunchDriveCart);
    }
    if ($("sel-drive-provider")) {
      $("sel-drive-provider").addEventListener("change", renderDriveReminder);
    }
    if ($("chk-drive-include-weekly")) {
      $("chk-drive-include-weekly").addEventListener("change", updateDriveLaunchButton);
    }
    if ($("rec-groceries-list")) {
      $("rec-groceries-list").addEventListener("change", async (ev) => {
        const tgl = ev.target.closest(".rec-grocery-toggle");
        if (!tgl) return;
        const rid = tgl.dataset.recId;
        state.recurringGroceries = state.recurringGroceries.map((g) =>
          g.id === rid ? { ...g, enabled: tgl.checked } : g
        );
        renderRecurringGroceriesList();
        await persistRecurringGroceries();
      });
      $("rec-groceries-list").addEventListener("click", async (ev) => {
        const del = ev.target.closest("button[data-rec-del]");
        if (!del) return;
        const rid = del.dataset.recDel;
        state.recurringGroceries = state.recurringGroceries.filter((g) => g.id !== rid);
        renderRecurringGroceriesList();
        await persistRecurringGroceries();
      });
    }
    $("appointments-requests-list").addEventListener("click", (ev) => {
      const searchBtn = ev.target.closest("button[data-appt-search]");
      if (searchBtn) {
        handleSearchAppointmentSlots(searchBtn.dataset.apptSearch);
        return;
      }
      const delBtn = ev.target.closest("button[data-appt-del]");
      if (delBtn) handleDeleteAppointmentRequest(delBtn.dataset.apptDel);
    });
    $("appointments-matches-list").addEventListener("click", (ev) => {
      const bookBtn = ev.target.closest("button[data-appt-book-idx]");
      if (bookBtn) {
        const match = state.appointmentMatches[parseInt(bookBtn.dataset.apptBookIdx, 10)];
        handleConfirmAndBookAppointment(match);
      }
    });
    $("btn-banner-book-appointment").addEventListener("click", () => {
      handleConfirmAndBookAppointment(state.bannerAppointmentMatch);
    });
    $("btn-banner-dismiss-appointment").addEventListener("click", () => {
      state.bannerAppointmentMatch = null;
      renderAppointmentBanner();
    });

    // Apparence & Couleurs (application instantanée + sauvegarde directe)
    $("theme-presets-grid").addEventListener("click", async (ev) => {
      const btn = ev.target.closest(".preset-btn");
      if (!btn) return;
      const presetKey = btn.dataset.preset;
      const preset = state.themePresets && state.themePresets[presetKey];
      if (!preset) return;
      state.uiTheme = presetKey;
      state.themePreset = presetKey;
      state.categoryColors = { ...(preset.category_colors || {}) };
      applyThemeAndColors(state.uiTheme, state.categoryColors);
      try {
        const saved = await callApi("save_settings", {
          ui_theme: state.uiTheme,
          theme_preset: state.uiTheme,
          category_colors: state.categoryColors,
        });
        if (saved && saved.config) state.config = saved.config;
        showToast("Enregistré", "success", 1800);
      } catch (err) {
        showToast(`Palette « ${preset.label} » appliquée (erreur de sauvegarde : ${err.message}).`, "warn", 3500);
      }
    });
    $("btn-apply-theme-colors").addEventListener("click", async () => {
      const preset = state.themePresets && state.themePresets[state.uiTheme];
      if (!preset || !preset.category_colors) return;
      state.categoryColors = { ...preset.category_colors };
      applyThemeAndColors(state.uiTheme, state.categoryColors);
      await handleSaveSettings({ auto: true });
    });
    $("category-colors-grid").addEventListener("input", (ev) => {
      const picker = ev.target.closest(".color-picker-input");
      if (!picker) return;
      const key = picker.dataset.catKey;
      state.categoryColors = { ...state.categoryColors, [key]: picker.value.toUpperCase() };
      applyThemeAndColors(state.uiTheme, state.categoryColors);
    });
    $("category-colors-grid").addEventListener("change", (ev) => {
      const picker = ev.target.closest(".color-picker-input");
      if (!picker) return;
      handleSaveSettings({ auto: true });
    });
  }

  async function bootstrap() {
    bindEvents();
    renderTasksList();
    renderOverviewPanel();
    renderProposalsList();
    renderTasksFreeSlots();
    renderRoutinesPanel();
    renderMealsList();
    renderGroceryQuickAdds();
    renderGroceryList();
    renderRecurringGroceriesList();
    renderDriveReminder();
    renderGroceryPlan();
    renderProactiveAppointments();
    renderAppointmentRequests();
    renderAppointmentMatches();
    updateTaskActionButtons();
    updateIdeaAddButton();
    updateAppointmentAddButton();
    updateOptimizeGroceriesButton();
    updateDriveLaunchButton();

    try {
      // 1. Démarrage cache-first instantané (< 100 ms, zéro blocage réseau Google)
      const initData = await callApi("get_initial_state", true);
      state.config = initData.config;
      state.profileUi = initData.profile_ui || null;
      state.availableProfiles = initData.available_profiles || [];
      state.themePresets = initData.theme_presets || {};
      state.googleConnected = Boolean(initData.google_connected);
      state.googleEmail = initData.google_email || null;
      state.calendars = initData.calendars || [];
      if (initData.agenda) {
        applyAgendaPayload(initData.agenda);
      }
      populateSettingsForm(state.config);
      applyProfileUi();
      renderGroceryQuickAdds();
      setTasksSubtab(restoreSubtabSession("tasks", "todo"));
      setGroceriesSubtab(restoreSubtabSession("groceries", "list"));
      setSettingsSubtab(restoreSubtabSession("settings", "appearance"));
      if (initData.prompt_profile_on_launch) {
        openProfilePickerModal(true);
      }
      if (initData.auto_imported_ics && initData.auto_imported_ics.file_name) {
        showToast(
          `Emploi du temps importé automatiquement (${initData.auto_imported_ics.file_name})`,
          "info",
          3800
        );
      }

      // 2. Synchronisation réseau Google Calendar + .ics distant en arrière-plan (non bloquante)
      if (initData.sync_pending) {
        const statusTextEl = $("sidebar-google-status");
        if (statusTextEl && state.googleConnected) {
          statusTextEl.textContent = "Synchronisation Google…";
        }
        callApi("refresh_agenda", state.weekOffset)
          .then((freshAgenda) => {
            if (freshAgenda) {
              applyAgendaPayload(freshAgenda);
              renderSettingsGoogleStatus();
            }
          })
          .catch(() => {
            renderSidebarStatus();
          });
      }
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
