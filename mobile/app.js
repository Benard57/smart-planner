/**
 * SmartPlanner Mobile PWA — 3 écrans uniquement (Capturer / Habitudes / Courses)
 * Synchro directe Google Tasks API v1 + cache localStorage hors-ligne.
 */

(() => {
  "use strict";

  const STORAGE_KEY = "smartplanner_mobile_state_v1";
  const TASKS_API_BASE = "https://tasks.googleapis.com/tasks/v1";
  const TASKS_SCOPE = "https://www.googleapis.com/auth/tasks";
  const LIST_TITLES = {
    inbox: "SmartPlanner Inbox",
    habits: "SmartPlanner Habitudes",
    groceries: "SmartPlanner Courses",
  };
  const HABIT_SLOTS = [
    { key: "morning", label: "Matin" },
    { key: "noon", label: "Midi" },
    { key: "evening", label: "Soir" },
  ];
  const AISLE_ORDER = ["Frais", "Épicerie", "Hygiène", "Autre"];

  const $ = (id) => document.getElementById(id);

  function todayIso() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function uid(prefix) {
    return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function classifyAisle(name) {
    const low = String(name || "").trim().toLowerCase();
    const hygieneKw = [
      "savon", "shampoing", "shampooing", "gel douche", "dentifrice", "brosse", "papier toilette",
      "pq", "sopalin", "essuie-tout", "lessive", "liquide vaisselle", "éponge", "eponge",
      "déodorant", "deodorant", "coton", "mouchoir", "rasoir", "javel", "sac poubelle",
    ];
    if (hygieneKw.some((k) => low.includes(k))) return "Hygiène";

    const fraisKw = [
      "lait", "beurre", "yaourt", "fromage", "crème", "creme", "œuf", "oeuf", "poulet", "viande",
      "jambon", "steak", "poisson", "saumon", "fruit", "légume", "legume", "tomate", "salade",
      "banane", "pomme", "orange", "citron", "carotte", "courgette", "oignon", "avocat", "baguette",
    ];
    if (fraisKw.some((k) => low.includes(k))) return "Frais";

    const epicerieKw = [
      "pâte", "pate", "riz", "farine", "sucre", "sel", "huile", "vinaigre", "sauce", "conserve",
      "café", "cafe", "thé", "the", "chocolat", "biscuit", "céréale", "cereale", "miel", "eau",
      "jus", "pain", "épice", "lentille", "thon", "chips", "compote", "avoine", "quinoa",
    ];
    if (epicerieKw.some((k) => low.includes(k))) return "Épicerie";

    return "Autre";
  }

  function defaultState() {
    return {
      activeTab: "capture",
      lastResetDate: todayIso(),
      clientId: "",
      accessToken: "",
      tokenExpiry: 0,
      listIds: {},
      captures: [],
      habits: [
        { id: "h-matin-1", title: "Boire un grand verre d'eau", time_slot: "morning", checked_today: false },
        { id: "h-midi-1", title: "Pause sans écran 10 min", time_slot: "noon", checked_today: false },
        { id: "h-soir-1", title: "Préparer les affaires du lendemain", time_slot: "evening", checked_today: false },
      ],
      groceries: [],
    };
  }

  function loadState() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return defaultState();
      const parsed = JSON.parse(raw);
      return { ...defaultState(), ...parsed };
    } catch {
      return defaultState();
    }
  }

  const state = loadState();

  function saveState() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch {
      // Ignore quota errors
    }
  }

  function ensureDailyHabitReset() {
    const today = todayIso();
    if (state.lastResetDate !== today) {
      state.habits = (state.habits || []).map((h) => ({ ...h, checked_today: false }));
      state.lastResetDate = today;
      saveState();
    }
  }

  let _toastTimer = null;
  function showToast(msg) {
    const el = $("toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.remove("hidden");
    if (_toastTimer) clearTimeout(_toastTimer);
    _toastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  function hasValidToken() {
    return Boolean(state.accessToken && Date.now() < (state.tokenExpiry || 0) - 30000);
  }

  function updateSyncPill() {
    const pill = $("btn-sync-sheet");
    const label = $("sync-status-label");
    if (!pill || !label) return;
    pill.classList.remove("online", "offline");
    if (!navigator.onLine) {
      pill.classList.add("offline");
      label.textContent = "Hors-ligne";
    } else if (hasValidToken()) {
      pill.classList.add("online");
      label.textContent = "Google Tasks";
    } else {
      label.textContent = "Local";
    }
  }

  // =========================================================================
  // Google Tasks REST API v1 (sans serveur tiers)
  // =========================================================================

  async function gTasksFetch(path, options = {}) {
    if (!hasValidToken() || !navigator.onLine) {
      throw new Error("Non connecté ou hors-ligne");
    }
    const resp = await fetch(`${TASKS_API_BASE}${path}`, {
      ...options,
      headers: {
        Authorization: `Bearer ${state.accessToken}`,
        "Content-Type": "application/json",
        ...(options.headers || {}),
      },
    });
    if (resp.status === 401) {
      state.accessToken = "";
      state.tokenExpiry = 0;
      saveState();
      updateSyncPill();
      throw new Error("Session Google expirée — reconnecte-toi.");
    }
    if (!resp.ok) {
      throw new Error(`Erreur Google Tasks (${resp.status})`);
    }
    if (resp.status === 204) return null;
    return resp.json();
  }

  async function ensureTaskLists() {
    if (state.listIds && state.listIds.inbox && state.listIds.habits && state.listIds.groceries) {
      return state.listIds;
    }
    const data = await gTasksFetch("/users/@me/lists?maxResults=100");
    const items = (data && data.items) || [];
    const byNorm = {};
    items.forEach((it) => {
      if (it.id && it.title) {
        byNorm[it.title.trim().toLowerCase()] = it.id;
      }
    });
    const resolved = {};
    for (const key of Object.keys(LIST_TITLES)) {
      const title = LIST_TITLES[key];
      const norm = title.toLowerCase();
      if (byNorm[norm]) {
        resolved[key] = byNorm[norm];
      } else {
        const created = await gTasksFetch("/users/@me/lists", {
          method: "POST",
          body: JSON.stringify({ title }),
        });
        resolved[key] = created.id;
      }
    }
    state.listIds = resolved;
    saveState();
    return resolved;
  }

  function parseNotesMeta(notes) {
    const raw = String(notes || "").trim();
    if (!raw) return {};
    if (raw.startsWith("{")) {
      try {
        return JSON.parse(raw);
      } catch {
        return {};
      }
    }
    return {};
  }

  async function pushPendingCaptures() {
    const pending = (state.captures || []).filter((c) => !c.synced);
    if (pending.length === 0) return;
    const lists = await ensureTaskLists();
    for (const cap of pending) {
      const created = await gTasksFetch(`/lists/${encodeURIComponent(lists.inbox)}/tasks`, {
        method: "POST",
        body: JSON.stringify({
          title: cap.text,
          notes: JSON.stringify({ source: "Mobile", created_at: cap.created_at }),
        }),
      });
      cap.synced = true;
      cap.remote_id = created && created.id ? created.id : cap.remote_id;
    }
    saveState();
  }

  async function syncHabitsWithGoogleTasks() {
    ensureDailyHabitReset();
    const lists = await ensureTaskLists();
    const today = todayIso();
    const data = await gTasksFetch(
      `/lists/${encodeURIComponent(lists.habits)}/tasks?showCompleted=true&showHidden=true&maxResults=100`
    );
    const remoteItems = (data && data.items) || [];
    const remoteByLocalId = {};
    const remoteByTitle = {};

    remoteItems.forEach((rt) => {
      const meta = parseNotesMeta(rt.notes);
      if (meta.id) remoteByLocalId[meta.id] = rt;
      if (rt.title) remoteByTitle[rt.title.trim().toLowerCase()] = rt;

      const idx = state.habits.findIndex(
        (h) => (meta.id && h.id === meta.id) || h.title.trim().toLowerCase() === String(rt.title || "").trim().toLowerCase()
      );
      const completedToday = rt.status === "completed" && (!meta.date || meta.date === today);
      if (idx >= 0) {
        state.habits[idx].remote_id = rt.id;
        if (completedToday) state.habits[idx].checked_today = true;
        if (meta.time_slot) state.habits[idx].time_slot = meta.time_slot;
      } else if (rt.title) {
        state.habits.push({
          id: meta.id || uid("h"),
          remote_id: rt.id,
          title: rt.title.trim(),
          time_slot: meta.time_slot || "morning",
          checked_today: completedToday,
        });
      }
    });

    for (const habit of state.habits) {
      const rt = remoteByLocalId[habit.id] || remoteByTitle[habit.title.trim().toLowerCase()];
      const payload = {
        title: habit.title,
        notes: JSON.stringify({ id: habit.id, time_slot: habit.time_slot, date: today }),
        status: habit.checked_today ? "completed" : "needsAction",
      };
      if (!rt) {
        const created = await gTasksFetch(`/lists/${encodeURIComponent(lists.habits)}/tasks`, {
          method: "POST",
          body: JSON.stringify(payload),
        });
        habit.remote_id = created.id;
      } else {
        const meta = parseNotesMeta(rt.notes);
        const rDone = rt.status === "completed" && (!meta.date || meta.date === today);
        if (rDone !== Boolean(habit.checked_today) || meta.date !== today) {
          await gTasksFetch(`/lists/${encodeURIComponent(lists.habits)}/tasks/${encodeURIComponent(rt.id)}`, {
            method: "PATCH",
            body: JSON.stringify(payload),
          });
        }
      }
    }
    saveState();
  }

  async function syncGroceriesWithGoogleTasks() {
    const lists = await ensureTaskLists();
    const data = await gTasksFetch(
      `/lists/${encodeURIComponent(lists.groceries)}/tasks?showCompleted=true&showHidden=true&maxResults=100`
    );
    const remoteItems = (data && data.items) || [];
    const remoteByLocalId = {};
    const remoteByName = {};

    remoteItems.forEach((rt) => {
      const meta = parseNotesMeta(rt.notes);
      if (meta.id) remoteByLocalId[meta.id] = rt;
      if (rt.title) remoteByName[rt.title.trim().toLowerCase()] = rt;

      const idx = state.groceries.findIndex(
        (g) => (meta.id && g.id === meta.id) || g.name.trim().toLowerCase() === String(rt.title || "").trim().toLowerCase()
      );
      const rChecked = rt.status === "completed";
      if (idx >= 0) {
        state.groceries[idx].remote_id = rt.id;
        state.groceries[idx].checked = Boolean(state.groceries[idx].checked || rChecked);
      } else if (rt.title) {
        state.groceries.push({
          id: meta.id || uid("g"),
          remote_id: rt.id,
          name: rt.title.trim(),
          quantity: meta.quantity || "",
          store: meta.store || "E.Leclerc Express",
          aisle: meta.aisle || classifyAisle(rt.title),
          checked: rChecked,
        });
      }
    });

    for (const item of state.groceries) {
      const rt = remoteByLocalId[item.id] || remoteByName[item.name.trim().toLowerCase()];
      const payload = {
        title: item.name,
        notes: JSON.stringify({
          id: item.id,
          store: item.store || "E.Leclerc Express",
          quantity: item.quantity || "",
          aisle: item.aisle || classifyAisle(item.name),
        }),
        status: item.checked ? "completed" : "needsAction",
      };
      if (!rt) {
        const created = await gTasksFetch(`/lists/${encodeURIComponent(lists.groceries)}/tasks`, {
          method: "POST",
          body: JSON.stringify(payload),
        });
        item.remote_id = created.id;
      } else if ((rt.status === "completed") !== Boolean(item.checked)) {
        await gTasksFetch(`/lists/${encodeURIComponent(lists.groceries)}/tasks/${encodeURIComponent(rt.id)}`, {
          method: "PATCH",
          body: JSON.stringify(payload),
        });
      }
    }
    saveState();
  }

  async function syncAllNow(silent = false) {
    updateSyncPill();
    if (!navigator.onLine) {
      if (!silent) showToast("Mode hors-ligne actif — données enregistrées localement.");
      return;
    }
    if (!hasValidToken()) {
      if (!silent) showToast("Connecte Google Tasks pour synchroniser avec le PC.");
      return;
    }
    try {
      await pushPendingCaptures();
      await syncHabitsWithGoogleTasks();
      await syncGroceriesWithGoogleTasks();
      renderAll();
      if (!silent) showToast("Synchronisé avec Google Tasks !");
    } catch (err) {
      if (!silent) showToast(err.message || "Erreur de synchronisation.");
    }
  }

  function startGoogleOAuth() {
    const clientId = ($("google-client-id-input").value || "").trim();
    if (!clientId) {
      showToast("Indique le client_id OAuth Google de SmartPlanner.");
      return;
    }
    state.clientId = clientId;
    saveState();

    if (!window.google || !window.google.accounts || !window.google.accounts.oauth2) {
      showToast("Script Google Identity indisponible (vérifie le réseau).");
      return;
    }

    const tokenClient = window.google.accounts.oauth2.initTokenClient({
      client_id: clientId,
      scope: TASKS_SCOPE,
      callback: (resp) => {
        if (resp && resp.access_token) {
          state.accessToken = resp.access_token;
          state.tokenExpiry = Date.now() + Number(resp.expires_in || 3500) * 1000;
          saveState();
          updateSyncPill();
          $("sync-sheet-backdrop").classList.add("hidden");
          syncAllNow(false);
        } else {
          showToast("Connexion Google annulée.");
        }
      },
    });
    tokenClient.requestAccessToken({ prompt: "consent" });
  }

  // =========================================================================
  // Rendu des 3 écrans (Capturer / Habitudes / Courses)
  // =========================================================================

  function setTab(tabKey) {
    state.activeTab = tabKey;
    saveState();
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const active = btn.dataset.tab === tabKey;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".screen").forEach((sec) => {
      sec.classList.toggle("active", sec.id === `screen-${tabKey}`);
    });
  }

  function renderCaptures() {
    const list = $("recent-captures-list");
    const countEl = $("recent-captures-count");
    const metaEl = $("inbox-queue-meta");
    const items = state.captures || [];
    const pendingCount = items.filter((c) => !c.synced).length;
    if (countEl) countEl.textContent = String(items.length);
    if (metaEl) metaEl.textContent = pendingCount > 0 ? `${pendingCount} en attente` : "Inbox IA";
    if (!list) return;

    if (items.length === 0) {
      list.innerHTML = `<div class="empty-hint">Aucune capture envoyée aujourd'hui.</div>`;
      return;
    }
    list.innerHTML = items
      .slice(0, 12)
      .map(
        (c) => `
          <div class="recent-capture-row">
            <span class="row-title" style="font-size:14px;font-weight:500;">${escapeHtml(c.text)}</span>
            <span class="badge-sync ${c.synced ? "synced" : ""}">${c.synced ? "Synchronisé" : "En attente"}</span>
          </div>
        `
      )
      .join("");
  }

  function renderHabits() {
    ensureDailyHabitReset();
    const container = $("habits-groups-container");
    const metaEl = $("habits-progress-meta");
    const habits = state.habits || [];
    const doneCount = habits.filter((h) => h.checked_today).length;
    if (metaEl) metaEl.textContent = `${doneCount} / ${habits.length} aujourd'hui`;
    if (!container) return;

    if (habits.length === 0) {
      container.innerHTML = `<div class="empty-hint">Ajoute ta première habitude ci-dessus.</div>`;
      return;
    }

    const blocks = HABIT_SLOTS.map((slot) => {
      const group = habits.filter((h) => (h.time_slot || "morning") === slot.key);
      if (group.length === 0) return "";
      const rows = group
        .map(
          (h) => `
            <div class="touch-row ${h.checked_today ? "checked" : ""}">
              <button class="touch-row-main" type="button" data-habit-toggle="${escapeHtml(h.id)}">
                <span class="check-circle">✓</span>
                <span class="row-text">
                  <span class="row-title">${escapeHtml(h.title)}</span>
                </span>
              </button>
              <button class="row-del-btn" type="button" data-habit-del="${escapeHtml(h.id)}" aria-label="Supprimer">✕</button>
            </div>
          `
        )
        .join("");
      return `
        <div class="section-block" style="margin-bottom:14px;">
          <div class="group-heading">
            <span>${slot.label}</span>
            <span>${group.filter((h) => h.checked_today).length}/${group.length}</span>
          </div>
          <div class="touch-list">${rows}</div>
        </div>
      `;
    }).filter(Boolean);

    container.innerHTML = blocks.join("");
  }

  function renderGroceries() {
    const container = $("groceries-groups-container");
    const items = state.groceries || [];
    if (!container) return;

    if (items.length === 0) {
      container.innerHTML = `<div class="empty-hint">Liste vide — ajoute un article ci-dessus.</div>`;
      return;
    }

    const byAisle = {};
    AISLE_ORDER.forEach((a) => {
      byAisle[a] = [];
    });
    items.forEach((it) => {
      const aisle = AISLE_ORDER.includes(it.aisle) ? it.aisle : classifyAisle(it.name);
      byAisle[aisle].push({ ...it, aisle });
    });

    const blocks = AISLE_ORDER.map((aisle) => {
      const group = byAisle[aisle];
      if (!group || group.length === 0) return "";
      const rows = group
        .map(
          (it) => `
            <div class="touch-row ${it.checked ? "checked" : ""}">
              <button class="touch-row-main" type="button" data-grocery-toggle="${escapeHtml(it.id)}">
                <span class="check-circle">✓</span>
                <span class="row-text">
                  <span class="row-title">${escapeHtml(it.name)}</span>
                  ${it.quantity || it.store ? `<span class="row-sub">${escapeHtml([it.quantity, it.store].filter(Boolean).join(" · "))}</span>` : ""}
                </span>
              </button>
              <button class="row-del-btn" type="button" data-grocery-del="${escapeHtml(it.id)}" aria-label="Supprimer">✕</button>
            </div>
          `
        )
        .join("");
      return `
        <div class="section-block" style="margin-bottom:14px;">
          <div class="group-heading">
            <span>${escapeHtml(aisle)}</span>
            <span>${group.length}</span>
          </div>
          <div class="touch-list">${rows}</div>
        </div>
      `;
    }).filter(Boolean);

    container.innerHTML = blocks.join("");
  }

  function renderAll() {
    updateSyncPill();
    renderCaptures();
    renderHabits();
    renderGroceries();
  }

  // =========================================================================
  // Actions utilisateur & Dictée vocale Web Speech API (fr-FR)
  // =========================================================================

  async function submitCapture() {
    const inp = $("capture-input");
    const text = (inp.value || "").trim();
    if (!text) {
      inp.focus();
      return;
    }
    state.captures.unshift({
      id: uid("cap"),
      text,
      synced: false,
      created_at: new Date().toISOString(),
    });
    inp.value = "";
    saveState();
    renderCaptures();

    if (hasValidToken() && navigator.onLine) {
      try {
        await pushPendingCaptures();
        renderCaptures();
        showToast("Envoyé vers SmartPlanner Inbox !");
      } catch {
        showToast("Enregistré hors-ligne (synchro dès retour réseau).");
      }
    } else {
      showToast("Enregistré dans la file Inbox locale !");
    }
  }

  let _recognition = null;
  let _listening = false;

  function toggleVoiceRecognition() {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      showToast("Dictée vocale non supportée sur ce navigateur.");
      return;
    }
    const micBtn = $("btn-mic");
    if (_listening && _recognition) {
      _recognition.stop();
      return;
    }
    _recognition = new SpeechRec();
    _recognition.lang = "fr-FR";
    _recognition.interimResults = true;
    _recognition.continuous = false;

    _recognition.onstart = () => {
      _listening = true;
      micBtn.classList.add("listening");
    };
    _recognition.onresult = (ev) => {
      let transcript = "";
      for (let i = 0; i < ev.results.length; i += 1) {
        transcript += ev.results[i][0].transcript;
      }
      $("capture-input").value = transcript.trim();
    };
    _recognition.onerror = () => {
      showToast("Micro interrompu — réessaie.");
    };
    _recognition.onend = () => {
      _listening = false;
      micBtn.classList.remove("listening");
    };
    _recognition.start();
  }

  function addHabit() {
    const inp = $("habit-add-input");
    const slotSel = $("habit-slot-select");
    const title = (inp.value || "").trim();
    if (!title) {
      inp.focus();
      return;
    }
    state.habits.push({
      id: uid("h"),
      title,
      time_slot: slotSel ? slotSel.value : "morning",
      checked_today: false,
    });
    inp.value = "";
    saveState();
    renderHabits();
    syncAllNow(true);
  }

  function addGrocery() {
    const inp = $("grocery-add-input");
    const name = (inp.value || "").trim();
    if (!name) {
      inp.focus();
      return;
    }
    state.groceries.unshift({
      id: uid("g"),
      name,
      quantity: "",
      store: "E.Leclerc Express",
      aisle: classifyAisle(name),
      checked: false,
    });
    inp.value = "";
    saveState();
    renderGroceries();
    syncAllNow(true);
  }

  // =========================================================================
  // Initialisation & Écouteurs
  // =========================================================================

  function init() {
    const nowLabel = new Intl.DateTimeFormat("fr-FR", {
      weekday: "long",
      day: "numeric",
      month: "long",
    }).format(new Date());
    $("today-date-label").textContent = nowLabel.charAt(0).toUpperCase() + nowLabel.slice(1);
    $("google-client-id-input").value = state.clientId || "";

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => setTab(btn.dataset.tab));
    });

    $("btn-send-capture").addEventListener("click", submitCapture);
    $("btn-mic").addEventListener("click", toggleVoiceRecognition);
    document.querySelectorAll(".chip[data-sample]").forEach((chip) => {
      chip.addEventListener("click", () => {
        $("capture-input").value = chip.dataset.sample;
        $("capture-input").focus();
      });
    });

    $("btn-habit-add").addEventListener("click", addHabit);
    $("habit-add-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        addHabit();
      }
    });
    $("habits-groups-container").addEventListener("click", (ev) => {
      const toggleBtn = ev.target.closest("button[data-habit-toggle]");
      if (toggleBtn) {
        const hid = toggleBtn.dataset.habitToggle;
        state.habits = state.habits.map((h) =>
          h.id === hid ? { ...h, checked_today: !h.checked_today } : h
        );
        saveState();
        renderHabits();
        syncAllNow(true);
        return;
      }
      const delBtn = ev.target.closest("button[data-habit-del]");
      if (delBtn) {
        state.habits = state.habits.filter((h) => h.id !== delBtn.dataset.habitDel);
        saveState();
        renderHabits();
      }
    });

    $("btn-grocery-add").addEventListener("click", addGrocery);
    $("grocery-add-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        addGrocery();
      }
    });
    $("btn-clear-checked-groceries").addEventListener("click", () => {
      state.groceries = state.groceries.filter((g) => !g.checked);
      saveState();
      renderGroceries();
      showToast("Articles cochés retirés.");
    });
    $("groceries-groups-container").addEventListener("click", (ev) => {
      const toggleBtn = ev.target.closest("button[data-grocery-toggle]");
      if (toggleBtn) {
        const gid = toggleBtn.dataset.groceryToggle;
        state.groceries = state.groceries.map((g) =>
          g.id === gid ? { ...g, checked: !g.checked } : g
        );
        saveState();
        renderGroceries();
        syncAllNow(true);
        return;
      }
      const delBtn = ev.target.closest("button[data-grocery-del]");
      if (delBtn) {
        state.groceries = state.groceries.filter((g) => g.id !== delBtn.dataset.groceryDel);
        saveState();
        renderGroceries();
      }
    });

    $("btn-sync-sheet").addEventListener("click", () => {
      $("sync-sheet-backdrop").classList.remove("hidden");
    });
    $("btn-close-sync-sheet").addEventListener("click", () => {
      $("sync-sheet-backdrop").classList.add("hidden");
    });
    $("sync-sheet-backdrop").addEventListener("click", (ev) => {
      if (ev.target === $("sync-sheet-backdrop")) {
        $("sync-sheet-backdrop").classList.add("hidden");
      }
    });
    $("btn-google-connect").addEventListener("click", startGoogleOAuth);
    $("btn-google-disconnect").addEventListener("click", () => {
      state.accessToken = "";
      state.tokenExpiry = 0;
      state.listIds = {};
      saveState();
      updateSyncPill();
      $("sync-sheet-backdrop").classList.add("hidden");
      showToast("Déconnecté de Google Tasks.");
    });
    $("btn-sync-now").addEventListener("click", () => syncAllNow(false));

    window.addEventListener("online", () => syncAllNow(true));
    window.addEventListener("offline", updateSyncPill);

    // Ouverture toujours sur Capturer par défaut
    setTab("capture");
    renderAll();

    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    }
    if (hasValidToken() && navigator.onLine) {
      syncAllNow(true);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
