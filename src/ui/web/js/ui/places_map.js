/**
 * SmartPlanner — Mini-carte de vérification des lieux (`window.SmartPlanner.placesMap`).
 * Zéro dépendance externe : projection Web Mercator pure, vue schématique hors ligne par défaut
 * (grille locale, barycentre, distances estimées, zoom, anti-chevauchement des pins) afin de ne
 * jamais afficher de tuiles CARTO filigranées `API KEY REQUIRED`. Un fournisseur de tuiles
 * optionnel (clé API utilisateur ou URL dédiée) reste supporté avec bascule instantanée sur la
 * vue schématique dès qu'une tuile échoue ou paraît suspecte.
 */
(function (root) {
  "use strict";

  const sp = (root.SmartPlanner = root.SmartPlanner || {});
  const fmt = sp.formatters || {};
  const escapeHtml = fmt.escapeHtml || ((s) => String(s ?? ""));

  const TILE_SIZE = 256;
  const MIN_ZOOM = 5;
  const MAX_ZOOM = 16;
  const DEFAULT_SINGLE_ZOOM = 14;
  const CARTO_TILE_URL_TEMPLATE =
    "https://basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}.png";
  // Désactivé par défaut tant qu'aucune clé API utilisateur ou URL de tuiles n'est fournie
  const TILE_URL_TEMPLATE = "";
  const TILE_ATTRIBUTION = "© OpenStreetMap · © CARTO";

  const PIN_BOX_HEIGHT = 28;
  const PIN_MARGIN_X = 8;
  const PIN_MARGIN_Y = 6;
  const VIEWPORT_TOP_SAFE = 44;
  const VIEWPORT_SIDE_PAD = 8;
  const VIEWPORT_BOTTOM_PAD = 8;

  const PLACE_META = {
    home: {
      key: "home",
      title: "Domicile",
      shortTitle: "Domicile",
      cssMod: "is-home",
      iconSvg:
        '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 7.2L8 2.8l5.5 4.4"/><path d="M4.2 6.5v6.2h7.6V6.5"/></svg>',
    },
    work_or_school: {
      key: "work_or_school",
      title: "École / Travail",
      shortTitle: "École · Travail",
      cssMod: "is-work",
      iconSvg:
        '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M1.8 6.4L8 3.2l6.2 3.2L8 9.6 1.8 6.4z"/><path d="M4.2 7.8v3.5c0 .9 1.7 1.7 3.8 1.7s3.8-.8 3.8-1.7V7.8"/></svg>',
    },
    gym: {
      key: "gym",
      title: "Salle de sport",
      shortTitle: "Sport",
      cssMod: "is-gym",
      iconSvg:
        '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><path d="M4.8 8h6.4"/><path d="M3.2 5.4v5.2M12.8 5.4v5.2M1.8 6.6v2.8M14.2 6.6v2.8"/></svg>',
    },
  };

  function _toFinite(val) {
    if (val === null || val === undefined || val === "") return null;
    const n = Number(val);
    return Number.isFinite(n) ? n : null;
  }

  function clamp(val, min, max) {
    if (min > max) return (min + max) / 2;
    return Math.max(min, Math.min(max, val));
  }

  function clampLat(lat) {
    return Math.max(-85.0511, Math.min(85.0511, lat));
  }

  function haversineKm(lat1, lon1, lat2, lon2) {
    const R = 6371.0;
    const toRad = (d) => (d * Math.PI) / 180;
    const dLat = toRad(lat2 - lat1);
    const dLon = toRad(lon2 - lon1);
    const a =
      Math.sin(dLat / 2) ** 2 +
      Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
  }

  function formatDistanceKm(km) {
    if (!Number.isFinite(km)) return "";
    if (km < 1) {
      return `${Math.max(50, Math.round((km * 1000) / 50) * 50)} m`;
    }
    return `${km.toFixed(1).replace(".", ",")} km`;
  }

  function latLonToWorldPx(lat, lon, zoom) {
    const clampedLat = clampLat(lat);
    const scale = TILE_SIZE * Math.pow(2, zoom);
    const x = ((lon + 180) / 360) * scale;
    const sinLat = Math.sin((clampedLat * Math.PI) / 180);
    const y = (0.5 - Math.log((1 + sinLat) / (1 - sinLat)) / (4 * Math.PI)) * scale;
    return { x, y };
  }

  function projectPointOnViewport(lat, lon, centerLat, centerLon, zoom, widthPx, heightPx) {
    const pt = latLonToWorldPx(lat, lon, zoom);
    const center = latLonToWorldPx(centerLat, centerLon, zoom);
    return {
      x: widthPx / 2 + (pt.x - center.x),
      y: heightPx / 2 + (pt.y - center.y),
    };
  }

  /**
   * Résout le modèle d'URL de tuiles uniquement si une URL personnalisée ou une clé API CARTO
   * a été explicitement configurée ; renvoie "" sinon (vue schématique hors ligne par défaut).
   */
  function resolveTileUrlTemplate(opts = {}) {
    const globalCfg = (sp && sp.placesMapConfig) || {};
    const customTemplate = String(
      opts.tileUrlTemplate || globalCfg.tileUrlTemplate || TILE_URL_TEMPLATE || ""
    ).trim();
    if (customTemplate) {
      return customTemplate;
    }
    const apiKey = String(opts.tileApiKey || globalCfg.tileApiKey || "").trim();
    if (apiKey) {
      return `${CARTO_TILE_URL_TEMPLATE}?api_key=${encodeURIComponent(apiKey)}`;
    }
    return "";
  }

  /**
   * Refuse toute URL CARTO dépourvue de clé API explicite (évite le filigrane `API KEY REQUIRED`).
   */
  function isTileUrlSafe(url) {
    const raw = String(url || "").trim();
    if (!raw) return false;
    if (!/^https?:\/\//i.test(raw)) return false;
    const lower = raw.toLowerCase();
    if (lower.includes("cartocdn.com")) {
      const hasApiKey = /[?&](api_key|apikey|key|token)=[^&]+/i.test(raw);
      if (!hasApiKey) return false;
    }
    return true;
  }

  /**
   * Détecte une réponse HTTP ou un blob de tuile invalide / suspect.
   */
  function isSuspectTileResponse(resp, blob) {
    if (!resp || !resp.ok) return true;
    if (resp.headers && typeof resp.headers.get === "function") {
      const ctype = String(resp.headers.get("content-type") || "").toLowerCase();
      if (ctype && !ctype.startsWith("image/")) return true;
      for (const errHeader of ["x-carto-error", "x-tile-error", "x-error"]) {
        if (resp.headers.get(errHeader)) return true;
      }
    }
    if (blob !== undefined) {
      if (!blob || !Number.isFinite(blob.size) || blob.size <= 0) return true;
    }
    return false;
  }

  function buildTileUrl(z, x, y, template = "") {
    const tpl = String(template || "").trim();
    if (!tpl) return "";
    return tpl
      .replace("{z}", String(z))
      .replace("{x}", String(x))
      .replace("{y}", String(y));
  }

  /**
   * Calcule la liste des tuiles cartographiques couvrant un viewport donné.
   * Retourne [] si aucun fournisseur sûr n'est configuré.
   */
  function computeVisibleTiles(centerLat, centerLon, zoom, widthPx, heightPx, template = "") {
    const tpl = String(template || "").trim();
    if (!tpl) return [];
    const z = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Math.round(zoom)));
    const probeUrl = buildTileUrl(z, 0, 0, tpl);
    if (!isTileUrlSafe(probeUrl)) return [];

    const center = latLonToWorldPx(centerLat, centerLon, z);
    const topLeftX = center.x - widthPx / 2;
    const topLeftY = center.y - heightPx / 2;
    const minTileX = Math.floor(topLeftX / TILE_SIZE);
    const maxTileX = Math.floor((topLeftX + widthPx) / TILE_SIZE);
    const minTileY = Math.floor(topLeftY / TILE_SIZE);
    const maxTileY = Math.floor((topLeftY + heightPx) / TILE_SIZE);
    const maxIndex = Math.pow(2, z);
    const tiles = [];

    for (let tx = minTileX; tx <= maxTileX; tx += 1) {
      const wrappedX = ((tx % maxIndex) + maxIndex) % maxIndex;
      for (let ty = minTileY; ty <= maxTileY; ty += 1) {
        if (ty < 0 || ty >= maxIndex) continue;
        tiles.push({
          x: wrappedX,
          y: ty,
          z,
          left: Math.round(tx * TILE_SIZE - topLeftX),
          top: Math.round(ty * TILE_SIZE - topLeftY),
          url: buildTileUrl(z, wrappedX, ty, tpl),
        });
      }
    }
    return tiles;
  }

  /**
   * Estime l'encombrement (boîte englobante) d'un pin + label en pixels.
   */
  function estimatePinBox(meta) {
    const labelText = String((meta && meta.shortTitle) || "");
    const width = Math.max(80, Math.ceil(44 + labelText.length * 7.8));
    return {
      width,
      height: PIN_BOX_HEIGHT,
    };
  }

  /**
   * Résout les chevauchements entre pins proches de manière déterministe tout en conservant
   * les coordonnées géographiques exactes `(x, y)` pour les lignes d'itinéraire et d'ancrage.
   */
  function resolvePinOverlaps(points, widthPx, heightPx) {
    if (!Array.isArray(points) || points.length === 0) return [];

    const items = points.map((p, idx) => {
      const box = estimatePinBox(p.meta);
      const minX = box.width / 2 + VIEWPORT_SIDE_PAD;
      const maxX = Math.max(minX, widthPx - box.width / 2 - VIEWPORT_SIDE_PAD);
      const minY = Math.max(VIEWPORT_TOP_SAFE, box.height / 2 + VIEWPORT_BOTTOM_PAD);
      const maxY = Math.max(minY, heightPx - box.height / 2 - VIEWPORT_BOTTOM_PAD);
      return {
        ...p,
        _idx: idx,
        boxW: box.width,
        boxH: box.height,
        minX,
        maxX,
        minY,
        maxY,
        renderX: clamp(p.x, minX, maxX),
        renderY: clamp(p.y, minY, maxY),
      };
    });

    if (items.length === 1) {
      const only = items[0];
      const shifted = Math.hypot(only.renderX - only.x, only.renderY - only.y) >= 4;
      return [
        {
          ...points[0],
          boxW: only.boxW,
          boxH: only.boxH,
          renderX: Math.round(only.renderX * 10) / 10,
          renderY: Math.round(only.renderY * 10) / 10,
          wasShifted: shifted,
        },
      ];
    }

    // Amorçage déterministe si plusieurs pins partagent quasiment la même position
    for (let i = 0; i < items.length; i += 1) {
      for (let j = i + 1; j < items.length; j += 1) {
        const a = items[i];
        const b = items[j];
        if (Math.hypot(b.renderX - a.renderX, b.renderY - a.renderY) < 2) {
          a.renderY = clamp(a.renderY - 10, a.minY, a.maxY);
          b.renderY = clamp(b.renderY + 10, b.minY, b.maxY);
        }
      }
    }

    const MAX_ITERS = 36;
    for (let iter = 0; iter < MAX_ITERS; iter += 1) {
      let moved = false;
      for (let i = 0; i < items.length; i += 1) {
        for (let j = i + 1; j < items.length; j += 1) {
          const a = items[i];
          const b = items[j];
          const dx = b.renderX - a.renderX;
          const dy = b.renderY - a.renderY;
          const reqX = (a.boxW + b.boxW) / 2 + PIN_MARGIN_X;
          const reqY = (a.boxH + b.boxH) / 2 + PIN_MARGIN_Y;
          const overlapX = reqX - Math.abs(dx);
          const overlapY = reqY - Math.abs(dy);

          if (overlapX > 0 && overlapY > 0) {
            moved = true;
            const dirY = dy === 0 ? (a._idx < b._idx ? 1 : -1) : Math.sign(dy);
            const dirX = dx === 0 ? (a._idx < b._idx ? 1 : -1) : Math.sign(dx);

            // Privilégie la séparation verticale (les pilules sont larges et basses),
            // puis bascule en horizontal si l'axe vertical est contraint par les bords.
            const pushY = overlapY / 2 + 0.5;
            const prevAY = a.renderY;
            const prevBY = b.renderY;
            const nextAY = clamp(a.renderY - dirY * pushY, a.minY, a.maxY);
            const nextBY = clamp(b.renderY + dirY * pushY, b.minY, b.maxY);
            const achievedY = Math.abs(nextBY - nextAY) - Math.abs(prevBY - prevAY);

            if (overlapY <= overlapX * 0.9 && achievedY >= overlapY * 0.55) {
              a.renderY = nextAY;
              b.renderY = nextBY;
            } else {
              const pushX = overlapX / 2 + 0.5;
              a.renderX = clamp(a.renderX - dirX * pushX, a.minX, a.maxX);
              b.renderX = clamp(b.renderX + dirX * pushX, b.minX, b.maxX);
              // Léger décalage vertical complémentaire si encore bloqué horizontalement
              if (Math.abs(b.renderX - a.renderX) < reqX - 0.5) {
                a.renderY = nextAY;
                b.renderY = nextBY;
              }
            }
          }
        }
      }
      if (!moved) break;
    }

    return items.map((it) => {
      const renderX = Math.round(it.renderX * 10) / 10;
      const renderY = Math.round(it.renderY * 10) / 10;
      const wasShifted = Math.hypot(renderX - it.x, renderY - it.y) >= 4;
      const { _idx, minX, maxX, minY, maxY, ...rest } = it;
      return {
        ...rest,
        renderX,
        renderY,
        wasShifted,
      };
    });
  }

  /**
   * Vérifie si un badge de distance au milieu d'un segment chevaucherait un pin.
   */
  function _distPillCollidesWithPins(midX, midY, points) {
    const pillHalfW = 30;
    const pillHalfH = 11;
    return points.some((p) => {
      const px = p.renderX !== undefined ? p.renderX : p.x;
      const py = p.renderY !== undefined ? p.renderY : p.y;
      const halfW = (p.boxW || 100) / 2 + 4;
      const halfH = (p.boxH || PIN_BOX_HEIGHT) / 2 + 4;
      return Math.abs(midX - px) < pillHalfW + halfW && Math.abs(midY - py) < pillHalfH + halfH;
    });
  }

  /**
   * Calcule le libellé du chip d'état en haut à gauche selon le mode et le point focalisé.
   */
  function computeModeCaption(vp) {
    if (!vp || vp.mode === "empty" || !Array.isArray(vp.points) || vp.points.length === 0) {
      return "";
    }
    if (vp.mode === "barycenter") {
      return `Vue d'ensemble (${vp.points.length} lieux)`;
    }
    if (vp.mode === "home") {
      return "Centré sur le domicile";
    }
    const focusedPoint =
      (vp.focusedKey && vp.points.find((p) => p.key === vp.focusedKey)) ||
      vp.points[0];
    return `Centré sur ${focusedPoint.meta.title}`;
  }

  /**
   * Calcule le cadrage optimal (domicile si seul ou focalisé, sinon barycentre couvrant tous les lieux vérifiés).
   */
  function computeMapViewport(placesObj, widthPx = 480, heightPx = 180, options = {}) {
    const w = Math.max(220, Number(widthPx) || 480);
    const h = Math.max(130, Number(heightPx) || 180);
    const focusKey = options.focusKey || null;
    const zoomDelta = Number(options.zoomDelta || 0);

    const verifiedPoints = [];
    const unlocatedPlaces = [];

    ["home", "work_or_school", "gym"].forEach((key) => {
      const raw = placesObj && placesObj[key];
      if (!raw || typeof raw !== "object") return;
      const lat = _toFinite(raw.lat);
      const lon = _toFinite(raw.lon);
      const label = String(raw.label || raw.address || raw.city || "").trim();
      const city = String(raw.city || "").trim();
      const postcode = String(raw.postcode || "").trim();
      const status = String(raw.status || "").trim().toLowerCase();

      if (lat !== null && lon !== null && status !== "manual") {
        verifiedPoints.push({
          key,
          lat,
          lon,
          label: label || PLACE_META[key].title,
          city,
          postcode,
          meta: PLACE_META[key],
        });
      } else if (label) {
        unlocatedPlaces.push({
          key,
          label,
          status: status === "manual" ? "manual" : "unverified",
          meta: PLACE_META[key],
        });
      }
    });

    if (verifiedPoints.length === 0) {
      return {
        mode: "empty",
        focusedKey: null,
        centerLat: null,
        centerLon: null,
        zoom: DEFAULT_SINGLE_ZOOM,
        points: [],
        segments: [],
        unlocatedPlaces,
      };
    }

    let centerLat;
    let centerLon;
    let baseZoom = DEFAULT_SINGLE_ZOOM;
    let mode = "single";

    const focused = focusKey ? verifiedPoints.find((p) => p.key === focusKey) : null;
    if (focused) {
      centerLat = focused.lat;
      centerLon = focused.lon;
      baseZoom = DEFAULT_SINGLE_ZOOM;
      mode = focused.key === "home" ? "home" : "focus";
    } else if (verifiedPoints.length === 1) {
      centerLat = verifiedPoints[0].lat;
      centerLon = verifiedPoints[0].lon;
      baseZoom = DEFAULT_SINGLE_ZOOM;
      mode = verifiedPoints[0].key === "home" ? "home" : "single";
    } else {
      // Barycentre géographique de tous les lieux vérifiés
      centerLat = verifiedPoints.reduce((acc, p) => acc + p.lat, 0) / verifiedPoints.length;
      centerLon = verifiedPoints.reduce((acc, p) => acc + p.lon, 0) / verifiedPoints.length;
      mode = "barycenter";

      const padX = Math.min(92, w * 0.22);
      const padY = Math.min(62, h * 0.26);
      const usableW = Math.max(60, w - padX * 2);
      const usableH = Math.max(48, h - padY * 2);

      baseZoom = MIN_ZOOM;
      for (let z = 15; z >= MIN_ZOOM; z -= 1) {
        const projected = verifiedPoints.map((p) =>
          projectPointOnViewport(p.lat, p.lon, centerLat, centerLon, z, w, h)
        );
        const xs = projected.map((pt) => pt.x);
        const ys = projected.map((pt) => pt.y);
        const spanX = Math.max(...xs) - Math.min(...xs);
        const spanY = Math.max(...ys) - Math.min(...ys);
        if (spanX <= usableW && spanY <= usableH) {
          baseZoom = z;
          break;
        }
      }
    }

    const zoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Math.round(baseZoom + zoomDelta)));

    const rawPositionedPoints = verifiedPoints.map((p) => {
      const pos = projectPointOnViewport(p.lat, p.lon, centerLat, centerLon, zoom, w, h);
      return {
        ...p,
        x: Math.round(pos.x * 10) / 10,
        y: Math.round(pos.y * 10) / 10,
      };
    });

    const positionedPoints = resolvePinOverlaps(rawPositionedPoints, w, h);

    const byKey = {};
    positionedPoints.forEach((p) => {
      byKey[p.key] = p;
    });

    const segments = [];
    const candidatePairs = [
      ["home", "work_or_school"],
      ["home", "gym"],
    ];
    if (!byKey.home && byKey.work_or_school && byKey.gym) {
      candidatePairs.push(["work_or_school", "gym"]);
    }
    candidatePairs.forEach(([k1, k2]) => {
      const a = byKey[k1];
      const b = byKey[k2];
      if (!a || !b) return;
      const distKm = haversineKm(a.lat, a.lon, b.lat, b.lon);
      const pxLen = Math.hypot(b.x - a.x, b.y - a.y);
      const midX = Math.round(((a.x + b.x) / 2) * 10) / 10;
      const midY = Math.round(((a.y + b.y) / 2) * 10) / 10;
      segments.push({
        fromKey: k1,
        toKey: k2,
        x1: a.x,
        y1: a.y,
        x2: b.x,
        y2: b.y,
        midX,
        midY,
        pxLen: Math.round(pxLen),
        distanceKm: Math.round(distKm * 10) / 10,
        distanceLabel: formatDistanceKm(distKm),
        showInlineBadge: pxLen >= 72 && !_distPillCollidesWithPins(midX, midY, positionedPoints),
      });
    });

    return {
      mode,
      focusedKey: focused ? focused.key : null,
      centerLat: Math.round(centerLat * 1e6) / 1e6,
      centerLon: Math.round(centerLon * 1e6) / 1e6,
      zoom,
      points: positionedPoints,
      segments,
      unlocatedPlaces,
    };
  }

  /**
   * Monte une mini-carte interactive de vérification des lieux dans `containerId`.
   */
  function createPlacesMiniMap(containerId, opts = {}) {
    const container =
      typeof containerId === "string"
        ? (typeof document !== "undefined" ? document.getElementById(containerId) : null)
        : containerId;
    const compact = Boolean(opts.compact);
    const defaultHeight = compact ? 172 : 204;

    let currentPlaces = {};
    let focusKey = null;
    let zoomDelta = 0;
    let offlineDetected = false;
    let activeAbortController = null;
    let activeObjectUrls = [];

    function _cleanupPendingTiles() {
      if (activeAbortController) {
        try {
          activeAbortController.abort();
        } catch (_err) {
          // ignore
        }
        activeAbortController = null;
      }
      if (activeObjectUrls.length > 0 && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
        activeObjectUrls.forEach((u) => {
          try {
            URL.revokeObjectURL(u);
          } catch (_err) {
            // ignore
          }
        });
      }
      activeObjectUrls = [];
    }

    function _render() {
      if (!container) return;
      _cleanupPendingTiles();
      const measuredW = container.clientWidth && container.clientWidth > 220
        ? container.clientWidth - 2
        : (compact ? 520 : 620);
      const viewportH = defaultHeight;

      const vp = computeMapViewport(currentPlaces, measuredW, viewportH, {
        focusKey,
        zoomDelta,
      });

      if (vp.mode === "empty") {
        const unlocCount = vp.unlocatedPlaces.length;
        const hint = unlocCount > 0
          ? `${unlocCount} lieu${unlocCount > 1 ? "x" : ""} en saisie libre — sélectionne une proposition dans la liste pour vérifier sa position sur la carte.`
          : "Carte de vérification — sélectionne une proposition pour Domicile, École/Travail ou Salle de sport afin de visualiser tes points clés d'un coup d'œil.";
        container.innerHTML = `
          <div class="places-map-empty">
            <span class="places-map-empty-icon" aria-hidden="true">
              <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
                <path d="M10 17.2s5.2-4.6 5.2-8.7a5.2 5.2 0 1 0-10.4 0c0 4.1 5.2 8.7 5.2 8.7z"/>
                <circle cx="10" cy="8.5" r="1.9"/>
              </svg>
            </span>
            <span class="places-map-empty-text">${escapeHtml(hint)}</span>
          </div>
        `;
        return;
      }

      const tileTemplate = resolveTileUrlTemplate(opts);
      const browserOffline = typeof navigator !== "undefined" && navigator.onLine === false;
      const tiles =
        browserOffline || offlineDetected || !tileTemplate
          ? []
          : computeVisibleTiles(vp.centerLat, vp.centerLon, vp.zoom, measuredW, viewportH, tileTemplate);
      const isSchematicView = tiles.length === 0;
      const showOfflineLabel = browserOffline || offlineDetected;

      const modeCaption = computeModeCaption(vp);

      const hasHome = vp.points.some((p) => p.key === "home");
      const hasMultiple = vp.points.length > 1;

      const tilesHtml = tiles
        .map(
          (t) =>
            `<img class="places-map-tile" data-tile-url="${escapeHtml(t.url)}" alt="" decoding="async" style="left:${t.left}px;top:${t.top}px;" />`
        )
        .join("");

      const svgLinesHtml = vp.segments
        .map(
          (seg) => `
            <line class="places-map-route-line" x1="${seg.x1}" y1="${seg.y1}" x2="${seg.x2}" y2="${seg.y2}" />
          `
        )
        .join("");

      const svgLeaderHtml = vp.points
        .filter((p) => p.wasShifted)
        .map(
          (p) => `
            <line class="places-map-leader-line" x1="${p.x}" y1="${p.y}" x2="${p.renderX}" y2="${p.renderY}" />
            <circle class="places-map-anchor-dot ${p.meta.cssMod}" cx="${p.x}" cy="${p.y}" r="3" />
          `
        )
        .join("");

      const distBadgesHtml = vp.segments
        .filter((seg) => seg.showInlineBadge)
        .map(
          (seg) => `
            <span class="places-map-dist-pill" style="left:${seg.midX}px;top:${seg.midY}px;">${escapeHtml(seg.distanceLabel)}</span>
          `
        )
        .join("");

      const pinsHtml = vp.points
        .map((p) => {
          const isFocused = focusKey === p.key;
          const placeTitle = [p.meta.title, p.label].filter(Boolean).join(" — ");
          return `
            <button
              type="button"
              class="places-map-pin ${p.meta.cssMod} ${isFocused ? "is-focused" : ""} ${p.wasShifted ? "is-shifted" : ""}"
              data-map-focus="${escapeHtml(p.key)}"
              data-anchor-x="${p.x}"
              data-anchor-y="${p.y}"
              style="left:${p.renderX}px;top:${p.renderY}px;"
              title="${escapeHtml(placeTitle)}"
            >
              <span class="places-map-pin-dot" aria-hidden="true">${p.meta.iconSvg}</span>
              <span class="places-map-pin-label">${escapeHtml(p.meta.shortTitle)}</span>
            </button>
          `;
        })
        .join("");

      const legendItems = [];
      vp.points.forEach((p) => {
        const sub = [p.postcode, p.city].filter(Boolean).join(" ") || `${p.lat.toFixed(3)}, ${p.lon.toFixed(3)}`;
        const isFocused = focusKey === p.key;
        legendItems.push(`
          <button
            type="button"
            class="places-map-legend-chip ${p.meta.cssMod} ${isFocused ? "is-active" : ""}"
            data-map-focus="${escapeHtml(p.key)}"
            title="Centrer sur ${escapeHtml(p.meta.title)}"
          >
            <span class="places-map-legend-dot" aria-hidden="true"></span>
            <span class="places-map-legend-name">${escapeHtml(p.meta.shortTitle)}</span>
            <span class="places-map-legend-sub">${escapeHtml(sub)}</span>
          </button>
        `);
      });
      vp.unlocatedPlaces.forEach((u) => {
        const statusTxt = u.status === "manual" ? "Saisie manuelle" : "À confirmer";
        legendItems.push(`
          <span class="places-map-legend-chip is-unlocated" title="${escapeHtml(u.label)}">
            <span class="places-map-legend-dot" aria-hidden="true"></span>
            <span class="places-map-legend-name">${escapeHtml(u.meta.shortTitle)}</span>
            <span class="places-map-legend-sub">${escapeHtml(statusTxt)}</span>
          </span>
        `);
      });

      const routeSummaryChips = vp.segments
        .map((seg) => {
          const fromLbl = PLACE_META[seg.fromKey] ? PLACE_META[seg.fromKey].shortTitle : seg.fromKey;
          const toLbl = PLACE_META[seg.toKey] ? PLACE_META[seg.toKey].shortTitle : seg.toKey;
          return `${fromLbl} ↔ ${toLbl} : ${seg.distanceLabel}`;
        })
        .join(" · ");

      container.innerHTML = `
        <div class="places-map-card">
          <div class="places-map-viewport ${isSchematicView ? "is-offline" : ""}" style="height:${viewportH}px;">
            <div class="places-map-grid-bg" aria-hidden="true"></div>
            <div class="places-map-tiles" aria-hidden="true">${tilesHtml}</div>
            <svg class="places-map-svg" viewBox="0 0 ${measuredW} ${viewportH}" preserveAspectRatio="none" aria-hidden="true">
              ${svgLinesHtml}
              ${svgLeaderHtml}
            </svg>
            ${distBadgesHtml}
            ${pinsHtml}

            <div class="places-map-badge-tl">
              <span class="places-map-status-chip">${escapeHtml(showOfflineLabel ? "Hors ligne · aperçu relatif" : modeCaption)}</span>
            </div>

            <div class="places-map-controls" role="group" aria-label="Contrôles de la carte">
              ${hasMultiple && hasHome ? `<button type="button" class="places-map-ctrl-btn ${focusKey === "home" ? "is-active" : ""}" data-map-action="center-home" title="Centrer sur le domicile">Domicile</button>` : ""}
              ${hasMultiple ? `<button type="button" class="places-map-ctrl-btn ${!focusKey && zoomDelta === 0 ? "is-active" : ""}" data-map-action="fit-all" title="Voir tous les lieux (barycentre)">Tout voir</button>` : ""}
              <button type="button" class="places-map-ctrl-btn is-icon" data-map-action="zoom-out" title="Dézoomer" aria-label="Dézoomer" ${vp.zoom <= MIN_ZOOM ? "disabled" : ""}>−</button>
              <button type="button" class="places-map-ctrl-btn is-icon" data-map-action="zoom-in" title="Zoomer" aria-label="Zoomer" ${vp.zoom >= MAX_ZOOM ? "disabled" : ""}>+</button>
            </div>

            ${!isSchematicView ? `<span class="places-map-attrib" aria-hidden="true">${escapeHtml(TILE_ATTRIBUTION)}</span>` : ""}
          </div>

          <div class="places-map-footer">
            <div class="places-map-legend">${legendItems.join("")}</div>
            ${routeSummaryChips ? `<div class="places-map-routes-meta">${escapeHtml(routeSummaryChips)}</div>` : ""}
          </div>
        </div>
      `;

      // Chargement vérifié des tuiles via fetch() uniquement si un fournisseur sûr est configuré :
      // dès qu'une tuile échoue ou est suspecte, bascule immédiate sur la vue schématique hors ligne.
      if (!isSchematicView && tiles.length > 0) {
        const viewportEl = container.querySelector(".places-map-viewport");
        const statusChip = container.querySelector(".places-map-status-chip");
        const tileImgs = Array.from(container.querySelectorAll(".places-map-tile"));
        const controller = typeof AbortController === "function" ? new AbortController() : null;
        activeAbortController = controller;
        const signal = controller ? controller.signal : undefined;
        let fallbackTriggered = false;

        const triggerOfflineFallback = () => {
          if (fallbackTriggered) return;
          fallbackTriggered = true;
          offlineDetected = true;
          if (controller) {
            try {
              controller.abort();
            } catch (_err) {
              // ignore
            }
          }
          tileImgs.forEach((ti) => {
            ti.removeAttribute("src");
            ti.classList.remove("is-loaded");
            ti.classList.add("is-failed");
          });
          if (viewportEl) viewportEl.classList.add("is-offline");
          if (statusChip) statusChip.textContent = "Hors ligne · aperçu relatif";
          const attrib = container.querySelector(".places-map-attrib");
          if (attrib) attrib.remove();
        };

        const canFetchBlob =
          typeof fetch === "function" &&
          typeof URL !== "undefined" &&
          typeof URL.createObjectURL === "function";

        tileImgs.forEach((img) => {
          const tileUrl = img.dataset.tileUrl || "";
          if (!tileUrl || !canFetchBlob || !isTileUrlSafe(tileUrl)) {
            triggerOfflineFallback();
            return;
          }

          fetch(tileUrl, {
            mode: "cors",
            credentials: "omit",
            referrerPolicy: "no-referrer",
            signal,
          })
            .then((resp) => {
              if (isSuspectTileResponse(resp)) {
                throw new Error(`Tuile invalide HTTP ${resp ? resp.status : 0}`);
              }
              return resp.blob().then((blob) => ({ resp, blob }));
            })
            .then(({ resp, blob }) => {
              if (fallbackTriggered || (signal && signal.aborted)) return;
              if (isSuspectTileResponse(resp, blob)) {
                throw new Error("Tuile vide ou suspecte");
              }
              const objectUrl = URL.createObjectURL(blob);
              activeObjectUrls.push(objectUrl);

              img.addEventListener(
                "load",
                () => {
                  if (fallbackTriggered || (signal && signal.aborted)) return;
                  offlineDetected = false;
                  img.classList.add("is-loaded");
                },
                { once: true }
              );
              img.addEventListener(
                "error",
                () => {
                  triggerOfflineFallback();
                },
                { once: true }
              );
              img.src = objectUrl;
            })
            .catch(() => {
              if (fallbackTriggered || (signal && signal.aborted)) return;
              triggerOfflineFallback();
            });
        });
      }
    }

    if (container) {
      container.addEventListener("click", (ev) => {
        const focusBtn = ev.target.closest("[data-map-focus]");
        if (focusBtn) {
          const targetKey = focusBtn.dataset.mapFocus;
          focusKey = focusKey === targetKey ? null : targetKey;
          zoomDelta = 0;
          _render();
          return;
        }
        const actionBtn = ev.target.closest("[data-map-action]");
        if (!actionBtn) return;
        const act = actionBtn.dataset.mapAction;
        if (act === "center-home") {
          focusKey = "home";
          zoomDelta = 0;
          _render();
        } else if (act === "fit-all") {
          focusKey = null;
          zoomDelta = 0;
          _render();
        } else if (act === "zoom-in") {
          zoomDelta = Math.min(4, zoomDelta + 1);
          _render();
        } else if (act === "zoom-out") {
          zoomDelta = Math.max(-5, zoomDelta - 1);
          _render();
        }
      });
    }

    let lastMeasuredWidth = 0;
    if (container && typeof ResizeObserver === "function") {
      const ro = new ResizeObserver(() => {
        const w = container.clientWidth || 0;
        if (w > 220 && Math.abs(w - lastMeasuredWidth) >= 24) {
          lastMeasuredWidth = w;
          _render();
        }
      });
      ro.observe(container);
    }

    if (typeof root.addEventListener === "function") {
      root.addEventListener("online", () => {
        if (offlineDetected) {
          offlineDetected = false;
          _render();
        }
      });
    }

    function update(placesObj) {
      currentPlaces = placesObj || {};
      if (focusKey && (!currentPlaces[focusKey] || currentPlaces[focusKey].lat == null)) {
        focusKey = null;
      }
      zoomDelta = 0;
      if (container && container.clientWidth > 220) {
        lastMeasuredWidth = container.clientWidth;
      }
      _render();
    }

    function refreshLayout() {
      _render();
    }

    return {
      update,
      refreshLayout,
    };
  }

  const placesMapModule = {
    CARTO_TILE_URL_TEMPLATE,
    TILE_URL_TEMPLATE,
    TILE_ATTRIBUTION,
    haversineKm,
    formatDistanceKm,
    latLonToWorldPx,
    projectPointOnViewport,
    resolveTileUrlTemplate,
    isTileUrlSafe,
    isSuspectTileResponse,
    buildTileUrl,
    computeVisibleTiles,
    estimatePinBox,
    resolvePinOverlaps,
    computeModeCaption,
    computeMapViewport,
    createPlacesMiniMap,
  };

  sp.placesMap = placesMapModule;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = placesMapModule;
  }
})(typeof window !== "undefined" ? window : globalThis);
