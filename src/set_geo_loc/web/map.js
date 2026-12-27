'use strict';

// --- map ---------------------------------------------------------------

// The Leaflet map is created once; markers live in a layer group that is
// emptied and refilled on every reloadLocations, mirroring renderLocations.
// CircleMarker draws SVG only, so the bundled Leaflet needs no image assets.

const TILE_LAYERS = {
  street: {
    url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    attribution: '(c) OpenStreetMap contributors',
  },
  satellite: {
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    attribution: 'Esri, Maxar, Earthstar Geographics',
  },
};

// Popup chrome shared by every marker popup: the autoPan padding keeps
// the popup clear of the map edges (Leaflet otherwise clips the top of a
// tall popup), and the width bounds keep the action grid compact.
const MAP_POPUP_OPTIONS = {
  autoPan: true,
  autoPanPaddingTopLeft: [16, 16],
  autoPanPaddingBottomRight: [16, 16],
  maxWidth: 260,
  minWidth: 196,
};

let map = null;
let markerLayer = null;
// Street-level zoom for views that jump to the position the app set on
// the device: the locate button and the movement simulation start.
const DEVICE_ZOOM = 16;
// True while a movement simulation should keep the device dot centered;
// a manual map drag (dragstart) cancels it for the rest of that run.
let followDevice = false;
let pendingMapRefit = null;

function isMapCollapsed() {
  const panel = byId('map-panel');
  return Boolean(
    panel && panel.classList && typeof panel.classList.contains === 'function' &&
    panel.classList.contains('collapsed')
  );
}

function setMapView(latlng, zoom) {
  if (isMapCollapsed()) {
    pendingMapRefit = function () {
      map.setView(latlng, zoom);
    };
    return;
  }
  map.setView(latlng, zoom);
}

// Cancel handler for the map's dragstart event.
function cancelDeviceFollow() {
  followDevice = false;
}
let searchMarker = null;
// Location id -> its CircleMarker, rebuilt on every render; lets a row
// click open the popup of the marker it belongs to.
let markerById = {};
let markersRendered = false;
let lastRenderedAppliedId = null;
// The iPhone device marker and its movement-simulation trail. They live
// outside markerLayer on purpose: the layer is emptied on every store
// reload, while the device position is session state.
let deviceMarker = null;
let deviceTrail = null;
let deviceTrailPoints = [];

function initMap() {
  if (map) return;
  map = L.map('map');
  const layers = {};
  Object.keys(TILE_LAYERS).forEach(function (key) {
    const spec = TILE_LAYERS[key];
    layers[key] = L.tileLayer(spec.url, {
      attribution: spec.attribution,
      maxZoom: 19,
    });
  });
  // The last base layer the user picked survives reloads.
  const prefs = loadPrefs();
  const initialLayer = prefs.tileLayer && TILE_LAYERS[prefs.tileLayer]
    ? prefs.tileLayer : 'street';
  layers[initialLayer].addTo(map);
  // Expanded, so the control needs no icon image asset.
  L.control.layers(layers, null, { collapsed: false }).addTo(map);
  map.on('baselayerchange', function (event) {
    savePrefs({ tileLayer: event.name });
  });
  map.addControl(new LocateControl());
  map.addControl(new RouteControl());
  markerLayer = L.layerGroup().addTo(map);
  // Route waypoints get their own layer: a store reload clears the
  // saved-location markers, and must not touch the running route.
  waypointLayer = L.layerGroup().addTo(map);
  map.setView([0, 0], 2);
  map.on('click', onMapClick);
  map.on('dragstart', cancelDeviceFollow);
  map.on('popupopen', centerOpenPopup);
}

// Center the opened popup and its anchor point inside the map view so
// the full popup is immediately visible without dragging the map.
function centerOpenPopup(event) {
  const popup = event && event.popup;
  if (!popup || !map ||
      typeof popup.getLatLng !== 'function' ||
      typeof map.project !== 'function' ||
      typeof map.unproject !== 'function' ||
      typeof map.panTo !== 'function') {
    return;
  }
  const latlng = popup.getLatLng();
  if (!latlng) return;
  const el = typeof popup.getElement === 'function' ? popup.getElement() : null;
  const height = el && el.offsetHeight ? el.offsetHeight : 140;
  const zoom = map.getZoom();
  const anchor = map.project(latlng, zoom);
  // Leaflet anchors the popup above its point, so shifting the map
  // center upward by half the popup height centers the pair together.
  const centered = map.unproject([anchor.x, anchor.y - height / 2], zoom);
  map.panTo(centered, { animate: true });
}

function renderMarkers() {
  if (!map) return;
  markerLayer.clearLayers();
  markerById = {};
  state.mapLocations.forEach(function (location) {
    const marker = locationMarker(location);
    markerLayer.addLayer(marker);
    markerById[location.id] = marker;
  });
  const appliedChanged = lastRenderedAppliedId !== state.lastAppliedId;
  const firstRender = !markersRendered;
  markersRendered = true;
  lastRenderedAppliedId = state.lastAppliedId;
  updateMapView(firstRender, appliedChanged);
}

function locationMarker(location) {
  // All saved locations render alike: the device marker is the live
  // indicator of the applied position now, and the table keeps the
  // "current" badge.
  const marker = L.circleMarker([location.latitude, location.longitude], {
    radius: 5,
    className: 'map-marker',
  });
  marker.bindPopup(markerPopup(location), MAP_POPUP_OPTIONS);
  return marker;
}

// True when the saved location is where the iPhone currently is: either
// the location applied last in this session, or the live device point
// (a movement run or a point sent without saving a location). Shared by
// the marker popup here and the table's row menu in locations.js.
const DEVICE_MATCH_EPSILON = 1e-5;

function isCurrentDeviceLocation(location) {
  if (!location) return false;
  if (location.id && state.lastAppliedId === location.id) return true;
  if (state.devicePosition) {
    return Math.abs(location.latitude - state.devicePosition.latitude) <
        DEVICE_MATCH_EPSILON &&
      Math.abs(location.longitude - state.devicePosition.longitude) <
        DEVICE_MATCH_EPSILON;
  }
  return false;
}

function markerPopup(location) {
  const popup = document.createElement('div');
  const header = document.createElement('div');
  header.className = 'popup-header';
  const name = document.createElement('strong');
  name.className = 'popup-title';
  name.textContent = location.name;
  const coords = document.createElement('div');
  coords.className = 'popup-coords';
  coords.textContent = fmtCoord(location.latitude) + ', ' +
    fmtCoord(location.longitude);
  header.appendChild(name);
  header.appendChild(coords);
  const current = isCurrentDeviceLocation(location);
  if (current) {
    const badge = document.createElement('span');
    badge.className = 'popup-current-badge';
    badge.textContent = 'Current device location';
    header.appendChild(badge);
  }
  popup.appendChild(header);
  // Build a route straight from the popup: the same two actions the
  // table's row menu offers, one click from the pin itself. The point
  // the iPhone is already at needs no "Set dest", so that popup shows a
  // single full-width waypoint action instead of a ragged two-column
  // grid with one hole.
  const actions = document.createElement('div');
  actions.className = 'popup-actions';
  const waypointButton = document.createElement('button');
  waypointButton.type = 'button';
  waypointButton.textContent = '+ Waypoint';
  waypointButton.addEventListener('click', function () {
    addWaypointPoint(location, location.name);
  });
  if (current) {
    waypointButton.className = 'popup-action-full';
    actions.appendChild(waypointButton);
  } else {
    const destButton = document.createElement('button');
    destButton.type = 'button';
    destButton.textContent = 'Set dest';
    destButton.addEventListener('click', function () {
      setDestinationPoint(location, location.name);
    });
    actions.appendChild(destButton);
    actions.appendChild(waypointButton);
  }
  popup.appendChild(actions);
  return popup;
}

// Rebuild every saved-location popup so the "Current device location"
// badge follows the device: switching devices, clicking Go, or clearing
// the simulated location updates the pins that carry it. A marker stub
// without a popup setter is left alone.
function refreshLocationPopups() {
  state.mapLocations.forEach(function (location) {
    const marker = markerById[location.id];
    if (!marker) return;
    if (typeof marker.setPopupContent === 'function') {
      marker.setPopupContent(markerPopup(location));
    } else if (typeof marker.bindPopup === 'function') {
      marker.bindPopup(markerPopup(location), MAP_POPUP_OPTIONS);
    }
  });
}

// View policy: empty list resets to the world view; a newly applied
// location pans to it; the first render fits all markers. Other reloads
// (add, remove, external file change) keep the user's pan and zoom.

function updateMapView(firstRender, appliedChanged) {
  if (!state.mapLocations.length) {
    resetMapView();
    return;
  }
  if (appliedChanged && state.lastAppliedId) {
    const applied = state.mapLocations.find(function (l) {
      return l.id === state.lastAppliedId;
    });
    if (applied) {
      map.setView([applied.latitude, applied.longitude],
        Math.max(map.getZoom(), 5));
      return;
    }
  }
  if (firstRender) fitToMarkers();
}

function mapFitOptions(extra) {
  const options = Object.assign({}, extra);
  // The bottom-left route control covers part of the map; reserve its
  // height so no marker or popup hides behind it. Without a measured
  // control the plain padding keeps the previous behavior.
  if (routeControlContainer && routeControlContainer.offsetHeight > 0) {
    options.paddingTopLeft = [30, 30];
    options.paddingBottomRight = [30,
      Math.max(30, routeControlContainer.offsetHeight + 16)];
  } else {
    options.padding = [30, 30];
  }
  return options;
}

function fitToMarkers() {
  if (isMapCollapsed()) {
    pendingMapRefit = fitToMarkers;
    return;
  }
  const bounds = L.latLngBounds(state.mapLocations.map(function (l) {
    return [l.latitude, l.longitude];
  }));
  // maxZoom keeps a single location from zooming in to street level.
  map.fitBounds(bounds, mapFitOptions({ maxZoom: 12 }));
}

// A table row click pans/zooms to the location and opens its popup. The
// view also keeps the device's point in frame, so focusing a row never
// hides where the device currently is.

function focusLocation(location) {
  if (!map) return;
  // A manual jump ends follow mode for this view; the locate button
  // re-arms it.
  cancelDeviceFollow();
  const points = [[location.latitude, location.longitude]];
  if (state.devicePosition) {
    points.push([
      state.devicePosition.latitude, state.devicePosition.longitude,
    ]);
  }
  if (isMapCollapsed()) {
    pendingMapRefit = function () {
      focusLocation(location);
    };
  }
  map.fitBounds(L.latLngBounds(points), {maxZoom: 14});
  const marker = markerById[location.id];
  if (marker) marker.openPopup();
}

// Reset the view: over all markers, or the world view when the store
// is empty. Shared by the locate control and the empty-list render.

function resetMapView() {
  if (!state.mapLocations.length) {
    map.setView([0, 0], 2);
    return;
  }
  fitToMarkers();
}

// --- locate control ---------------------------------------------------

// A hand-rolled Leaflet control (no plugin): one button that jumps to the
// location applied last in this session, or resets the view when nothing
// was applied. The icon is inline SVG (ASCII source, no image asset) and
// follows the button color through currentColor.

const LOCATE_ICON =
  '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">' +
  '<circle cx="8" cy="8" r="4" fill="none" stroke="currentColor" stroke-width="1.5"/>' +
  '<circle cx="8" cy="8" r="1.5" fill="currentColor"/>' +
  '<path d="M8 0.5v2.5M8 13v2.5M0.5 8h2.5M13 8h2.5" stroke="currentColor" stroke-width="1.5"/>' +
  '</svg>';

const LocateControl = L.Control.extend({
  options: { position: 'topright' },
  onAdd: function () {
    const container = L.DomUtil.create('div', 'leaflet-bar locate-control');
    const button = L.DomUtil.create('button', 'locate-button', container);
    button.type = 'button';
    button.title = 'Locate set location';
    button.setAttribute('aria-label', 'Locate set location');
    button.dataset.viewOnly = 'true';
    button.innerHTML = LOCATE_ICON;
    button.addEventListener('click', onLocateClick);
    L.DomEvent.disableClickPropagation(container);
    return container;
  },
});

// --- on-map route controls --------------------------------------------

// A hand-rolled control (no plugin) that keeps the route actions one
// click from the route itself: draw mode, reverse and clear. The bar is
// rebuilt whenever the route or the draw mode changes, so it always
// offers exactly the actions that apply.

let routeControlContainer = null;
// The index of the waypoint list item currently being dragged; null when
// no drag is in flight. Shared by the dragstart and drop handlers so a
// drop reads the source even if dataTransfer is unavailable.
let draggedWaypointIndex = null;

function mapRouteDrawLabel() {
  if (state.routeDrawMode) {
    return state.runWaypoints.length
      ? 'Done drawing (' + state.runWaypoints.length + ')'
      : 'Done drawing';
  }
  return state.runWaypoints.length
    ? 'Draw route (' + state.runWaypoints.length + ')'
    : 'Draw route';
}

// Stop a DOM click/pointer event from reaching the Leaflet map beneath
// a floating control. Must run BEFORE any handler that rebuilds the
// control DOM, otherwise the detached button's click still lands on the
// map (which in draw mode would add a ghost waypoint under the button).
function stopMapEvent(event) {
  if (!event) return;
  if (typeof L !== 'undefined' && L.DomEvent &&
      typeof L.DomEvent.stopPropagation === 'function') {
    L.DomEvent.stopPropagation(event);
  }
  if (typeof event.stopPropagation === 'function') {
    event.stopPropagation();
  }
}

// The label on the floating panel header. While a route runs it names
// the leg the device walks: the stop it left and the stop it heads for,
// or the loop back to the start point. Idle, it just counts waypoints.

function routeProgressLabel() {
  if (state.movementRunning && state.routeWaypoints.length > 0) {
    const prefix = state.movementPaused ? 'Paused: ' : 'Moving: ';
    if (state.routeIndex === -1) {
      return prefix + '#' + state.routeWaypoints.length + ' \u2192 Start';
    }
    if (state.routeIndex === 0) {
      return prefix + 'Start \u2192 #1';
    }
    if (state.routeIndex > 0) {
      return prefix + '#' + state.routeIndex + ' \u2192 #' +
        (state.routeIndex + 1);
    }
  }
  return 'Waypoints (' + state.runWaypoints.length + ')';
}

// The live route shows every stop, including the visited ones, so a
// display index maps back to the run's remaining waypoints before it
// touches the route (drag reorder, remove).

function toRunWaypointIndex(displayIndex) {
  if (state.routeIndex === null || state.routeIndex === -1) {
    return displayIndex;
  }
  return displayIndex - state.routeIndex;
}

// Collapse or expand the floating list; the header and the action row
// always stay visible, so the toggle is never lost.

function toggleWaypointListCollapsed() {
  state.waypointListCollapsed = !state.waypointListCollapsed;
  updateMapRouteControl();
}

// The panel header: a live dot and the progress label while a route
// runs, and the chevron that collapses the list.

function buildWaypointHeader(simulatingRoute) {
  const header = document.createElement('div');
  header.className = 'map-waypoint-header';

  if (simulatingRoute) {
    const dot = document.createElement('span');
    dot.className = 'route-live-dot';
    dot.setAttribute('aria-hidden', 'true');
    header.appendChild(dot);
  }

  const title = document.createElement('span');
  title.className = 'map-waypoint-title';
  title.textContent = routeProgressLabel();
  header.appendChild(title);

  const toggle = document.createElement('button');
  toggle.type = 'button';
  toggle.className = 'map-waypoint-toggle';
  toggle.setAttribute('aria-expanded',
    state.waypointListCollapsed ? 'false' : 'true');
  toggle.title = state.waypointListCollapsed
    ? 'Expand waypoints'
    : 'Collapse waypoints';
  toggle.textContent = state.waypointListCollapsed ? '\u25b8' : '\u25be';
  toggle.addEventListener('click', function (event) {
    stopMapEvent(event);
    toggleWaypointListCollapsed();
  });
  header.appendChild(toggle);
  return header;
}

// One draggable row of the floating waypoint list: a grip, the 1-based
// number, the coordinates (click to pan there) and a remove button. The
// drag events reorder the route through reorderRunWaypoint.
//
// While a route runs the row also carries its progress state: a visited
// stop is dimmed with a check mark and loses its grip and remove button
// (so a click can never break the index math), the stop being walked
// toward is highlighted, and upcoming stops stay normal. Columns keep
// their width either way, so the list stays aligned.

function buildWaypointListItem(point, index, simulatingRoute) {
  const item = document.createElement('div');
  item.className = 'map-waypoint-item';
  item.setAttribute('role', 'listitem');
  item.dataset.index = String(index);

  const visited = Boolean(simulatingRoute) &&
    (state.routeIndex === -1 ||
      (state.routeIndex !== null && index < state.routeIndex));
  const activeTarget = Boolean(simulatingRoute) &&
    state.routeIndex !== null && index === state.routeIndex;
  if (visited) item.classList.add('visited');
  if (activeTarget) item.classList.add('active-target');

  const draggable = !visited;
  item.setAttribute('draggable', draggable ? 'true' : 'false');
  item.draggable = draggable;

  const grip = document.createElement('span');
  grip.className = 'waypoint-grip';
  grip.setAttribute('aria-hidden', 'true');
  grip.textContent = '\u22ee\u22ee';
  item.appendChild(grip);

  const num = document.createElement('span');
  num.className = 'waypoint-num';
  num.textContent = visited ? '\u2713' : String(index + 1);
  item.appendChild(num);

  // A fixed-width leg badge keeps the coordinate column aligned: it is
  // empty on every row except the active target, which points right.
  if (simulatingRoute) {
    const badge = document.createElement('span');
    badge.className = 'waypoint-leg-badge';
    badge.setAttribute('aria-hidden', 'true');
    badge.textContent = activeTarget ? '\u2192' : '';
    item.appendChild(badge);
  }

  const coords = document.createElement('span');
  coords.className = 'waypoint-coords';
  const coordsText = fmtCoord(point.latitude) + ', ' +
    fmtCoord(point.longitude);
  const placeName = humanReadablePointName(point);
  coords.textContent = placeName || coordsText;
  if (placeName) coords.title = placeName + ' (' + coordsText + ')';
  coords.addEventListener('click', function (event) {
    stopMapEvent(event);
    if (map && typeof map.panTo === 'function') {
      map.panTo([point.latitude, point.longitude]);
    }
  });
  item.appendChild(coords);

  const remove = document.createElement('button');
  remove.type = 'button';
  remove.className = 'waypoint-remove';
  remove.setAttribute('aria-label', 'Remove waypoint ' + (index + 1));
  remove.title = 'Remove waypoint';
  remove.textContent = '\u00d7';
  if (visited) {
    // A visited stop is behind the run: hiding its remove keeps the
    // displayed index and the run's remaining waypoints in step.
    remove.disabled = true;
    remove.tabIndex = -1;
    remove.setAttribute('aria-hidden', 'true');
  } else {
    remove.addEventListener('click', function (event) {
      stopMapEvent(event);
      removeRunWaypoint(
        simulatingRoute ? toRunWaypointIndex(index) : index
      );
    });
  }
  item.appendChild(remove);

  if (draggable) {
    item.addEventListener('dragstart', function (event) {
      const fromIndex = simulatingRoute ? toRunWaypointIndex(index) : index;
      draggedWaypointIndex = fromIndex;
      item.classList.add('dragging');
      if (event && event.dataTransfer) {
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', String(fromIndex));
      }
    });
    item.addEventListener('dragover', function (event) {
      if (event && typeof event.preventDefault === 'function') {
        event.preventDefault();
      }
      item.classList.add('drag-over');
      if (event && event.dataTransfer) {
        event.dataTransfer.dropEffect = 'move';
      }
    });
    item.addEventListener('dragleave', function () {
      item.classList.remove('drag-over');
    });
    item.addEventListener('drop', function (event) {
      if (event && typeof event.preventDefault === 'function') {
        event.preventDefault();
      }
      item.classList.remove('drag-over');
      let fromIndex = draggedWaypointIndex;
      if (fromIndex === null && event && event.dataTransfer &&
          typeof event.dataTransfer.getData === 'function') {
        const raw = event.dataTransfer.getData('text/plain');
        fromIndex = raw === '' || raw == null ? null : Number(raw);
      }
      draggedWaypointIndex = null;
      const toIndex = simulatingRoute ? toRunWaypointIndex(index) : index;
      if (fromIndex !== null && isFinite(fromIndex) && fromIndex !== toIndex) {
        reorderRunWaypoint(fromIndex, toIndex);
      }
    });
    item.addEventListener('dragend', function () {
      item.classList.remove('dragging');
      draggedWaypointIndex = null;
    });
  }

  return item;
}

// The floating list of waypoints shown above the action bar. Only built
// when the route has waypoints, so the map stays clean otherwise. The
// mousedown guard keeps a drag on an item from starting a map drag.
// `simulatingRoute` marks live progress rows.

function buildWaypointList(points, simulatingRoute) {
  const list = document.createElement('div');
  list.className = 'map-waypoint-list';
  list.setAttribute('role', 'list');
  list.addEventListener('mousedown', function (event) {
    if (event && typeof event.stopPropagation === 'function') {
      event.stopPropagation();
    }
  });
  points.forEach(function (point, index) {
    list.appendChild(buildWaypointListItem(point, index, simulatingRoute));
  });
  return list;
}

function buildMapRouteControl(container) {
  container.textContent = '';

  const simulatingRoute = Boolean(
    state.movementRunning && state.routeWaypoints.length > 0
  );
  if (container.classList) {
    container.classList.toggle('simulating', simulatingRoute);
    container.classList.toggle('paused',
      simulatingRoute && state.movementPaused);
  }
  const displayPoints = simulatingRoute
    ? state.routeWaypoints
    : state.runWaypoints;

  if (displayPoints.length > 0) {
    container.appendChild(buildWaypointHeader(simulatingRoute));
    if (!state.waypointListCollapsed) {
      container.appendChild(buildWaypointList(displayPoints, simulatingRoute));
    }
  }

  const actions = document.createElement('div');
  actions.className = 'map-route-actions';

  const drawButton = document.createElement('button');
  drawButton.type = 'button';
  drawButton.className = 'map-route-draw' +
    (state.routeDrawMode ? ' active' : '');
  drawButton.textContent = mapRouteDrawLabel();
  drawButton.addEventListener('click', function (event) {
    stopMapEvent(event);
    toggleRouteDrawMode();
  });
  actions.appendChild(drawButton);

  if (state.runWaypoints.length >= 2) {
    const reverseButton = document.createElement('button');
    reverseButton.type = 'button';
    reverseButton.className = 'map-route-reverse';
    reverseButton.textContent = 'Reverse';
    reverseButton.addEventListener('click', function (event) {
      stopMapEvent(event);
      onReverseRouteClick();
    });
    actions.appendChild(reverseButton);
  }

  if (state.runWaypoints.length > 0) {
    const clearButton = document.createElement('button');
    clearButton.type = 'button';
    clearButton.className = 'map-route-clear';
    clearButton.textContent = 'Clear';
    clearButton.addEventListener('click', function (event) {
      stopMapEvent(event);
      clearRunRoute();
    });
    actions.appendChild(clearButton);
  }

  container.appendChild(actions);
}

function updateMapRouteControl() {
  if (!routeControlContainer) return;
  buildMapRouteControl(routeControlContainer);
}

const RouteControl = L.Control.extend({
  options: { position: 'bottomleft' },
  onAdd: function () {
    const container = L.DomUtil.create('div',
      'leaflet-bar map-route-control');
    routeControlContainer = container;
    // Without these a click, scroll or drag on a control button or list
    // item would also reach the map underneath.
    if (L.DomEvent) {
      if (typeof L.DomEvent.disableClickPropagation === 'function') {
        L.DomEvent.disableClickPropagation(container);
      }
      if (typeof L.DomEvent.disableScrollPropagation === 'function') {
        L.DomEvent.disableScrollPropagation(container);
      }
    }
    buildMapRouteControl(container);
    return container;
  },
});

// The locate button: jump to the device marker's position (the live
// position of the simulation, or the location applied last in this
// session), or reset the view when nothing was set.

function onLocateClick() {
  if (!map) return;
  const position = state.devicePosition;
  if (position) {
    map.setView([position.latitude, position.longitude], DEVICE_ZOOM);
    followDevice = true;
    return;
  }
  resetMapView();
}

// A clicked or dragged point can fall outside the valid range when the
// map is zoomed out to the world view or panned past the antimeridian:
// Leaflet then reports lng > 180 or lng < -180, which the backend store
// rejects. Leaflet's own wrap() handles its LatLng objects; the math
// below also normalizes plain {lat, lng} objects (and clamps latitude),
// so every caller gets a point the backend accepts.

function normalizeLatLng(latlng) {
  if (latlng && typeof latlng.wrap === 'function') {
    latlng = latlng.wrap();
  }
  const lat = Math.max(-90, Math.min(90, Number(latlng.lat)));
  let lng = Number(latlng.lng);
  if (lng > 180 || lng < -180) {
    lng = ((((lng + 180) % 360) + 360) % 360) - 180;
  }
  return { lat: lat, lng: lng };
}

// A map click pins that point the way a pasted coordinate search does:
// the add row appears with the coordinate ready to be named. The pin
// itself marks the point, so no transient popup is needed. In route draw
// mode the same click appends a waypoint to the run's route instead.

function onMapClick(event) {
  // Ignore clicks originating inside any floating Leaflet control
  // (e.g. waypoint list remove/clear buttons in draw mode).
  const origTarget = event && event.originalEvent && event.originalEvent.target;
  if (origTarget && typeof origTarget.closest === 'function' &&
      origTarget.closest('.leaflet-control, .leaflet-popup')) {
    return;
  }
  // Normalize once so both the waypoint path and the pin path below
  // only ever see a valid lat/lng.
  const point = normalizeLatLng(event.latlng);
  if (state.routeDrawMode) {
    addWaypointPoint(
      {latitude: point.lat, longitude: point.lng},
      'waypoint ' + (state.runWaypoints.length + 1)
    );
    return;
  }
  const lat = Number(point.lat.toFixed(5));
  const lon = Number(point.lng.toFixed(5));
  // Clear stale search results, matching the pasted-coordinate path.
  clearSearchResults();
  // Mirror the paste path: the point lands in the search field so it can
  // be refined or searched before it is named and added.
  byId('search-input').value = lat + ', ' + lon;
  pinSearchResult({ name: null, latitude: lat, longitude: lon }, null);
  setStatus(
    'Pinned ' + fmtCoord(lat) + ', ' + fmtCoord(lon) +
      '. Name it and press Add location.',
    'info'
  );
}

function toggleMap() {
  const panel = byId('map-panel');
  const collapsed = panel.classList.toggle('collapsed');
  const button = byId('map-toggle');
  button.textContent = collapsed ? 'Show map' : 'Hide map';
  button.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
  savePrefs({ mapCollapsed: collapsed });
  if (!collapsed) {
    map.invalidateSize();
    if (pendingMapRefit) {
      const refit = pendingMapRefit;
      pendingMapRefit = null;
      refit();
    }
  }
}

// --- map/table splitter ------------------------------------------------

// The map takes a share of the right panel's height and the locations
// table fills the rest. The splitter above the locations header drags
// that share between MAP_HEIGHT_MIN_PCT and MAP_HEIGHT_MAX_PCT; the
// chosen value persists in localStorage.

const MAP_HEIGHT_MIN_PCT = 20;
const MAP_HEIGHT_MAX_PCT = 75;
const MAP_HEIGHT_DEFAULT_PCT = 45;

// The share of the panel currently in effect; the drag persists this on
// mouseup and the keyboard steps it by 5.
let mapHeightPct = MAP_HEIGHT_DEFAULT_PCT;
let splitterDragging = false;

// Non-numbers (including NaN and Infinity) are rejected, not clamped.
function clampMapHeightPct(pct) {
  if (typeof pct !== 'number' || !isFinite(pct)) return null;
  return Math.min(MAP_HEIGHT_MAX_PCT, Math.max(MAP_HEIGHT_MIN_PCT, pct));
}

function applyMapHeightPct(pct) {
  const clamped = clampMapHeightPct(pct);
  if (clamped === null) return null;
  mapHeightPct = clamped;
  const panel = byId('map-panel');
  if (panel) panel.style.flexBasis = clamped + '%';
  const splitter = byId('map-splitter');
  if (splitter) splitter.setAttribute('aria-valuenow', String(clamped));
  if (map && map.invalidateSize) map.invalidateSize();
  return clamped;
}

// The drag reads the pointer's position inside the table panel, which
// spans the map and the table together: a point at 25% of its height is
// a 25% map.

function mapHeightPctFromPointer(clientY) {
  const panel = document.querySelector('.table-panel');
  if (!panel || typeof panel.getBoundingClientRect !== 'function') return null;
  const rect = panel.getBoundingClientRect();
  if (!rect || !rect.height) return null;
  return ((clientY - rect.top) / rect.height) * 100;
}

function initMapSplitter() {
  const splitter = byId('map-splitter');
  if (!splitter || typeof splitter.addEventListener !== 'function') return;

  splitter.addEventListener('mousedown', function (event) {
    splitterDragging = true;
    splitter.classList.add('dragging');
    event.preventDefault();
  });

  document.addEventListener('mousemove', function (event) {
    if (!splitterDragging) return;
    const pct = mapHeightPctFromPointer(event.clientY);
    if (pct !== null) applyMapHeightPct(pct);
  });

  document.addEventListener('mouseup', function () {
    if (!splitterDragging) return;
    splitterDragging = false;
    splitter.classList.remove('dragging');
    savePrefs({ mapHeightPct: mapHeightPct });
    if (map && map.invalidateSize) map.invalidateSize();
  });

  // Arrow keys step the split so the handle is usable without a pointer.
  splitter.addEventListener('keydown', function (event) {
    let next = null;
    if (event.key === 'ArrowUp') next = mapHeightPct - 5;
    else if (event.key === 'ArrowDown') next = mapHeightPct + 5;
    if (next === null) return;
    event.preventDefault();
    const applied = applyMapHeightPct(next);
    if (applied !== null) savePrefs({ mapHeightPct: applied });
  });
}

// --- device marker and trail -----------------------------------------

// The "iPhone" marker: the position the app last set on the device
// (backend device_position). Visually distinct from the hollow dots of
// saved locations: a solid accent dot with a contrasting ring. While a
// movement simulation runs it pulses, and a dashed trail shows where
// the run went; the trail stays visible after a stop.

function setDevicePosition(position) {
  state.devicePosition = position;
  renderDeviceMarker();
  if (Object.keys(markerById).length) refreshLocationPopups();
}

function refreshDevicePosition() {
  const device = selectedDevice();
  return call('device_position', device ? device.udid : null).then(
    function (result) {
      if (result.ok) setDevicePosition(result.data);
    }
  );
}

function renderDeviceMarker() {
  if (!map) return;
  const position = state.devicePosition;
  if (!position) {
    if (deviceMarker) {
      map.removeLayer(deviceMarker);
      deviceMarker = null;
    }
    return;
  }
  const latlng = [position.latitude, position.longitude];
  if (deviceMarker) {
    deviceMarker.setLatLng(latlng);
    return;
  }
  deviceMarker = L.marker(latlng, {
    icon: L.divIcon({
      className: 'map-marker device',
      iconSize: [16, 16],
      iconAnchor: [8, 8],
    }),
  }).addTo(map);
  deviceMarker.bindPopup('iPhone - set by this app');
}

function setDevicePulse(pulse) {
  if (!deviceMarker || !deviceMarker.getElement) return;
  const element = deviceMarker.getElement();
  if (element) element.classList.toggle('pulse', pulse);
}

function clearDeviceTrail() {
  if (deviceTrail) {
    map.removeLayer(deviceTrail);
    deviceTrail = null;
  }
  deviceTrailPoints = [];
  updateActionState();
}

function extendDeviceTrail(latlng) {
  deviceTrailPoints.push(latlng);
  updateActionState();
  if (deviceTrail) {
    deviceTrail.setLatLngs(deviceTrailPoints);
    return;
  }
  deviceTrail = L.polyline(deviceTrailPoints, {
    className: 'device-trail',
    interactive: false,
  }).addTo(map);
}

// The planned route ahead of the device: a solid green line while the
// run follows roads toward its destination. Cleared when the run stops,
// wanders, or the simulated location is cleared.
let plannedRoute = null;

function updatePlannedRoute(data) {
  if (!map) return;
  const points = (data && data.planned_path) || [];
  if (!points.length) {
    clearPlannedRoute();
    return;
  }
  if (!plannedRoute) {
    plannedRoute = L.polyline(points, {
      className: 'planned-route',
      interactive: false,
    }).addTo(map);
  } else {
    plannedRoute.setLatLngs(points);
  }
}

function clearPlannedRoute() {
  if (plannedRoute) {
    map.removeLayer(plannedRoute);
    plannedRoute = null;
  }
}

// The route on the map: a numbered marker per waypoint, joined by a
// thin preview line. Reached waypoints drop off as a run moves on, so
// what is left is the route still ahead.

let waypointLayer = null;
let routePreview = null;

// A numbered waypoint marker: drag to move it, click to open its own
// options (move earlier/later, remove).

// The offset that turns an index in the remaining run waypoints into the
// stop's original 1-based route number. Reached stops stay on the route
// (routeWaypoints), so while a run walks toward stop N the markers must
// keep counting from N + 1 instead of restarting at 1.

function waypointDisplayOffset() {
  if (state.movementRunning && state.routeWaypoints.length > 0 &&
      state.routeIndex !== null && state.routeIndex > 0) {
    return state.routeIndex;
  }
  return 0;
}

function waypointPopup(point, index, displayNumber) {
  const popup = document.createElement('div');
  const header = document.createElement('div');
  header.className = 'popup-header';
  const title = document.createElement('strong');
  title.className = 'popup-title';
  const number = displayNumber != null ? displayNumber : index + 1;
  title.textContent = 'Waypoint #' + number +
    (point.name ? ' \u00b7 ' + point.name : '');
  const coords = document.createElement('div');
  coords.className = 'popup-coords';
  coords.textContent = fmtCoord(point.latitude) + ', ' +
    fmtCoord(point.longitude);
  header.appendChild(title);
  header.appendChild(coords);
  popup.appendChild(header);

  const actions = document.createElement('div');
  actions.className = 'popup-actions';

  const earlier = document.createElement('button');
  earlier.type = 'button';
  earlier.textContent = '↑ Earlier';
  earlier.disabled = index === 0;
  earlier.addEventListener('click', function () {
    reorderRunWaypoint(index, index - 1);
  });

  const later = document.createElement('button');
  later.type = 'button';
  later.textContent = '↓ Later';
  later.disabled = index === state.runWaypoints.length - 1;
  later.addEventListener('click', function () {
    reorderRunWaypoint(index, index + 1);
  });

  const remove = document.createElement('button');
  remove.type = 'button';
  remove.className = 'danger popup-action-full';
  remove.textContent = 'Remove';
  remove.addEventListener('click', function () {
    removeRunWaypoint(index);
  });

  [earlier, later, remove].forEach(function (button) {
    actions.appendChild(button);
  });
  popup.appendChild(actions);
  return popup;
}

function renderWaypointMarkers() {
  if (!waypointLayer) return;
  waypointLayer.clearLayers();
  const offset = waypointDisplayOffset();
  state.runWaypoints.forEach(function (point, index) {
    const displayNumber = offset + index + 1;
    const marker = L.marker([point.latitude, point.longitude], {
      draggable: true,
      title: 'Drag to move, click for waypoint options',
      icon: L.divIcon({
        className: 'map-marker waypoint',
        html: String(displayNumber),
        iconSize: [18, 18],
        iconAnchor: [9, 9],
      }),
    });
    // A drag moves the point, a click opens its options. Minimal test
    // stubs return a marker without bindPopup/on, so guard each wire.
    if (marker && typeof marker.bindPopup === 'function') {
      marker.bindPopup(waypointPopup(point, index, displayNumber),
        MAP_POPUP_OPTIONS);
    }
    if (marker && typeof marker.on === 'function') {
      marker.on('dragend', function () {
        const position = normalizeLatLng(marker.getLatLng());
        moveRunWaypoint(index, position.lat, position.lng);
      });
      marker.on('click', function (event) {
        // Without this the click would also land on the map and pin a
        // new point. Test stubs may not provide L.DomEvent.
        if (typeof L !== 'undefined' && L.DomEvent &&
            typeof L.DomEvent.stopPropagation === 'function' && event) {
          L.DomEvent.stopPropagation(event);
        }
      });
    }
    waypointLayer.addLayer(marker);
  });
  renderRoutePreview();
}

function renderRoutePreview() {
  if (!map) return;
  if (routePreview) {
    map.removeLayer(routePreview);
    routePreview = null;
  }
  if (state.runWaypoints.length < 2) return;
  routePreview = L.polyline(waypointPairs(), {
    className: 'route-preview',
    interactive: false,
  }).addTo(map);
}

// A new run restarts the trail from the run's start position; the
// device marker pulses while the run is active.

function beginDeviceTrail(current) {
  clearDeviceTrail();
  if (!current) return;
  setDevicePosition({latitude: current.lat, longitude: current.lon});
  extendDeviceTrail([current.lat, current.lon]);
  setDevicePulse(true);
}

// Move the device marker to the run's current position and extend the
// trail by that point.

function trackDeviceOnStatus(data) {
  if (!data || !data.current) return;
  const current = data.current;
  setDevicePosition({latitude: current.lat, longitude: current.lon});
  extendDeviceTrail([current.lat, current.lon]);
}
