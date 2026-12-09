/**
 * SmartPlanner — Vue Aujourd'hui, Sidebar, Carte À valider & Idées (`window.SmartPlanner.views.overview`).
 * Regroupe le focus immédiat, les priorités, l'agenda 14 jours, la carte d'approbation unifiée et les idées en vrac.
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const { MOBILE_KIND_LABELS, state } = sp.state;
  const { callApi } = sp.bridge;
  const {
    escapeHtml,
    formatDurationCompact,
    formatShortDayNumber,
    formatSlotTimeRange,
    formatRelativeMinutes,
    toLocalIsoDate,
    isCommuteEvent,
    extractEventRoomAndIcs,
    classifyTodoBucket,
    formatMobileInboxSubtitle,
  } = sp.formatters;
  const { showToast, renderEmptyState } = sp.components;

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

  let _hooks = {};
  function configure(hooks = {}) {
    _hooks = { ..._hooks, ...hooks };
  }

  const applyAgendaPayload = (...a) => _hooks.applyAgendaPayload && _hooks.applyAgendaPayload(...a);
  const getTaskRemainingDuration = (...a) => (_hooks.getTaskRemainingDuration ? _hooks.getTaskRemainingDuration(...a) : 30);
  const renderDeadlineBadgeHtml = (...a) => (_hooks.renderDeadlineBadgeHtml ? _hooks.renderDeadlineBadgeHtml(...a) : "");
  const renderGroceryList = (...a) => _hooks.renderGroceryList && _hooks.renderGroceryList(...a);
  const renderProposalsList = (...a) => _hooks.renderProposalsList && _hooks.renderProposalsList(...a);
  const renderTasksFreeSlots = (...a) => _hooks.renderTasksFreeSlots && _hooks.renderTasksFreeSlots(...a);
  const renderTasksList = (...a) => _hooks.renderTasksList && _hooks.renderTasksList(...a);
  const showPostConfirmToast = (...a) => _hooks.showPostConfirmToast && _hooks.showPostConfirmToast(...a);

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
      todosContainer.innerHTML = renderEmptyState({
        title: "Rien à faire pour l'instant.",
        description: "Note une priorité rapide ci-dessus ou organise ta semaine depuis l'onglet Tâches.",
        actionLabel: "+ Ajouter une tâche",
        actionAttr: "data-empty-focus",
        actionValue: "today-quick-task-input",
        secondaryLabel: "Ouvrir Tâches",
        secondaryAttr: "data-empty-nav",
        secondaryValue: "tasks:todo",
      });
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
      upcomingContainer.innerHTML = renderEmptyState({
        title: "Aucun événement prévu sur les 14 prochains jours.",
        description: "Importe ton emploi du temps (.ics) ou connecte Google Agenda pour remplir ta semaine.",
        actionLabel: "Configurer l'agenda",
        actionAttr: "data-empty-nav",
        actionValue: "settings:agenda",
      });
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
      listEl.innerHTML = renderEmptyState({
        title: "Aucune idée enregistrée pour le moment.",
        description: "Garde ici tes notes sans date ni durée : tu pourras les convertir en tâche en un clic.",
        actionLabel: "+ Noter une idée",
        actionAttr: "data-empty-focus",
        actionValue: "idea-quick-input",
      });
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

  const overviewView = {
    configure,
    renderOverviewSyncBadge,
    renderSidebarStatus,
    findCompatibleFreeSlotForTask,
    renderTodayTodoRowHtml,
    renderOverviewPanel,
    renderIdeasBoard,
    renderApprovalsCard,
    handleValidateMobileCapture,
    handleDismissMobileCapture,
    handleConfirmSingleProposal,
    handleIdeaAction,
  };

  sp.views = sp.views || {};
  sp.views.overview = overviewView;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = overviewView;
  }
})(typeof window !== "undefined" ? window : globalThis);
