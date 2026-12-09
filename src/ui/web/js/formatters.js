/**
 * SmartPlanner — Module Formateurs & Règles pures (`window.SmartPlanner.formatters`).
 * Fonctions pures sans dépendance DOM : dates, durées, échéances, couleurs, classifications.
 */
(function (root) {
  "use strict";

  const stateMod = (root.SmartPlanner && root.SmartPlanner.state) || {};
  const SHORT_WD_LOWER = stateMod.SHORT_WD_LOWER || ["dim.", "lun.", "mar.", "mer.", "jeu.", "ven.", "sam."];

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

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
    if (slot.start_time && slot.end_time) return `${slot.start_time}–${slot.end_time}`;
    const startStr = slot.start_iso ? String(slot.start_iso).slice(11, 16) : "";
    const endStr = slot.end_iso ? String(slot.end_iso).slice(11, 16) : "";
    if (startStr && endStr) return `${startStr}–${endStr}`;
    return String(slot.time_label || slot.label || "").replace(/\s*[-–]\s*/g, "–");
  }

  function formatRelativeMinutes(mins) {
    if (mins <= 1) return "Imminent";
    if (mins < 60) return `Dans ${mins} min`;
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    return m > 0 ? `Dans ${h}h${String(m).padStart(2, "0")}` : `Dans ${h}h`;
  }

  function toLocalIsoDate(d) {
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function computeDeadlinePresetIso(preset, baseNow = null) {
    const now = baseNow ? new Date(baseNow.getTime()) : new Date();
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
    const now = baseNow || new Date();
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
      const now = baseNow || new Date();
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

  function isFixedEventTitle(rawText) {
    const txt = String(rawText || "").trim();
    if (!txt) return false;
    if (/\b(?:de\s+)?\d{1,2}\s*[h:]\s*(?:\d{2})?\s*(?:-|–|—|[àa])\s*\d{1,2}\s*[h:]\s*(?:\d{2})?\b/i.test(txt)) {
      return true;
    }
    const hasDay = /\b(?:aujourd'?hui|demain|apr[eè]s-demain|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|\d{1,2}\/\d{1,2})\b/i.test(txt);
    const hasDeadlinePrep = /\b(?:avant|d'ici|pour|au\s+plus\s+tard)\s+(?:le\s+)?(?:aujourd'?hui|demain|apr[eè]s-demain|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|\d{1,2}\/\d{1,2})\b/i.test(txt);
    const hasClock = /\b[àa]\s*\d{1,2}\s*[h:]\s*(?:\d{2})?\b/i.test(txt) || /\b(?:[7-9]|1\d|2[0-3])\s*[h:]\s*(?:\d{2})?\b/i.test(txt);
    return hasDay && hasClock && !hasDeadlinePrep;
  }

  function isCommuteEvent(ev) {
    if (!ev) return false;
    if (ev.category === "train") return false;
    if (ev.category === "commute") return true;
    const t = String(ev.display_title || ev.title || "");
    if (/\b(sncf|tgv|inoui|ouigo|ter|train|lorraine\s+tgv|lille\s+europe)\b/i.test(t)) return false;
    return /\b(tram|trajet|marche|nungesser|chemin\s+vert|transvilles)\b/i.test(t);
  }

  function extractEventRoomAndIcs(ev) {
    const rawLoc = String((ev && ev.location) || "").trim();
    const rawSub = String((ev && ev.subtitle) || "").trim();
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
    const imp = (task && task.importance) || "normal";
    if (imp === "high") return "urgent";
    if (task && task.due_date) {
      const due = new Date(`${task.due_date}T23:59:59`);
      if (!Number.isNaN(due.getTime())) {
        const ref = nowDate || new Date();
        const diffDays = (due.getTime() - ref.getTime()) / (1000 * 60 * 60 * 24);
        if (diffDays <= 2) return "urgent";
        if (diffDays <= 7) return "week";
        return "later";
      }
    }
    return imp === "low" ? "later" : "week";
  }

  function normalizeHabitSlot(habit) {
    const raw = String((habit && habit.time_slot) || "").toLowerCase();
    if (raw === "noon" || raw === "midi") return "noon";
    if (raw === "evening" || raw === "soir") return "evening";
    return "morning";
  }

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

  function formatMobileInboxSubtitle(item) {
    if (!item) return "Prêt à être classé.";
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

  const formattersModule = {
    escapeHtml,
    formatDurationCompact,
    formatShortDayNumber,
    formatSlotTimeRange,
    formatRelativeMinutes,
    toLocalIsoDate,
    computeDeadlinePresetIso,
    getDeadlineUrgencyInfo,
    renderDeadlineBadgeHtml,
    isFixedEventTitle,
    isCommuteEvent,
    extractEventRoomAndIcs,
    classifyTodoBucket,
    normalizeHabitSlot,
    classifyGroceryAisle,
    formatMobileInboxSubtitle,
    hexToRgb,
    tintHex,
    shadeHex,
  };

  root.SmartPlanner = root.SmartPlanner || {};
  root.SmartPlanner.formatters = formattersModule;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = formattersModule;
  }
})(typeof window !== "undefined" ? window : globalThis);
