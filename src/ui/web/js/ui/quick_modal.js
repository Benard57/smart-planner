/**
 * SmartPlanner — Menu « + Ajouter » (raccourci N) & Modale rapide multi-modes (`window.SmartPlanner.quickModal`).
 * Gère les 8 actions rapides (Tâche, Idée, Soirée/imprévu, Événement, Cours à annuler, RDV, Courses, Récurrent)
 * ainsi que la revue de captures mobiles.
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const { state } = sp.state;
  const { callApi } = sp.bridge;
  const { escapeHtml, toLocalIsoDate, classifyGroceryAisle } = sp.formatters;
  const { showToast } = sp.components;
  const { navigate } = sp.navigation;

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

  let _hooks = {};
  function configure(hooks = {}) {
    _hooks = { ..._hooks, ...hooks };
  }

  const nextGroceryId = () => (_hooks.nextGroceryId ? _hooks.nextGroceryId() : `g-${Date.now()}`);
  const addTask = (...a) => _hooks.addTask && _hooks.addTask(...a);
  const applyAgendaPayload = (...a) => _hooks.applyAgendaPayload && _hooks.applyAgendaPayload(...a);
  const computeDeadlinePresetIso = (...a) => (_hooks.computeDeadlinePresetIso ? _hooks.computeDeadlinePresetIso(...a) : "");
  const getNowDateRef = (...a) => (_hooks.getNowDateRef ? _hooks.getNowDateRef(...a) : new Date());
  const handleDismissIcsCourse = (...a) => _hooks.handleDismissIcsCourse && _hooks.handleDismissIcsCourse(...a);
  const handleDismissMobileCapture = (...a) => _hooks.handleDismissMobileCapture && _hooks.handleDismissMobileCapture(...a);
  const handleValidateMobileCapture = (...a) => _hooks.handleValidateMobileCapture && _hooks.handleValidateMobileCapture(...a);
  const persistDynamicRules = (...a) => _hooks.persistDynamicRules && _hooks.persistDynamicRules(...a);
  const persistGroceryItemsAsync = (...a) => _hooks.persistGroceryItemsAsync && _hooks.persistGroceryItemsAsync(...a);
  const refreshAgenda = (...a) => _hooks.refreshAgenda && _hooks.refreshAgenda(...a);
  const renderAppointmentRequests = (...a) => _hooks.renderAppointmentRequests && _hooks.renderAppointmentRequests(...a);
  const renderApprovalsCard = (...a) => _hooks.renderApprovalsCard && _hooks.renderApprovalsCard(...a);
  const renderDynamicRulesList = (...a) => _hooks.renderDynamicRulesList && _hooks.renderDynamicRulesList(...a);
  const renderGroceryList = (...a) => _hooks.renderGroceryList && _hooks.renderGroceryList(...a);
  const renderIdeasBoard = (...a) => _hooks.renderIdeasBoard && _hooks.renderIdeasBoard(...a);
  const renderOverviewPanel = (...a) => _hooks.renderOverviewPanel && _hooks.renderOverviewPanel(...a);
  const renderProposalsList = (...a) => _hooks.renderProposalsList && _hooks.renderProposalsList(...a);
  const syncDeadlinePillElement = (...a) => _hooks.syncDeadlinePillElement && _hooks.syncDeadlinePillElement(...a);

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
          id: nextGroceryId(),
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


  const quickModalApi = {
    configure,
    closeGlobalQuickMenu,
    closeQuickModal,
    openQuickModal,
  };

  sp.quickModal = quickModalApi;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = quickModalApi;
  }
})(typeof window !== "undefined" ? window : globalThis);
