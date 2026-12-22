/**
 * SmartPlanner — Module État & Constantes partagées (`window.SmartPlanner.state`).
 * Point d'entrée unique de l'état SPA et de la remise à zéro isolée par profil.
 */
(function (root) {
  "use strict";

  const WEEKDAY_NAMES = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"];
  const FULL_WEEKDAY_NAMES = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"];
  const SHORT_WD_LOWER = ["dim.", "lun.", "mar.", "mer.", "jeu.", "ven.", "sam."];

  const TIME_OPTIONS = {
    sleepStart: ["21:30", "22:00", "22:30", "23:00", "23:30", "00:00", "00:30", "01:00"],
    sleepEnd: ["06:00", "06:30", "07:00", "07:30", "08:00", "08:30", "09:00", "09:30"],
    lunchStart: ["11:30", "11:45", "12:00", "12:15", "12:30", "13:00"],
    lunchEnd: ["12:45", "13:00", "13:15", "13:30", "13:45", "14:00", "14:30"],
    dinnerStart: ["18:30", "19:00", "19:30", "20:00", "20:30"],
    dinnerEnd: ["19:30", "20:00", "20:30", "21:00", "21:30", "22:00"],
    partyWake: ["09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00"],
  };

  const SUBTAB_STORAGE = {
    tasks: "sp_subtab_tasks",
    groceries: "sp_subtab_groceries",
    settings: "sp_subtab_settings",
  };

  const HABIT_SLOTS = [
    { key: "morning", label: "Matin" },
    { key: "noon", label: "Midi" },
    { key: "evening", label: "Soir" },
  ];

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

  const GROCERY_AISLE_ORDER = ["Frais", "Épicerie", "Hygiène", "Autre"];
  const GROCERY_HISTORY_KEY = "smartplanner_grocery_history_v1";

  const MOBILE_KIND_LABELS = {
    grocery: "Courses",
    event: "Agenda",
    task: "Tâche",
    idea: "Idée",
  };

  function createInitialState() {
    return {
      activeView: "overview",
      tasksSubtab: "todo",
      groceriesSubtab: "list",
      settingsSubtab: "appearance",
      weekDrawerUserToggled: false,
      profileUi: null,
      availableProfiles: [],
      campusPackActive: false,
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
      appVersion: "0.4.1-universal",
      updateStatus: null,
      isCheckingUpdates: false,
      updatePollTimer: null,
    };
  }

  /**
   * Réinitialise les données liées au profil actif lors d'un basculement
   * (garantit l'isolation stricte entre profils locaux).
   */
  function resetProfileScopedState(targetState) {
    if (!targetState) return targetState;
    targetState.weekOffset = 0;
    targetState.tasks = [];
    targetState.ideaNotes = [];
    targetState.mobileInbox = [];
    targetState.editingTaskId = null;
    targetState.proposals = [];
    targetState.unscheduledTasks = [];
    targetState.partyNotes = [];
    targetState.assistantSummary = "";
    targetState.fallbackUsed = false;
    targetState.fallbackReason = "";
    targetState.groceryPlan = null;
    targetState.mealPreviewItems = [];
    targetState.mealPreviewSummary = "";
    targetState.appointmentMatches = [];
    targetState.bannerAppointmentMatch = null;
    targetState.voiceInboxTasks = [];
    targetState.dismissedInboxIds = new Set();
    targetState.proactiveAppointments = [];
    targetState.routines = [];
    return targetState;
  }

  const stateModule = {
    WEEKDAY_NAMES,
    FULL_WEEKDAY_NAMES,
    SHORT_WD_LOWER,
    TIME_OPTIONS,
    SUBTAB_STORAGE,
    HABIT_SLOTS,
    CATEGORY_TO_CSS_PREFIX,
    GROCERY_AISLE_ORDER,
    GROCERY_HISTORY_KEY,
    MOBILE_KIND_LABELS,
    createInitialState,
    resetProfileScopedState,
    state: createInitialState(),
  };

  root.SmartPlanner = root.SmartPlanner || {};
  root.SmartPlanner.state = stateModule;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = stateModule;
  }
})(typeof window !== "undefined" ? window : globalThis);
