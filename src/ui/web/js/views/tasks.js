/**
 * SmartPlanner — Vue Tâches & Propositions (`window.SmartPlanner.views.tasks`).
 * Gère le formulaire de tâches, les échéances, la liste À faire, la génération IA/locale,
 * la validation des créneaux proposés et l'import vocal SmartPlanner Inbox.
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const { FULL_WEEKDAY_NAMES, state } = sp.state;
  const { callApi } = sp.bridge;
  const {
    escapeHtml,
    formatDurationCompact,
    formatShortDayNumber,
    formatSlotTimeRange,
    computeDeadlinePresetIso: _computeDeadlinePresetIso,
    getDeadlineUrgencyInfo: _getDeadlineUrgencyInfo,
    renderDeadlineBadgeHtml: _renderDeadlineBadgeHtml,
    isFixedEventTitle,
  } = sp.formatters;
  const {
    showToast,
    syncDeadlinePillElement: _syncDeadlinePillElement,
    renderEmptyState,
  } = sp.components;

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

  let _hooks = {};
  function configure(hooks = {}) {
    _hooks = { ..._hooks, ...hooks };
  }

  const applyAgendaPayload = (...a) => _hooks.applyAgendaPayload && _hooks.applyAgendaPayload(...a);
  const renderOverviewPanel = (...a) => _hooks.renderOverviewPanel && _hooks.renderOverviewPanel(...a);
  const renderApprovalsCard = (...a) => _hooks.renderApprovalsCard && _hooks.renderApprovalsCard(...a);

  let _taskSeq = 1;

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

  function computeDeadlinePresetIso(preset, baseNow = null) {
    return _computeDeadlinePresetIso(preset, baseNow || getNowDateRef());
  }

  function getDeadlineUrgencyInfo(dueDateStr, baseNow = null) {
    return _getDeadlineUrgencyInfo(dueDateStr, baseNow || getNowDateRef());
  }

  function renderDeadlineBadgeHtml(dueDateStr, baseNow = null) {
    return _renderDeadlineBadgeHtml(dueDateStr, baseNow || getNowDateRef());
  }

  function syncDeadlinePillElement(inputEl, labelEl, clearEl, pillBtnEl) {
    _syncDeadlinePillElement(inputEl, labelEl, clearEl, pillBtnEl, getNowDateRef());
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
      parts.push(
        renderEmptyState({
          title: "Aucune tâche à planifier pour le moment.",
          description: "Écris une tâche ci-dessus avec sa durée ou son échéance, puis place-la dans ta semaine.",
          actionLabel: "+ Ajouter une tâche",
          actionAttr: "data-empty-focus",
          actionValue: "task-input",
        })
      );
    } else {
      state.tasks.forEach((task, idx) => {
        if (state.editingTaskId === task.id) {
          parts.push(`
            <div class="task-item is-editing">
              <span class="task-index">${idx + 1}</span>
              <div class="task-edit-fields">
                <input class="task-edit-input" data-id="${escapeHtml(task.id)}" value="${escapeHtml(task.raw_text)}" aria-label="Intitulé de la tâche" />
                <input class="input input-compact task-edit-desc-input" data-id="${escapeHtml(task.id)}" placeholder="Description / contraintes de placement..." value="${escapeHtml(task.description || "")}" aria-label="Description de la tâche" />
              </div>
              <div class="task-actions">
                <button class="btn btn-secondary btn-sm" data-action="save-edit" data-id="${escapeHtml(task.id)}" type="button">Enregistrer</button>
                <button class="btn btn-ghost btn-sm" data-action="cancel-edit" data-id="${escapeHtml(task.id)}" type="button">Annuler</button>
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
                <button class="btn btn-secondary btn-sm task-schedule-btn" data-action="schedule-now" data-id="${escapeHtml(task.id)}" type="button" title="Placer immédiatement sur le prochain créneau libre compatible">Placer</button>
                <button class="btn btn-ghost btn-sm task-edit-btn" data-action="edit" data-id="${escapeHtml(task.id)}" type="button">Modifier</button>
                <button class="icon-btn danger" data-action="delete" data-id="${escapeHtml(task.id)}" type="button" title="Supprimer cette tâche" aria-label="Supprimer cette tâche">✕</button>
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
    if (state.proposals.length === 0) {
      renderProposalsList();
    }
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
      const hasTasks = state.tasks.length > 0;
      container.innerHTML = hasTasks
        ? renderEmptyState({
            title: "Prêt à placer tes tâches.",
            description: "Propose un planning optimisé ou place-les tout de suite sur tes prochains créneaux libres.",
            actionLabel: "Proposer un planning",
            actionAttr: "data-empty-click",
            actionValue: "btn-generate-ai",
            secondaryLabel: "Placer sans IA",
            secondaryAttr: "data-empty-click",
            secondaryValue: "btn-generate-local",
          })
        : renderEmptyState({
            title: "Aucun créneau proposé pour l'instant.",
            description: "Ajoute d'abord une tâche à gauche, puis lance la planification ou clique un créneau libre ci-dessous.",
            actionLabel: "+ Écrire une tâche",
            actionAttr: "data-empty-focus",
            actionValue: "task-input",
          });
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

  const tasksView = {
    configure,
    syncVoiceInboxIntoTasks,
    readTaskOptionsFromForm,
    persistTodoTasks,
    addTask,
    getNowDateRef,
    computeDeadlinePresetIso,
    getDeadlineUrgencyInfo,
    renderDeadlineBadgeHtml,
    syncDeadlinePillElement,
    syncTaskDeadlinePill,
    removeTask,
    startEditTask,
    commitEditTask,
    renderTasksList,
    renderProposalsList,
    renderTasksFreeSlots,
    updateTaskActionButtons,
    updateIdeaAddButton,
    updateAppointmentAddButton,
    updateConfirmButton,
    handleGenerateAi,
    handleGenerateLocal,
    handleCancelAiToFastMode,
    showPostConfirmToast,
    handleConfirmProposals,
    getTaskRemainingDuration,
    getCompatibleTasksForSlot,
    handleScheduleTaskNow,
  };

  sp.views = sp.views || {};
  sp.views.tasks = tasksView;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = tasksView;
  }
})(typeof window !== "undefined" ? window : globalThis);
