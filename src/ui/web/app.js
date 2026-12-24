/**
 * SmartPlanner — Frontend SPA autonome ("Midnight Slate", pywebview Edge WebView2)
 * Communique avec Python via `window.pywebview.api.*` (Promises asynchrones non-bloquantes).
 */

(() => {
  "use strict";

  const SP = window.SmartPlanner || {};
  const { state } = SP.state;
  const { callApi } = SP.bridge;
  const {
    showToast,
    applyThemeAndColors: _applyThemeAndColors,
  } = SP.components;
  const {
    setTasksSubtab,
    setGroceriesSubtab,
    setSettingsSubtab,
    setWeekDrawerOpen,
    navigate,
    restoreAllSubtabs,
  } = SP.navigation;
  const {
    renderTransportSummary,
    applyProfileUi,
    openProfilePickerModal,
    closeProfilePickerModal,
    setSelectedOnboardGeo,
    handleCompleteOnboarding,
    handleSwitchProfile,
    handleRenameProfile,
    handleDeleteProfile,
    handlePickFlexibleActivity,
  } = SP.profile;
  const {
    syncVoiceInboxIntoTasks,
    persistTodoTasks,
    addTask,
    getNowDateRef,
    computeDeadlinePresetIso,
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
  } = SP.views.tasks;
  const {
    renderSidebarStatus,
    renderOverviewPanel,
    renderIdeasBoard,
    renderApprovalsCard,
    handleValidateMobileCapture,
    handleDismissMobileCapture,
    handleConfirmSingleProposal,
    handleIdeaAction,
  } = SP.views.overview;
  const {
    handleChangeWeek,
    renderWeekGrid,
    closeAllEventMenus,
    renderWorkIntensityPills,
    handleSetWorkIntensity,
    collectAvailableFreeSlots,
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
  } = SP.views.week;
  const {
    nextGroceryId,
    renderAppointmentBanner,
    renderAppointmentRequests,
    renderAppointmentMatches,
    handleAddAppointmentRequest,
    handleDeleteAppointmentRequest,
    handleSearchAppointmentSlots,
    handleConfirmAndBookAppointment,
    addMealEntry,
    removeMealEntry,
    renderMealsList,
    renderMealIngredientsPreview,
    handleSuggestWeeklyMeals,
    handleGenerateGroceriesFromMeals,
    handleConfirmMealGroceries,
    populateStoreSelect,
    focusAddInStore,
    renderGroceryQuickAdds,
    updateOptimizeGroceriesButton,
    persistGroceryItemsAsync,
    addGroceryItem,
    removeGroceryItem,
    toggleGroceryItemChecked,
    renderGroceryList,
    renderGroceryPlan,
    handleOptimizeGroceries,
    handleConfirmGrocerySlot,
    renderProactiveAppointments,
    handleAssistBookAppointment,
    updateDriveLaunchButton,
    renderDriveReminder,
    renderRecurringGroceriesList,
    persistRecurringGroceries,
    handleAddRecurringGrocery,
    handleDriveAddLastMinute,
    handleLaunchDriveCart,
  } = SP.views.groceries;
  const {
    renderTransvillesStatus,
    handleUpdateTransvilles,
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
    handleTestOllama,
    renderTasksApiStatus,
    handleTestTasksApi,
    renderUpdateStatus,
    handleCheckForUpdates,
    handleStartUpdateDownload,
    handleApplyUpdate,
  } = SP.views.settings;
  const {
    closeGlobalQuickMenu,
    closeQuickModal,
    openQuickModal,
  } = SP.quickModal;

  const $ = (id) => document.getElementById(id);

  function applyThemeAndColors(presetKey, categoryColors) {
    return _applyThemeAndColors(presetKey, categoryColors, state.themePresets);
  }

  // =========================================================================
  // Rendu Sidebar & État global
  // =========================================================================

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

  // Câblage des événements DOM & Initialisation
  // =========================================================================

  function bindEvents() {
    // Sidebar navigation
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => navigate(btn.dataset.view));
    });
    $("sidebar-status-card").addEventListener("click", () => navigate("settings", "agenda"));
    if ($("btn-switch-profile")) {
      $("btn-switch-profile").addEventListener("click", () => {
        const hasProfiles = Array.isArray(state.availableProfiles) && state.availableProfiles.length > 0;
        openProfilePickerModal(true, hasProfiles ? "picker" : "create");
      });
    }
    if ($("btn-reopen-onboarding")) {
      $("btn-reopen-onboarding").addEventListener("click", () => openProfilePickerModal(true, "edit"));
    }
    if ($("btn-settings-create-profile")) {
      $("btn-settings-create-profile").addEventListener("click", () => openProfilePickerModal(true, "create"));
    }
    if ($("btn-picker-create-profile")) {
      $("btn-picker-create-profile").addEventListener("click", () => openProfilePickerModal(true, "create"));
    }
    if ($("btn-onboard-back-picker")) {
      $("btn-onboard-back-picker").addEventListener("click", () => openProfilePickerModal(true, "picker"));
    }
    if ($("profile-picker-grid")) {
      $("profile-picker-grid").addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-pick-profile]");
        if (btn) handleSwitchProfile(btn.dataset.pickProfile);
      });
    }
    if ($("settings-profiles-list")) {
      $("settings-profiles-list").addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-prof-action]");
        if (!btn) return;
        const { profAction, profId, profLabel } = btn.dataset;
        if (profAction === "switch") handleSwitchProfile(profId);
        if (profAction === "rename") handleRenameProfile(profId, profLabel || "");
        if (profAction === "delete") handleDeleteProfile(profId, profLabel || "");
      });
    }
    if ($("onboarding-form")) {
      $("onboarding-form").addEventListener("submit", handleCompleteOnboarding);
    }

    // Auto-complétion d'adresse BAN (Onboarding + Réglages Transports)
    function attachBanAutocomplete(inputId, listId, onSelect) {
      const inp = $(inputId);
      const list = $(listId);
      if (!inp || !list) return;
      let debounceTimer = null;
      inp.addEventListener("input", () => {
        const q = inp.value.trim();
        if (debounceTimer) clearTimeout(debounceTimer);
        if (q.length < 3) {
          list.innerHTML = "";
          list.classList.add("hidden");
          return;
        }
        debounceTimer = setTimeout(async () => {
          try {
            const res = await callApi("autocomplete_address_ban", q);
            const items = (res && Array.isArray(res.suggestions)) ? res.suggestions : [];
            if (items.length === 0) {
              list.innerHTML = "";
              list.classList.add("hidden");
              return;
            }
            list.innerHTML = items
              .map((it, idx) => `<button type="button" class="ban-suggestion-item" data-idx="${idx}">${escapeHtml(it.label)}</button>`)
              .join("");
            list._items = items;
            list.classList.remove("hidden");
          } catch (_e) {
            list.classList.add("hidden");
          }
        }, 250);
      });
      list.addEventListener("click", (ev) => {
        const btn = ev.target.closest(".ban-suggestion-item");
        if (!btn) return;
        const item = (list._items || [])[parseInt(btn.dataset.idx, 10)];
        if (item) {
          inp.value = item.label;
          list.classList.add("hidden");
          if (typeof onSelect === "function") onSelect(item);
        }
      });
      document.addEventListener("click", (ev) => {
        if (!inp.contains(ev.target) && !list.contains(ev.target)) {
          list.classList.add("hidden");
        }
      });
    }
    if (SP.profile && typeof SP.profile.initOnboardingPlacePickers === "function") {
      SP.profile.initOnboardingPlacePickers();
    }
    if (SP.views && SP.views.settings && typeof SP.views.settings.initSettingsPlacePickers === "function") {
      SP.views.settings.initSettingsPlacePickers();
    }
    attachBanAutocomplete("input-transport-home-address", "transport-address-suggestions", () => {
      handleGeocodeAddress();
    });
    if ($("btn-profile-modal-close")) {
      $("btn-profile-modal-close").addEventListener("click", closeProfilePickerModal);
    }
    if ($("profile-launch-backdrop")) {
      $("profile-launch-backdrop").addEventListener("click", (ev) => {
        if (ev.target === $("profile-launch-backdrop")) {
          const closeBtn = $("btn-profile-modal-close");
          if (!closeBtn || !closeBtn.classList.contains("hidden")) {
            closeProfilePickerModal();
          }
        }
      });
    }
    $("btn-planning-open-settings").addEventListener("click", () => navigate("settings", "transport"));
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
      if (action === "schedule-now") handleScheduleTaskNow(id);
      if (action === "delete") removeTask(id);
      if (action === "edit") startEditTask(id);
      if (action === "cancel-edit") {
        state.editingTaskId = null;
        renderTasksList();
      }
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
    if ($("btn-geocode-address")) {
      $("btn-geocode-address").addEventListener("click", handleGeocodeAddress);
    }
    $("btn-import-ics").addEventListener("click", handleImportLocalIcs);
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
    if ($("btn-test-ollama")) {
      $("btn-test-ollama").addEventListener("click", handleTestOllama);
    }
    if ($("btn-test-tasks-api")) {
      $("btn-test-tasks-api").addEventListener("click", handleTestTasksApi);
    }
    if ($("btn-check-updates")) {
      $("btn-check-updates").addEventListener("click", handleCheckForUpdates);
    }
    if ($("btn-download-update")) {
      $("btn-download-update").addEventListener("click", handleStartUpdateDownload);
    }
    if ($("btn-apply-update")) {
      $("btn-apply-update").addEventListener("click", handleApplyUpdate);
    }
    $("btn-save-settings").addEventListener("click", () => handleSaveSettings({ auto: false }));

    // Enregistrement automatique des réglages (selects, toggles, cases à cocher, champs texte)
    [
      "sel-ai-provider",
      "input-ollama-timeout",
      "sel-sleep-start",
      "sel-sleep-end",
      "input-morning-prep",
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
      "sel-transport-campus-pack",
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
            if (state.config && state.config.transport) {
              state.config.transport.commute_mode = el.value || "transit";
            }
            renderTransportSummary();
            if (sp.views && sp.views.settings && sp.views.settings.renderNearbyStops) {
              sp.views.settings.renderNearbyStops(state.config && state.config.transport);
            }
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
      "input-ollama-url",
      "input-ollama-model",
      "input-party-keywords",
      "input-transport-home-address",
      "input-profile-city",
      "input-transport-tram-stop",
      "input-parents-home-address",
      "input-main-train-route",
      "input-id-firstname",
      "input-id-lastname",
      "input-id-phone",
      "input-id-email",
      "input-ai-proxy-url",
      "input-update-manifest-url",
      "input-tasks-api-url",
      "input-tasks-api-token",
    ].forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.addEventListener("input", () => {
        if (id === "input-transport-home-address" && $("input-place-home")) {
          $("input-place-home").value = el.value;
        }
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

    // Panier récurrent & Drive (enseigne configurable)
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
      $("sel-drive-provider").addEventListener("change", () => {
        const customInput = $("input-drive-provider-custom");
        if (customInput) {
          const isCustom = $("sel-drive-provider").value === "__custom__";
          customInput.classList.toggle("hidden", !isCustom);
          if (isCustom) customInput.focus();
        }
        renderDriveReminder();
      });
    }
    if ($("input-drive-provider-custom")) {
      $("input-drive-provider-custom").addEventListener("input", renderDriveReminder);
    }
    if ($("rec-grocery-store")) {
      $("rec-grocery-store").addEventListener("change", () => {
        const customRec = $("rec-grocery-store-custom");
        if (customRec) {
          const isCustom = $("rec-grocery-store").value === "__custom__";
          customRec.classList.toggle("hidden", !isCustom);
          if (isCustom) customRec.focus();
        }
      });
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
    SP.views.tasks.configure({
      applyAgendaPayload,
      renderOverviewPanel,
      renderApprovalsCard,
    });
    SP.views.overview.configure({
      applyAgendaPayload,
      getTaskRemainingDuration,
      renderDeadlineBadgeHtml,
      renderGroceryList,
      renderProposalsList,
      renderTasksFreeSlots,
      renderTasksList,
      showPostConfirmToast,
    });
    SP.views.week.configure({
      applyAgendaPayload,
      closeQuickModal,
      getCompatibleTasksForSlot,
      getNowDateRef,
      getTaskRemainingDuration,
      renderApprovalsCard,
      renderOverviewPanel,
      renderProposalsList,
      renderTasksList,
    });
    SP.views.groceries.configure({
      applyAgendaPayload,
      refreshAgenda,
      updateAppointmentAddButton,
    });
    SP.views.settings.configure({
      applyAgendaPayload,
      closeQuickModal,
      populateStoreSelect,
      renderAppointmentBanner,
      renderAppointmentMatches,
      renderAppointmentRequests,
      renderDriveReminder,
      renderGroceryList,
      renderMealIngredientsPreview,
      renderMealsList,
      renderOverviewPanel,
      renderProactiveAppointments,
      renderProposalsList,
      renderRecurringGroceriesList,
      renderTasksList,
      renderWorkIntensityPills,
    });
    SP.quickModal.configure({
      nextGroceryId,
      addTask,
      applyAgendaPayload,
      computeDeadlinePresetIso,
      getNowDateRef,
      handleDismissIcsCourse,
      handleDismissMobileCapture,
      handleValidateMobileCapture,
      persistDynamicRules,
      persistGroceryItemsAsync,
      refreshAgenda,
      renderAppointmentRequests,
      renderApprovalsCard,
      renderDynamicRulesList,
      renderGroceryList,
      renderIdeasBoard,
      renderOverviewPanel,
      renderProposalsList,
      syncDeadlinePillElement,
    });
    const onboardMiniMap =
      SP.placesMap && typeof SP.placesMap.createPlacesMiniMap === "function"
        ? SP.placesMap.createPlacesMiniMap("onboard-places-map", { compact: true })
        : null;
    const settingsMiniMap =
      SP.placesMap && typeof SP.placesMap.createPlacesMiniMap === "function"
        ? SP.placesMap.createPlacesMiniMap("settings-places-map", { compact: false })
        : null;

    SP.views.settings.configure({
      onSettingsPlacesChanged: (places) => {
        if (settingsMiniMap) settingsMiniMap.update(places);
      },
    });
    SP.profile.configure({
      populateSettingsForm,
      applyAgendaPayload,
      renderProactiveAppointments,
      renderTasksList,
      renderProposalsList,
      renderGroceryQuickAdds,
      renderGroceryPlan,
      renderRoutinesPanel,
      renderOverviewPanel,
      renderSidebarStatus,
      renderSettingsGoogleStatus,
      addTask,
      collectAvailableFreeSlots,
      openPlaceTaskInGapModal,
      onOnboardPlacesChanged: (places) => {
        if (onboardMiniMap) onboardMiniMap.update(places);
      },
    });
    bindEvents();
    if (SP.components && typeof SP.components.enhanceNumberInputs === "function") {
      SP.components.enhanceNumberInputs(document);
      const qmBody = $("quick-modal-body");
      if (qmBody && typeof MutationObserver === "function") {
        const numObserver = new MutationObserver(() => {
          SP.components.enhanceNumberInputs(qmBody);
        });
        numObserver.observe(qmBody, { childList: true, subtree: true });
      }
    }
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
      state.appVersion = initData.version || "0.5.0-universal";
      renderUpdateStatus({ status: "idle", current_version: state.appVersion });
      state.config = initData.config;
      state.profileUi = initData.profile_ui || null;
      state.availableProfiles = initData.available_profiles || [];
      state.campusPackActive = Boolean(initData.campus_pack_active);
      state.themePresets = initData.theme_presets || {};
      state.googleConnected = Boolean(initData.google_connected);
      state.googleEmail = initData.google_email || null;
      state.calendars = initData.calendars || [];
      if (initData.agenda) {
        applyAgendaPayload(initData.agenda);
      }
      populateSettingsForm(state.config);
      if (initData.tasks_api_status && initData.tasks_api_status.base_url) {
        renderTasksApiStatus(initData.tasks_api_status);
      }
      applyProfileUi();
      renderGroceryQuickAdds();
      restoreAllSubtabs();
      if (initData.needs_onboarding) {
        openProfilePickerModal(false, "create");
      } else if (initData.prompt_profile_on_launch && state.availableProfiles.length > 0) {
        openProfilePickerModal(true, "picker");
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
