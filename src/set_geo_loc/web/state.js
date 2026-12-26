'use strict';

// Frontend state. The selected device, the session-only marker for the
// last applied location, and a busy flag shared by all device operations.

const state = {
  devices: [],
  selectedUdid: null,
  // Per-device position and simulation state, keyed by udid; refreshed
  // after every action that can change a device and by refreshDeviceStatuses.
  deviceStatuses: {},
  // When true, an apply or Go targets every connected device, not only
  // the selected one. Persisted in prefs.
  applyAllDevices: false,
  locations: [],
  lastAppliedId: null,
  busy: false,
  sortKey: null,
  sortAscending: true,
  // Pagination and server-side query state: the table shows one page
  // of the store; mapLocations holds every saved pin for the map.
  page: 1,
  pageSize: 25,
  totalLocations: 0,
  totalPages: 1,
  filterText: '',
  // Tag and favorites filters, applied by the backend query and by the
  // client-side fallback alike.
  activeTag: '',
  favoritesOnly: false,
  favoritesFirst: false,
  // Every tag currently in use, newest query; drives the filter chips.
  allTags: [],
  // Recently applied spots, newest first; drives the Recent dropdown.
  history: [],
  mapLocations: [],
  movementRunning: false,
  // The pinned search result or map click waiting to be added:
  // {name (or null), latitude, longitude}.
  searchPin: null,
  // The search results currently offered in the dropdown, capped at 5.
  searchResults: [],
  // The position the app last set on the device ({latitude,
  // longitude} or null); drives the iPhone device marker.
  devicePosition: null,
  // The saved location being edited in the table, or null.
  editingId: null,
  // The run's route: an ordered list of {latitude, longitude} waypoints
  // the simulation visits in order; without one it wanders freely.
  runWaypoints: [],
  // The full ordered route reported by the active simulation, with any
  // .name carried over from runWaypoints; drives live progress marking.
  routeWaypoints: [],
  // The 0-based index of the waypoint the active run walks toward, -1
  // while it loops back to the start point, or null when no route runs.
  routeIndex: null,
  // True while the floating waypoint list is collapsed to its header.
  waypointListCollapsed: false,
  // True while the map is in route draw mode: a map click appends a
  // waypoint instead of pinning a search result.
  routeDrawMode: false,
  // Where the route ends: its last waypoint. Derived from the route so
  // the two can never disagree.
  get runDestination() {
    return this.runWaypoints.length
      ? this.runWaypoints[this.runWaypoints.length - 1]
      : null;
  },
  // True while an active run is paused by the Pause button.
  movementPaused: false,
  // Points imported from a GPX file ([lat, lon] pairs, or null); when
  // set, the next run follows this route instead of planned roads.
  gpxPoints: null,
  // Saved routes from the store, newest first: {id, name, waypoints
  // ([[lat, lon], ...]), created_at}. The panel offers them to load,
  // rename or delete.
  routes: [],
};

// View preferences (sort, map state, tile layer, last speed) persist in
// localStorage. The node test harness has no localStorage, so both
// helpers no-op when it is missing.

const PREFS_KEY = 'set-geo-loc-prefs';

// Row counts the per-page picker offers; anything else is ignored.
const PAGE_SIZES = [10, 25, 50, 100];

function loadPrefs() {
  if (typeof localStorage === 'undefined') return {};
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch (err) {
    return {};
  }
}

function savePrefs(patch) {
  if (typeof localStorage === 'undefined') return;
  try {
    const current = loadPrefs();
    Object.assign(current, patch);
    localStorage.setItem(PREFS_KEY, JSON.stringify(current));
  } catch (err) {
    // A full or unreadable store is not worth crashing over.
  }
}

function byId(id) {
  return document.getElementById(id);
}

function call(method) {
  const args = Array.prototype.slice.call(arguments, 1);
  return window.pywebview.api[method].apply(null, args).then(
    function (result) {
      if (!result || result.ok === undefined) {
        return { ok: false, error: 'Unexpected reply from the backend.' };
      }
      return result;
    },
    function (err) {
      return { ok: false, error: (err && err.message) || String(err) };
    }
  );
}

// --- status and busy state -------------------------------------------

let busyCount = 0;

// The log panel reads top to bottom like a terminal: history sits
// above, the newest line lands at the bottom and the panel follows it.
const LOG_LIMIT = 8;

function setStatus(message, kind) {
  if (!message) return;
  const log = byId('log');
  const line = document.createElement('div');
  line.className = 'log-line' + (kind ? ' ' + kind : '');
  line.textContent = message;
  log.appendChild(line);
  while (log.childNodes.length > LOG_LIMIT) {
    log.removeChild(log.firstChild);
  }
  log.scrollTop = log.scrollHeight;
}

function setBusy(busy) {
  busyCount += busy ? 1 : -1;
  if (busyCount < 0) busyCount = 0;
  state.busy = busyCount > 0;
  updateActionState();
}

function updateActionState() {
  const deviceChosen = Boolean(state.selectedUdid);
  document.querySelectorAll('button').forEach(function (btn) {
    // View-only buttons (the locate control) never touch the backend,
    // so a busy operation does not disable them.
    if (btn.dataset.viewOnly === 'true') return;
    const needsDevice = btn.dataset.needsDevice === 'true';
    let disabled = (needsDevice && !deviceChosen) || state.busy;
    if (btn.id === 'movement-stop-button' ||
        btn.id === 'movement-pause-button') {
      disabled = disabled || !state.movementRunning;
    }
    if (btn.id === 'movement-start-button') {
      disabled = disabled || (state.movementRunning && !state.movementPaused);
    }
    if (btn.id === 'go-to-button') {
      // Go to needs a real point in the panel: a pinned search result,
      // pasted coordinates or a map click.
      disabled = disabled || !(state.searchPin ||
        parseCoordinates(byId('search-input').value));
    }
    if (btn.id === 'save-position') {
      disabled = disabled || !state.devicePosition;
    }
    if (btn.id === 'movement-export-gpx') {
      // Export needs a trail: there is nothing to write before the
      // run moved. deviceTrailPoints is cleared and rebuilt by the
      // trail helpers, which refresh this state.
      disabled = disabled || deviceTrailPoints.length === 0;
    }
    if (btn.id === 'export-locations') {
      // Export needs records: the library must hold at least one
      // location, even when the current page happens to be empty.
      disabled = disabled || (state.totalLocations === 0 &&
        state.locations.length === 0);
    }
    if (btn.id === 'movement-save-route') {
      // There is nothing to name until a route exists: either planned
      // waypoints or an imported GPX track.
      disabled = disabled || !routePointsAvailable();
    }
    if (btn.id === 'saved-route-load' || btn.id === 'saved-route-rename' ||
        btn.id === 'saved-route-delete') {
      disabled = disabled || !selectedRouteId();
    }
    btn.disabled = disabled;
  });
  renderPager();
}

// True while there is a route to save: planned waypoints, or an
// imported GPX track. Shared by updateActionState and the save handler.
function routePointsAvailable() {
  return state.runWaypoints.length > 0 ||
    Boolean(state.gpxPoints && state.gpxPoints.length > 0);
}

// The id chosen in the saved-routes dropdown, or '' when none is. The
// select itself lives in the movement panel and is managed by
// renderSavedRoutes.
function selectedRouteId() {
  const select = byId('saved-route-select');
  return select && select.value ? String(select.value) : '';
}

// Runs one backend operation with the busy state held for its whole
// duration; an unexpected throw still releases the busy state.

function runBusy(work) {
  setBusy(true);
  return Promise.resolve()
    .then(work)
    .catch(function (err) {
      setStatus('Unexpected error: ' + ((err && err.message) || err), 'error');
    })
    .then(function () {
      setBusy(false);
    });
}

// --- devices ----------------------------------------------------------

function deviceLabel(device) {
  const parts = [device.name || device.udid];
  if (device.model && device.model !== device.name) {
    parts.push(device.model);
  }
  const flags = [];
  if (device.simulator) flags.push('simulator');
  if (device.connection_state) flags.push(device.connection_state);
  if (device.boot_state && device.boot_state !== 'booted') {
    flags.push(device.boot_state);
  }
  if (flags.length) parts.push('(' + flags.join(', ') + ')');
  const status = state.deviceStatuses && state.deviceStatuses[device.udid];
  if (status) {
    parts.push(status.simulating ? '[simulating]' : '[location set]');
  }
  return parts.join(' - ');
}

// Connected, booted devices sort first: they are the ones a run or a Go
// can actually reach. The sort is stable, so devices without the state
// fields keep their backend order.

function deviceSortRank(device) {
  const connected = device.connection_state === 'connected';
  const booted = device.boot_state === 'booted';
  if (connected && booted) return 0;
  if (connected || booted) return 1;
  return 2;
}

function sortDevices(devices) {
  return devices.slice().sort(function (a, b) {
    return deviceSortRank(a) - deviceSortRank(b);
  });
}

function renderDevices() {
  const select = byId('device-select');
  select.textContent = '';
  if (!state.devices.length) {
    const option = document.createElement('option');
    option.value = '';
    option.textContent = 'No devices found';
    select.appendChild(option);
    select.disabled = true;
    state.selectedUdid = null;
  } else {
    select.disabled = false;
    const ordered = sortDevices(state.devices);
    ordered.forEach(function (device) {
      const option = document.createElement('option');
      option.value = device.udid;
      option.textContent = deviceLabel(device);
      select.appendChild(option);
    });
    const stillThere = state.devices.some(function (d) {
      return d.udid === state.selectedUdid;
    });
    // Every device-scoped button (Clear included) stays disabled without a
    // selection, so the first (most usable) device is picked until the
    // user chooses one.
    if (!stillThere) state.selectedUdid = ordered[0].udid;
    select.value = state.selectedUdid || '';
  }
  // Apply-to-all needs more than one device to make sense, so the row
  // stays hidden until a second one appears. The checkbox follows the
  // persisted state, which applyPrefs restores.
  const applyRow = byId('apply-all-row');
  if (applyRow && applyRow.classList) {
    applyRow.classList.toggle('hidden', state.devices.length < 2);
  }
  const applyBox = byId('apply-all-devices');
  if (applyBox) applyBox.checked = state.applyAllDevices;
  // Selecting a device gates the device-scoped buttons. Startup runs the
  // scan without runBusy, so nothing else refreshes them after the scan.
  updateActionState();
}

// Pull the per-device position and simulation state so the device list
// can show a status tag. The bridge may lack device_statuses (the node
// harness, older backends), so the probe is guarded like the others.
function refreshDeviceStatuses() {
  if (!window.pywebview || !window.pywebview.api ||
      typeof window.pywebview.api.device_statuses !== 'function') {
    return Promise.resolve();
  }
  return call('device_statuses').then(function (result) {
    if (!result.ok) return;
    state.deviceStatuses = result.data || {};
    renderDevices();
  });
}

function selectedDevice() {
  return state.devices.find(function (d) {
    return d.udid === state.selectedUdid;
  });
}

// Startup probe: can xcrun reach devicectl at all? Guarded so bridges
// without check_environment (the minimal node harness, older backends)
// are ignored instead of throwing. The probe also reports whether the
// backend pushes events, which retires the polling fallback.

// Polling fallback timers: cleared once check_environment reports
// push_enabled, because the backend then pushes every change itself.
let movementPollTimer = null;
let storeWatchTimer = null;

function checkEnvironment() {
  if (!window.pywebview || !window.pywebview.api ||
      typeof window.pywebview.api.check_environment !== 'function') {
    return;
  }
  call('check_environment').then(function (result) {
    if (!result.ok) {
      setStatus('Environment check failed: ' + result.error, 'error');
      return;
    }
    if (!result.data.available) {
      setStatus('devicectl is not available: ' +
        (result.data.message || 'unknown reason'), 'error');
    }
    if (result.data.push_enabled) {
      clearInterval(movementPollTimer);
      clearInterval(storeWatchTimer);
    }
  });
}

// The scan itself announces its start, so both the Refresh button and
// startup show the wait; the busy state is the button's contract and
// stays in refreshDevices. Startup runs the scan bare so the rest of the
// UI stays live during the slow probe.
function scanDevices() {
  setStatus('Looking for devices...', 'info');
  return call('list_devices').then(function (result) {
    if (!result.ok) {
      state.devices = [];
      renderDevices();
      setStatus('Could not list devices: ' + result.error, 'error');
      return;
    }
    state.devices = result.data;
    renderDevices();
    refreshDeviceStatuses();
    if (!state.devices.length) {
      setStatus('No devices found. Connect an iPhone and press Refresh.', 'info');
    } else {
      setStatus(state.devices.length + ' device(s) found.', 'success');
    }
  });
}

// User-initiated refresh: the busy state is the button's contract, so it
// stays here, not in scanDevices.
function refreshDevices() {
  return runBusy(scanDevices);
}
