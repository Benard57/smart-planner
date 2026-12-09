/**
 * SmartPlanner — Vue Semaine, Créneaux libres & Routines (`window.SmartPlanner.views.week`).
 * Gère la grille 7 jours, les cours annulés réversibles, le report/édition/suppression d'événements,
 * le placement direct sur créneau libre et le suivi des habitudes Matin/Midi/Soir.
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const { HABIT_SLOTS, state } = sp.state;
  const { callApi } = sp.bridge;
  const {
    escapeHtml,
    formatDurationCompact,
    formatShortDayNumber,
    formatSlotTimeRange,
    toLocalIsoDate,
    normalizeHabitSlot,
  } = sp.formatters;
  const { showToast } = sp.components;
  const { setWeekDrawerOpen } = sp.navigation;

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

  let _hooks = {};
  function configure(hooks = {}) {
    _hooks = { ..._hooks, ...hooks };
  }

  const applyAgendaPayload = (...a) => _hooks.applyAgendaPayload && _hooks.applyAgendaPayload(...a);
  const closeQuickModal = (...a) => _hooks.closeQuickModal && _hooks.closeQuickModal(...a);
  const getCompatibleTasksForSlot = (...a) => (_hooks.getCompatibleTasksForSlot ? _hooks.getCompatibleTasksForSlot(...a) : []);
  const getNowDateRef = (...a) => (_hooks.getNowDateRef ? _hooks.getNowDateRef(...a) : new Date());
  const getTaskRemainingDuration = (...a) => (_hooks.getTaskRemainingDuration ? _hooks.getTaskRemainingDuration(...a) : 30);
  const renderApprovalsCard = (...a) => _hooks.renderApprovalsCard && _hooks.renderApprovalsCard(...a);
  const renderOverviewPanel = (...a) => _hooks.renderOverviewPanel && _hooks.renderOverviewPanel(...a);
  const renderProposalsList = (...a) => _hooks.renderProposalsList && _hooks.renderProposalsList(...a);
  const renderTasksList = (...a) => _hooks.renderTasksList && _hooks.renderTasksList(...a);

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
    const isMatteoBasicFit =
      isMatteoProfile
      && /\b(?:basic[\s-]?fit|salle\s+de\s+sport|aller\s+[àa]\s+la\s+salle|muscu(?:lation)?|s[ée]ance\s+(?:de\s+)?sport)\b/i.test(
        taskObj.raw_text || ""
      );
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

  const weekView = {
    configure,
    renderWeekNavState,
    handleChangeWeek,
    computeFreeGaps,
    formatFreeGapLabel,
    renderWeekGrid,
    closeAllEventMenus,
    renderEventPillHtml,
    renderDismissedCoursePillHtml,
    renderWorkIntensityPills,
    handleSetWorkIntensity,
    collectAvailableFreeSlots,
    handlePostponeItem,
    openPostponeModal,
    openEditPlacedEventModal,
    handleReturnPlacedTaskToList,
    handleCompletePlacedTask,
    handleDeletePlacedEvent,
    handleRejectProposal,
    handleAdvanceProposal,
    handleSaveManualProposalTime,
    handleAddImpromptuEvent,
    renderRoutinesPanel,
    handleAddRoutine,
    handleDeleteRoutine,
    handleToggleRoutineDay,
    closeFreeSlotPopover,
    openFreeSlotPopover,
    openPlaceTaskInGapModal,
    handleAssignTaskToFreeSlot,
  };

  sp.views = sp.views || {};
  sp.views.week = weekView;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = weekView;
  }
})(typeof window !== "undefined" ? window : globalThis);
