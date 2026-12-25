'use strict';

// Frontend state. The selected device, the session-only marker for the
// last applied location, and a busy flag shared by all device operations.

const state = {
  devices: [],
  selectedUdid: null,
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
    btn.disabled = disabled;
  });
  renderPager();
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
  // Selecting a device gates the device-scoped buttons. Startup runs the
  // scan without runBusy, so nothing else refreshes them after the scan.
  updateActionState();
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

// --- locations --------------------------------------------------------

function renderLocations() {
  const table = byId('location-table');
  table.textContent = '';
  const visible = queryLocationsAvailable() ? state.locations : visibleLocations();
  const empty = byId('no-locations');
  empty.classList.toggle('hidden', visible.length > 0);
  if (!visible.length) {
    empty.textContent = state.filterText.trim()
      ? 'No matching locations.'
      : 'No saved locations yet. Add one on the left.';
  }
  visible.forEach(function (location) {
    table.appendChild(locationRow(location));
  });
  updateSortHeaders();
}

// The filter box narrows the table by a name or timezone substring;
// the stored order never changes.

function visibleLocations() {
  const filterInput = byId('location-filter');
  const filter = filterInput && filterInput.value
    ? String(filterInput.value).trim().toLowerCase() : '';
  if (!filter) return sortedLocations();
  return sortedLocations().filter(function (location) {
    return String(location.name || '').toLowerCase().indexOf(filter) !== -1 ||
      String(location.timezone || '').toLowerCase().indexOf(filter) !== -1;
  });
}

// Sort is a view concern: the stored order never changes, and a chosen
// sort survives reloads because it lives in state.

function sortedLocations() {
  if (!state.sortKey) return state.locations;
  const key = state.sortKey;
  const field = key === 'local_time' ? 'utc_offset_minutes' : key;
  const direction = state.sortAscending ? 1 : -1;
  return state.locations.slice().sort(function (a, b) {
    const va = a[field];
    const vb = b[field];
    // Missing values sort last in both directions, matching SQLite.
    if (va == null && vb == null) return 0;
    if (va == null) return 1;
    if (vb == null) return -1;
    return direction * compareBy(a, b, field);
  });
}

function compareBy(a, b, key) {
  const va = a[key];
  const vb = b[key];
  if (va == null && vb == null) return 0;
  if (va == null) return 1;
  if (vb == null) return -1;
  if (typeof va === 'number') return va - vb;
  return String(va).localeCompare(String(vb));
}

function toggleSort(key) {
  if (state.sortKey === key) {
    state.sortAscending = !state.sortAscending;
  } else {
    state.sortKey = key;
    state.sortAscending = true;
  }
  state.page = 1;
  savePrefs({ sortKey: state.sortKey, sortAscending: state.sortAscending });
  if (queryLocationsAvailable()) {
    reloadLocations();
  } else {
    renderLocations();
    updateActionState();
  }
}

function updateSortHeaders() {
  document.querySelectorAll('.sort-header').forEach(function (btn) {
    const active = btn.dataset.sort === state.sortKey;
    btn.classList.toggle('sorted', active);
    const arrow = active ? (state.sortAscending ? ' \u25b2' : ' \u25bc') : '';
    btn.textContent = btn.dataset.label + arrow;
  });
}

function locationRow(location) {
  const editing = state.editingId === location.id;
  const tr = document.createElement('tr');
  tr.className = 'location' +
    (location.id === state.lastAppliedId ? ' current' : '') +
    (editing ? ' editing' : '');
  tr.dataset.id = location.id;
  tr.dataset.offset = location.utc_offset_minutes == null
    ? '' : String(location.utc_offset_minutes);

  // While the row is being edited the three editable columns hold
  // input fields; the references feed saveEdit().
  const fields = editing ? {} : null;
  const nameCell = document.createElement('td');
  if (editing) {
    fields.name = editInput(location.name, 'name');
    nameCell.appendChild(fields.name);
  } else {
    const nameLine = document.createElement('div');
    nameLine.className = 'location-name';
    nameLine.textContent = location.name;
    nameCell.appendChild(nameLine);
  }
  tr.appendChild(nameCell);

  tr.appendChild(coordCell(location, 'latitude', fields));
  tr.appendChild(coordCell(location, 'longitude', fields));

  const tzCell = document.createElement('td');
  tzCell.className = 'tz';
  tzCell.textContent = location.timezone || 'unknown';
  tr.appendChild(tzCell);

  const clockCell = document.createElement('td');
  clockCell.className = 'num location-clock';
  clockCell.textContent = location.timezone
    ? localDateTime(new Date(Date.now() + location.utc_offset_minutes * 60000))
    : '-- --:--';
  tr.appendChild(clockCell);

  const actionsCell = document.createElement('td');
  actionsCell.appendChild(editing
    ? editActions(fields, location)
    : locationActions(location));
  tr.appendChild(actionsCell);
  if (editing) wireEditKeys(fields, location);
  // Clicking a row zooms the map to that location; the buttons and the
  // edit fields in the row are not row clicks, and an open edit keeps
  // the view still.
  tr.addEventListener('click', function (event) {
    if (state.editingId === location.id) return;
    if (event.target.closest('button') || event.target.closest('input')) return;
    focusLocation(location);
  });
  return tr;
}

function coordCell(location, field, fields) {
  const td = document.createElement('td');
  td.className = 'num';
  if (fields) {
    fields[field] = editInput(String(location[field]), field);
    td.appendChild(fields[field]);
  } else {
    td.textContent = fmtCoord(location[field]);
  }
  return td;
}

function editInput(value, field) {
  const input = document.createElement('input');
  input.type = 'text';
  input.className = 'edit-input';
  input.dataset.field = field;
  input.value = value;
  return input;
}

function locationActions(location) {
  const actions = document.createElement('div');
  actions.className = 'location-actions';

  const goButton = document.createElement('button');
  goButton.type = 'button';
  goButton.textContent = 'Go';
  goButton.dataset.needsDevice = 'true';
  goButton.addEventListener('click', function () {
    applyLocation(location);
  });
  actions.appendChild(goButton);

  // Row actions (Edit / Remove) live behind a small popup menu.
  const menuButton = document.createElement('button');
  menuButton.type = 'button';
  menuButton.className = 'row-menu-button';
  menuButton.textContent = '...';
  menuButton.setAttribute('aria-label', 'Row actions');
  menuButton.addEventListener('click', function () {
    openRowMenu(menuButton, location);
  });
  actions.appendChild(menuButton);
  return actions;
}

function editActions(fields, location) {
  const actions = document.createElement('div');
  actions.className = 'location-actions';

  const saveButton = document.createElement('button');
  saveButton.type = 'button';
  saveButton.className = 'primary';
  saveButton.textContent = 'Save';
  saveButton.addEventListener('click', function () {
    saveEdit(fields, location);
  });
  actions.appendChild(saveButton);

  const cancelButton = document.createElement('button');
  cancelButton.type = 'button';
  cancelButton.textContent = 'Cancel';
  cancelButton.addEventListener('click', cancelEdit);
  actions.appendChild(cancelButton);
  return actions;
}

// Enter saves the edited row and Escape cancels it, mirroring the two
// buttons; the document-level Escape handler stays as the fallback.

function wireEditKeys(fields, location) {
  ['name', 'latitude', 'longitude'].forEach(function (field) {
    fields[field].addEventListener('keydown', function (event) {
      if (event.key === 'Enter') {
        if (event.preventDefault) event.preventDefault();
        saveEdit(fields, location);
      } else if (event.key === 'Escape') {
        cancelEdit();
      }
    });
  });
}

function saveEdit(fields, location) {
  const latText = fields.latitude.value.trim();
  const lonText = fields.longitude.value.trim();
  const latitude = Number(latText);
  const longitude = Number(lonText);
  if (!latText || !lonText || !isFinite(latitude) || !isFinite(longitude)) {
    setStatus('Latitude and longitude must be numbers.', 'error');
    return;
  }
  const name = fields.name.value.trim();
  runBusy(function () {
    setStatus('Saving "' + location.name + '"...', 'info');
    return call('update_location', location.id, name, latitude, longitude)
      .then(function (result) {
        if (!result.ok) {
          setStatus(result.error, 'error');
          return;
        }
        state.editingId = null;
        setStatus('Saved "' + name + '".', 'success');
        return reloadLocations();
      });
  });
}

function cancelEdit() {
  if (state.editingId === null) return;
  state.editingId = null;
  renderLocations();
}

// The row action menu: one popup at a time, anchored under its button.
let rowMenu = null;

function closeRowMenu() {
  if (!rowMenu) return;
  document.body.removeChild(rowMenu);
  rowMenu = null;
}

function openRowMenu(anchor, location) {
  if (rowMenu && rowMenu.anchor === anchor) {
    closeRowMenu();
    return;
  }
  const rect = anchor.getBoundingClientRect();
  closeRowMenu();
  cancelEdit();
  const menu = document.createElement('div');
  menu.className = 'row-menu';
  menu.style.left = Math.max(8, rect.right - 120) + 'px';
  menu.style.top = rect.bottom + 4 + 'px';
  menu.anchor = anchor;

  const editItem = document.createElement('button');
  editItem.type = 'button';
  editItem.textContent = 'Edit';
  editItem.addEventListener('click', function () {
    closeRowMenu();
    state.editingId = location.id;
    renderLocations();
  });
  menu.appendChild(editItem);

  // Remove keeps its two-step confirmation inside the menu.
  const removeItem = document.createElement('button');
  removeItem.type = 'button';
  removeItem.className = 'remove';
  removeItem.textContent = 'Remove';
  removeItem.addEventListener('click', function () {
    armRemove(removeItem, location);
  });
  menu.appendChild(removeItem);

  document.body.appendChild(menu);
  rowMenu = menu;
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;
  if (vw > 0 || vh > 0) {
    const menuRect = menu.getBoundingClientRect();
    if (vw > 0) {
      const left = Math.max(8, Math.min(rect.right - 120, vw - menuRect.width - 8));
      menu.style.left = left + 'px';
    }
    if (vh > 0) {
      let top = rect.bottom + 4;
      if (top + menuRect.height > vh - 8 && rect.top - 4 - menuRect.height >= 8) {
        top = rect.top - 4 - menuRect.height;
      } else {
        top = Math.max(8, Math.min(top, vh - menuRect.height - 8));
      }
      menu.style.top = top + 'px';
    }
  }
}

function fmtCoord(value) {
  return Number(value).toFixed(4);
}

// Two-step inline confirmation: the first click arms the button, the
// second click within the timeout removes the location.

function armRemove(button, location) {
  if (button.dataset.armed === 'true') {
    clearTimeout(Number(button.dataset.timer));
    removeLocation(location);
    return;
  }
  button.dataset.armed = 'true';
  button.dataset.label = button.textContent;
  button.textContent = 'Confirm?';
  button.classList.add('armed');
  button.dataset.timer = String(setTimeout(function () {
    disarm(button);
  }, 4000));
}

function disarm(button) {
  if (!button.isConnected) return;
  clearTimeout(Number(button.dataset.timer));
  delete button.dataset.armed;
  delete button.dataset.timer;
  button.textContent = button.dataset.label || 'Remove';
  button.classList.remove('armed');
}

function disarmAll() {
  document.querySelectorAll('button.armed').forEach(disarm);
}

// The backend does the filtering, sorting and paging in SQL. Minimal
// test stubs (and older backends) only provide list_locations, so the
// table falls back to the client-side path.

function queryLocationsAvailable() {
  return Boolean(
    window.pywebview && window.pywebview.api &&
    typeof window.pywebview.api.query_locations === 'function'
  );
}

function reloadLocations() {
  if (queryLocationsAvailable()) {
    return call(
      'query_locations', state.filterText, state.sortKey,
      state.sortAscending, state.page, state.pageSize
    ).then(function (result) {
      if (!result.ok) {
        scrollTableOnReload = false;
        setStatus('Could not load locations: ' + result.error, 'error');
        return;
      }
      const data = result.data;
      state.locations = data.items;
      state.totalLocations = data.total;
      state.page = data.page;
      state.pageSize = data.page_size;
      state.totalPages = data.total_pages;
      return refreshMapLocations().then(finishLocationReload);
    });
  }
  return call('list_locations').then(function (result) {
    if (!result.ok) {
      setStatus('Could not load locations: ' + result.error, 'error');
      return;
    }
    state.locations = result.data;
    state.mapLocations = result.data;
    state.totalLocations = result.data.length;
    state.totalPages = 1;
    state.page = 1;
    finishLocationReload();
  });
}

// The map keeps every saved pin, not just the rows of the current
// page. list_locations is the full list; without it (or on failure)
// the map falls back to the page the table shows.

function refreshMapLocations() {
  if (!window.pywebview || !window.pywebview.api ||
      typeof window.pywebview.api.list_locations !== 'function') {
    state.mapLocations = state.locations;
    return Promise.resolve();
  }
  return call('list_locations').then(function (result) {
    state.mapLocations = result.ok ? result.data : state.locations;
  });
}

function finishLocationReload() {
  if (state.lastAppliedId && !state.mapLocations.some(function (l) {
    return l.id === state.lastAppliedId;
  })) {
    state.lastAppliedId = null;
  }
  renderLocations();
  if (scrollTableOnReload) {
    scrollTableOnReload = false;
    scrollTableToTop();
  }
  renderPager();
  renderMarkers();
  updateActionState();
  tickClocks();
  syncStoreToken();
}

let scrollTableOnReload = false;

function scrollTableToTop() {
  const scroller = document.querySelector &&
    document.querySelector('.table-scroll');
  if (scroller) scroller.scrollTop = 0;
}

// The filter box is a server-side query now: every keystroke asks the
// backend for the first page that matches, from page one.

function onLocationFilterInput() {
  state.filterText = byId('location-filter').value;
  state.page = 1;
  if (queryLocationsAvailable()) {
    reloadLocations();
  } else {
    renderLocations();
  }
}

function onPagePrevClick() {
  if (state.page > 1) {
    state.page -= 1;
    scrollTableOnReload = true;
    reloadLocations();
  }
}

function onPageNextClick() {
  if (state.page < state.totalPages) {
    state.page += 1;
    scrollTableOnReload = true;
    reloadLocations();
  }
}

function onPageSizeChange() {
  state.pageSize = Number(byId('page-size').value);
  state.page = 1;
  scrollTableOnReload = true;
  savePrefs({ pageSize: state.pageSize });
  reloadLocations();
}

// The pager shows the page position and hides itself when the store
// is empty; the buttons also wait out a busy operation.

function renderPager() {
  const pager = byId('location-pager');
  const hasRows = state.totalLocations > 0;
  pager.classList.toggle('hidden', !hasRows);
  if (!hasRows) return;
  byId('page-info').textContent = 'Page ' + state.page + ' of ' +
    state.totalPages + ' (' + state.totalLocations + ')';
  byId('page-prev').disabled = state.busy || state.page <= 1;
  byId('page-next').disabled = state.busy || state.page >= state.totalPages;
}

// --- saved locations import and export ---------------------------------

// Import reads the chosen JSON file in the browser and hands the raw
// text to the backend, which validates every record, skips exact
// duplicates and appends the rest in a single write.

function onImportLocationsClick() {
  byId('locations-file-input').click();
}

function onLocationsFileChosen() {
  const input = byId('locations-file-input');
  const file = input.files && input.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = function () {
    runBusy(function () {
      return call('import_locations', String(reader.result)).then(
        function (result) {
          if (!result.ok) {
            setStatus('Import failed: ' + result.error, 'error');
            return;
          }
          const added = result.data.added;
          const skipped = result.data.skipped;
          setStatus(
            skipped > 0
              ? 'Imported ' + added + ' location(s), skipped ' +
                skipped + ' duplicate(s).'
              : 'Imported ' + added + ' location(s).',
            'success'
          );
          return reloadLocations();
        }
      );
    });
  };
  reader.onerror = function () {
    setStatus('Import failed: the file could not be read.', 'error');
  };
  reader.readAsText(file);
  // Clearing the field lets the same file be chosen again.
  input.value = '';
}

// Export writes the whole saved-locations library; the backend offers a
// save dialog and returns the chosen path.

function onExportLocationsClick() {
  runBusy(function () {
    return call('export_locations').then(function (result) {
      if (!result.ok) {
        setStatus('Locations export failed: ' + result.error, 'error');
        return;
      }
      setStatus('Locations exported: ' + result.data.path, 'success');
    });
  });
}

// --- place search and add --------------------------------------------

// A query that parses as "lat, lon" pins directly; anything else goes to
// Nominatim through the backend. Searches run only on an explicit button
// click (one at a time), per the Nominatim usage policy.

function onSearchSubmit(event) {
  event.preventDefault();
  const query = byId('search-input').value.trim();
  if (!query) {
    setStatus('Type a place name or coordinates (lat, lon).', 'error');
    return;
  }
  const coords = parseCoordinates(query);
  if (coords) {
    clearSearchResults();
    pinSearchResult({ name: null, latitude: coords.lat, longitude: coords.lon }, 14);
    setStatus(
      'Pinned ' + fmtCoord(coords.lat) + ', ' + fmtCoord(coords.lon) +
        '. Name it and press Add location.',
      'info'
    );
    return;
  }
  runBusy(function () {
    setStatus('Searching...', 'info');
    return call('search_places', query).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      renderSearchResults(result.data);
      setStatus(
        result.data.length
          ? result.data.length + ' result(s). Pick one to pin it.'
          : 'No places found. Try another name or paste lat, lon.',
        'info'
      );
    });
  });
}

// Results are offered as a dropdown: one control line instead of up to
// five stacked buttons. The first result is selected and pinned as soon
// as the dropdown fills, so the dropdown always mirrors the current pin;
// picking another entry repins the map.
function renderSearchResults(results) {
  const list = byId('search-results');
  list.textContent = '';
  state.searchResults = results.slice(0, 5);
  if (!state.searchResults.length) {
    list.classList.add('hidden');
    return;
  }
  state.searchResults.forEach(function (result, index) {
    const option = document.createElement('option');
    option.value = String(index);
    option.textContent = result.name;
    list.appendChild(option);
  });
  list.classList.remove('hidden');
  pinSearchResult(state.searchResults[0], 14);
}

function onSearchResultPick() {
  const result = state.searchResults[Number(byId('search-results').value)];
  if (result) pinSearchResult(result, 14);
}

function clearSearchResults() {
  const list = byId('search-results');
  list.textContent = '';
  state.searchResults = [];
  list.classList.add('hidden');
}

// The search pin on the map: a dashed accent ring, visually distinct
// from the solid markers of saved locations.

function drawSearchMarker(result) {
  if (searchMarker) map.removeLayer(searchMarker);
  searchMarker = L.circleMarker([result.latitude, result.longitude], {
    radius: 9,
    className: 'map-marker search-pin',
  }).addTo(map);
}

// Drop the search pin on the map and reveal the add row. A zoom of 14
// pans/zooms to the pin (search results, pasted coordinates); a map click
// passes null because the point is already under the cursor.

function pinSearchResult(result, zoom) {
  cancelDeviceFollow();
  state.searchPin = result;
  drawSearchMarker(result);
  if (zoom != null) map.setView([result.latitude, result.longitude], zoom);
  // A named result prefills the name; a raw pin keeps the field's value.
  // The name field is never auto-cleared: the next pin is often a nearby
  // variant of the same place.
  if (result.name) byId('name').value = result.name;
  byId('add-form').classList.remove('hidden');
  updateActionState();
}

function clearSearchPin() {
  if (searchMarker) {
    map.removeLayer(searchMarker);
    searchMarker = null;
  }
  state.searchPin = null;
  byId('add-form').classList.add('hidden');
  clearSearchResults();
  byId('search-input').value = '';
  updateActionState();
}

// Go to sends the point the search panel currently represents to the
// device without saving it: the pinned point (map click or picked search
// result), or the coordinate text typed in the field.
function goTo() {
  const device = selectedDevice();
  if (!device) {
    setStatus('Select a device first.', 'error');
    return;
  }
  let target = state.searchPin;
  if (!target) {
    const parsed = parseCoordinates(byId('search-input').value);
    if (parsed) target = {latitude: parsed.lat, longitude: parsed.lon};
  }
  if (!target) {
    setStatus(
      'Click the map, search a place, or paste coordinates first.',
      'error'
    );
    return;
  }
  runBusy(function () {
    setStatus('Sending point to ' + device.name + '...', 'info');
    return call(
      'set_coordinates', device.udid,
      String(target.latitude), String(target.longitude)
    ).then(function (result) {
      syncStoppedMovementSimulation();
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      // A transient point belongs to no saved location, so the table's
      // current highlight must not mark any row.
      state.lastAppliedId = null;
      renderLocations();
      setStatus(
        'Sent ' + fmtCoord(target.latitude) + ', ' +
        fmtCoord(target.longitude) + ' to ' + device.name + '.',
        'success'
      );
      setMapView([target.latitude, target.longitude], DEVICE_ZOOM);
      return refreshDevicePosition();
    });
  });
}

function addLocation(event) {
  event.preventDefault();
  const pin = state.searchPin;
  if (!pin) return;
  const name = byId('name').value.trim();
  const validation = validateAdd(name, pin.latitude, pin.longitude);
  if (validation) {
    setStatus(validation, 'error');
    return;
  }
  runBusy(function () {
    setStatus('Saving ' + name + '...', 'info');
    return call(
      'add_location', name, String(pin.latitude), String(pin.longitude)
    ).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      clearSearchPin();
      setStatus('Saved "' + name + '".', 'success');
      return reloadLocations();
    });
  });
}

// Same rules as the backend store validation, checked before the call.

function validateAdd(name, lat, lon) {
  if (!name) return 'Enter a name.';
  if (!isFinite(lat) || lat < -90 || lat > 90) {
    return 'Latitude must be a number between -90 and 90.';
  }
  if (!isFinite(lon) || lon < -180 || lon > 180) {
    return 'Longitude must be a number between -180 and 180.';
  }
  return '';
}

function removeLocation(location) {
  closeRowMenu();
  runBusy(function () {
    setStatus('Removing "' + location.name + '"...', 'info');
    return call('remove_location', location.id).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      setStatus('Removed "' + location.name + '".', 'success');
      return reloadLocations();
    });
  });
}

function applyLocation(location) {
  const device = selectedDevice();
  if (!device) {
    setStatus('Select a device first.', 'error');
    return;
  }
  runBusy(function () {
    setStatus('Applying "' + location.name + '" to ' + device.name + '...', 'info');
    return call('set_location', device.udid, location.id).then(function (result) {
      syncStoppedMovementSimulation();
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      state.lastAppliedId = location.id;
      setStatus(
        'Applied "' + location.name + '" at ' +
        fmtCoord(location.latitude) + ', ' +
        fmtCoord(location.longitude) + ' to ' + device.name + '.',
        'success'
      );
      setMapView([location.latitude, location.longitude], DEVICE_ZOOM);
      return reloadLocations().then(refreshDevicePosition);
    });
  });
}

// The footer button turns the device's live position into a named pin,
// ready to be typed over and saved as a location.

function saveDevicePosition() {
  if (!state.devicePosition) {
    setStatus('Set a location on the device first.', 'error');
    return;
  }
  pinSearchResult({
    name: 'Device position',
    latitude: state.devicePosition.latitude,
    longitude: state.devicePosition.longitude,
  }, DEVICE_ZOOM);
}

function clearSimulatedLocation() {
  const device = selectedDevice();
  if (!device) {
    setStatus('Select a device first.', 'error');
    return;
  }
  runBusy(function () {
    setStatus('Clearing simulated location on ' + device.name + '...', 'info');
    return call('clear_location', device.udid).then(function (result) {
      syncStoppedMovementSimulation();
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      state.lastAppliedId = null;
      clearDeviceTrail();
      clearPlannedRoute();
      setStatus('Cleared simulated location on ' + device.name + '.', 'success');
      return reloadLocations().then(refreshDevicePosition);
    });
  });
}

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
  markerLayer = L.layerGroup().addTo(map);
  // Route waypoints get their own layer: a store reload clears the
  // saved-location markers, and must not touch the running route.
  waypointLayer = L.layerGroup().addTo(map);
  map.setView([0, 0], 2);
  map.on('click', onMapClick);
  map.on('dragstart', cancelDeviceFollow);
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
  marker.bindPopup(markerPopup(location));
  return marker;
}

function markerPopup(location) {
  const popup = document.createElement('div');
  const name = document.createElement('strong');
  name.textContent = location.name;
  const coords = document.createElement('div');
  coords.textContent = fmtCoord(location.latitude) + ', ' +
    fmtCoord(location.longitude);
  popup.appendChild(name);
  popup.appendChild(coords);
  return popup;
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

function fitToMarkers() {
  if (isMapCollapsed()) {
    pendingMapRefit = fitToMarkers;
    return;
  }
  const bounds = L.latLngBounds(state.mapLocations.map(function (l) {
    return [l.latitude, l.longitude];
  }));
  // maxZoom keeps a single location from zooming in to street level.
  map.fitBounds(bounds, { padding: [30, 30], maxZoom: 12 });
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

// A map click pins that point the way a pasted coordinate search does:
// the add row appears with the coordinate ready to be named. The pin
// itself marks the point, so no transient popup is needed.

function onMapClick(event) {
  const lat = Number(event.latlng.lat.toFixed(5));
  const lon = Number(event.latlng.lng.toFixed(5));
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

// --- device marker and trail -----------------------------------------

// The "iPhone" marker: the position the app last set on the device
// (backend device_position). Visually distinct from the hollow dots of
// saved locations: a solid accent dot with a contrasting ring. While a
// movement simulation runs it pulses, and a dashed trail shows where
// the run went; the trail stays visible after a stop.

function setDevicePosition(position) {
  state.devicePosition = position;
  renderDeviceMarker();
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

function renderWaypointMarkers() {
  if (!waypointLayer) return;
  waypointLayer.clearLayers();
  state.runWaypoints.forEach(function (point, index) {
    waypointLayer.addLayer(L.marker([point.latitude, point.longitude], {
      icon: L.divIcon({
        className: 'map-marker waypoint',
        html: String(index + 1),
        iconSize: [18, 18],
        iconAnchor: [9, 9],
      }),
    }));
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

// --- movement simulation ---------------------------------------------

// The player lives in the backend; the frontend starts and stops it and
// polls the status once a second while a run is active. There is no
// start-from picker: the run always starts from the position the app
// last set, which only the backend knows.

// Route-based run: the pinned points become the waypoints the route
// visits in order; without any the simulation wanders freely.

function onDestinationToggle() {
  if (state.runWaypoints.length) {
    clearRunRoute();
    return;
  }
  if (!state.searchPin) {
    setStatus('Pin a point first (search or click the map).', 'error');
    return;
  }
  setRunWaypoints([pinnedPoint()]);
  if (!state.movementRunning) return;
  const dest = state.runDestination;
  runBusy(function () {
    return call(
      'set_movement_simulation_destination',
      String(dest.latitude),
      String(dest.longitude)
    ).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      updateMovementSimulationLine(result.data);
      updatePlannedRoute(result.data);
      setStatus('Destination updated for active run.', 'success');
    });
  });
}

// Append the pinned point to the route, so several pins become one
// multi-stop run.

function onAddWaypointClick() {
  if (!state.searchPin) {
    setStatus('Pin a point first (search or click the map).', 'error');
    return;
  }
  setRunWaypoints(state.runWaypoints.concat([pinnedPoint()]));
  pushRunWaypoints('Waypoint added to the route.', 'success');
}

// Drop the whole route; the run wanders again.

function clearRunRoute() {
  setRunWaypoints([]);
  pushRunWaypoints('Route cleared; continuing free roam.', 'info');
}

function setRunWaypoints(points) {
  state.runWaypoints = points.slice();
  renderRunRoute();
  updateActionState();
}

// Send the route to an active run, so the device follows it from here
// on instead of waiting for the next start.

function pushRunWaypoints(message, kind) {
  if (!state.movementRunning) return;
  runBusy(function () {
    return call('set_movement_simulation_waypoints', waypointPairs()).then(
      function (result) {
        if (!result.ok) {
          setStatus(result.error, 'error');
          return;
        }
        updateMovementSimulationLine(result.data);
        updatePlannedRoute(result.data);
        if (message) {
          setStatus(message, kind);
        }
      }
    );
  });
}

// Draw the route everywhere it shows: the panel hint and buttons, and
// the markers and preview line on the map.

function renderRunRoute() {
  const count = state.runWaypoints.length;
  byId('movement-dest').textContent = routeHint();
  byId('movement-dest-button').textContent = count
    ? 'Clear destination'
    : 'Use pinned point as destination';
  byId('movement-add-waypoint-button').classList.toggle('hidden', count === 0);
  byId('movement-clear-dest-button').classList.toggle('hidden', count === 0);
  renderWaypointMarkers();
}

function routeHint() {
  if (!state.runWaypoints.length) return 'No destination: free roam.';
  if (state.runWaypoints.length === 1) {
    const point = state.runWaypoints[0];
    return 'Destination: ' + fmtCoord(point.latitude) + ', ' +
      fmtCoord(point.longitude);
  }
  return 'Waypoints: ' + state.runWaypoints.map(function (point) {
    return fmtCoord(point.latitude) + ', ' + fmtCoord(point.longitude);
  }).join(' > ');
}

// The route as the backend and the map want it: [[lat, lon], ...].

function waypointPairs() {
  return state.runWaypoints.map(function (point) {
    return [point.latitude, point.longitude];
  });
}

function pinnedPoint() {
  return {
    latitude: state.searchPin.latitude,
    longitude: state.searchPin.longitude,
  };
}

function startMovementSimulation() {
  if (state.movementRunning && state.movementPaused) {
    toggleMovementSimulationPause();
    return;
  }
  const device = selectedDevice();
  if (!device) {
    setStatus('Select a device first.', 'error');
    return;
  }
  const speed = Number(byId('movement-speed').value);
  if (!isFinite(speed) || speed < 0.5 || speed > 40) {
    setStatus('Speed must be between 0.5 and 40 km/h.', 'error');
    return;
  }
  const route = state.runWaypoints;
  // A one-point route stays a plain destination; a multi-point route
  // travels as a list of waypoints.
  const dest = route.length === 1 ? route[0] : null;
  const loop = Boolean(byId('movement-loop') && byId('movement-loop').checked);
  const natural = Boolean(
    byId('movement-natural') && byId('movement-natural').checked
  );
  const drift = Boolean(
    byId('movement-drift') && byId('movement-drift').checked
  );
  runBusy(function () {
    setStatus('Starting movement simulation on ' + device.name + '...', 'info');
    return call(
      'start_movement_simulation', device.udid, String(speed),
      dest ? String(dest.latitude) : null,
      dest ? String(dest.longitude) : null,
      loop, natural, drift, state.gpxPoints,
      route.length > 1 ? waypointPairs() : null
    ).then(function (result) {
      if (!result.ok) {
        // Includes "no location set on the device": the simulation can
        // only start from a position the app set itself.
        setStatus(result.error, 'error');
        return;
      }
      state.movementRunning = Boolean(result.data.running);
      state.movementPaused = false;
      byId('movement-pause-button').textContent = 'Pause';
      if (state.movementRunning && result.data.current) {
        beginDeviceTrail(result.data.current);
        setMapView([result.data.current.lat, result.data.current.lon],
          DEVICE_ZOOM);
        followDevice = true;
      }
      updateMovementSimulationLine(result.data);
      updatePlannedRoute(result.data);
      updateActionState();
      if (result.data.error) {
        setStatus('Movement simulation failed: ' + result.data.error, 'error');
      } else {
        setStatus('Movement simulation started on ' + device.name + '.', 'success');
      }
    });
  });
}

function stopMovementSimulation() {
  runBusy(function () {
    setStatus('Stopping movement simulation...', 'info');
    return call('stop_movement_simulation').then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      state.movementRunning = false;
      state.movementPaused = false;
      byId('movement-pause-button').textContent = 'Pause';
      followDevice = false;
      trackDeviceOnStatus(result.data);
      updateMovementSimulationLine(result.data);
      clearPlannedRoute();
      setDevicePulse(false);
      updateActionState();
      setStatus('Movement simulation stopped.', 'success');
    });
  });
}

// Pause and resume freeze the run in place: the backend keeps the
// elapsed time and distance, the frontend only flips the label.

function toggleMovementSimulationPause() {
  const method = state.movementPaused ? 'resume_movement_simulation' : 'pause_movement_simulation';
  runBusy(function () {
    return call(method).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      state.movementPaused = Boolean(result.data.paused);
      byId('movement-pause-button').textContent =
        state.movementPaused ? 'Resume' : 'Pause';
      updateMovementSimulationLine(result.data);
      updateActionState();
      setStatus(
        state.movementPaused ? 'Movement simulation paused.'
          : 'Movement simulation resumed.',
        'success'
      );
    });
  });
}

// The speed field is live: the value is remembered for the next run and,
// while a run is active, pushed to the backend right away.

function onMovementSimulationSpeedChange() {
  const input = byId('movement-speed');
  savePrefs({ movementSpeed: input.value });
  if (!state.movementRunning) return;
  const speed = Number(input.value);
  if (!isFinite(speed) || speed < 0.5 || speed > 40) {
    setStatus('Speed must be between 0.5 and 40 km/h.', 'error');
    return;
  }
  runBusy(function () {
    return call('set_movement_simulation_speed', String(speed)).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      updateMovementSimulationLine(result.data);
      setStatus('Speed set to ' + speed + ' km/h.', 'success');
    });
  });
}

function onMovementSimulationLoopChange() {
  const checked = Boolean(byId('movement-loop').checked);
  savePrefs({ movementLoop: checked });
  if (!state.movementRunning) return;
  runBusy(function () {
    return call('set_movement_simulation_loop', checked).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      updateMovementSimulationLine(result.data);
      updatePlannedRoute(result.data);
    });
  });
}

function onMovementSimulationNaturalChange() {
  const checked = Boolean(byId('movement-natural').checked);
  savePrefs({ movementNatural: checked });
  if (!state.movementRunning) return;
  runBusy(function () {
    return call('set_movement_simulation_natural_motion', checked).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      updateMovementSimulationLine(result.data);
    });
  });
}

function onMovementSimulationDriftChange() {
  const checked = Boolean(byId('movement-drift').checked);
  savePrefs({ movementDrift: checked });
  if (!state.movementRunning) return;
  runBusy(function () {
    return call('set_movement_simulation_stationary_drift', checked).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      updateMovementSimulationLine(result.data);
      updatePlannedRoute(result.data);
    });
  });
}

// The routing URL is a plain OSRM-compatible base; an empty field
// keeps the previous server. The value persists across sessions.

function onRoutingUrlChange() {
  const input = byId('movement-routing-url');
  const url = input.value.trim();
  savePrefs({ routingUrl: url });
  if (!url) return;
  runBusy(function () {
    return call('set_routing_url', url).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      setStatus('Routing server set for future runs.', 'success');
    });
  });
}

function showGpxStatus(message) {
  const el = byId('movement-gpx-status');
  if (!el) return;
  el.textContent = message;
  el.classList.remove('hidden');
}

// Import reads the chosen file in the browser and hands the raw text to
// the backend parser; the points then drive the next run.

function onImportGpxClick() {
  byId('gpx-file-input').click();
}

function onGpxFileChosen() {
  const input = byId('gpx-file-input');
  const file = input.files && input.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = function () {
    runBusy(function () {
      return call('import_gpx', String(reader.result)).then(
        function (result) {
          if (!result.ok) {
            showGpxStatus('GPX import failed: ' + result.error);
            return;
          }
          state.gpxPoints = result.data.points;
          showGpxStatus('Imported ' + result.data.count +
            ' points; the next run follows this route.');
          previewGpxRoute(result.data.points);
          byId('movement-clear-gpx').classList.remove('hidden');
        }
      );
    });
  };
  reader.onerror = function () {
    showGpxStatus('GPX import failed: the file could not be read.');
  };
  reader.readAsText(file);
  // Clearing the field lets the same file be chosen again.
  input.value = '';
}

// Show the imported route on the map as soon as it lands, and offer to
// drop it again.

function previewGpxRoute(points) {
  updatePlannedRoute({ planned_path: points });
  if (!map || typeof map.fitBounds !== 'function' || isMapCollapsed()) return;
  map.fitBounds(L.latLngBounds(points), { padding: [30, 30] });
}

function clearGpxRoute() {
  state.gpxPoints = null;
  byId('movement-clear-gpx').classList.add('hidden');
  const status = byId('movement-gpx-status');
  status.textContent = '';
  status.classList.add('hidden');
  if (!state.movementRunning) {
    clearPlannedRoute();
    return;
  }
  runBusy(function () {
    return call('clear_movement_simulation_gpx').then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      updateMovementSimulationLine(result.data);
      updatePlannedRoute(result.data);
      setStatus('GPX route cleared; the run follows planned roads again.',
        'info');
    });
  });
}

// Export writes the trail collected so far; the backend offers a save
// dialog and returns the chosen path.

function onExportGpxClick() {
  if (deviceTrailPoints.length === 0) {
    setStatus('No trail to export yet.', 'error');
    return;
  }
  const points = deviceTrailPoints.map(function (point) {
    return [point[0], point[1]];
  });
  runBusy(function () {
    return call('export_gpx', points).then(function (result) {
      if (!result.ok) {
        showGpxStatus('GPX export failed: ' + result.error);
        return;
      }
      showGpxStatus('Trail saved: ' + result.data.path);
    });
  });
}

// Sync frontend state after Go or Clear stops an active run on the backend,
// without pulling the device marker or trail back to the stopped run's point.
function syncStoppedMovementSimulation() {
  cancelDeviceFollow();
  if (!state.movementRunning) return;
  state.movementRunning = false;
  state.movementPaused = false;
  byId('movement-pause-button').textContent = 'Pause';
  clearPlannedRoute();
  setDevicePulse(false);
  updateActionState();
  call('movement_simulation_status').then(function (statusResult) {
    if (statusResult.ok && !state.movementRunning) {
      updateMovementSimulationLine(statusResult.data);
    }
  });
}

function pollMovementSimulationStatus() {
  if (!state.movementRunning || state.busy) return;
  call('movement_simulation_status').then(function (result) {
    if (!result.ok) return;
    applyMovementSimulationStatus(result.data);
  });
}

// One status snapshot applied to the UI: the status line, the device
// marker and trail, the planned route, the follow-pan and the run-end
// cleanup. Shared by the polling fallback and the backend event push;
// While a run is active the backend reports the waypoints still ahead;
// the markers and the hint follow them, so reached points drop off as
// the run moves on.

function syncRunWaypoints(data) {
  if (!data || !Array.isArray(data.waypoints)) return;
  const remaining = data.waypoints.map(function (point) {
    return { latitude: point.lat, longitude: point.lon };
  });
  if (sameRoute(remaining, state.runWaypoints)) return;
  setRunWaypoints(remaining);
}

function sameRoute(a, b) {
  if (a.length !== b.length) return false;
  return a.every(function (point, index) {
    return point.latitude === b[index].latitude &&
      point.longitude === b[index].longitude;
  });
}

// Status events are ignored while a run is not active or a backend call
// is in flight, so a late event cannot fight the call that caused it.
function applyMovementSimulationStatus(data) {
  if (!data || !state.movementRunning || state.busy) return;
  updateMovementSimulationLine(data);
  trackDeviceOnStatus(data);
  updatePlannedRoute(data);
  syncRunWaypoints(data);
  if (followDevice && data.current) {
    map.panTo([data.current.lat, data.current.lon]);
  }
  if (!data.running) {
    state.movementRunning = false;
    state.movementPaused = false;
    byId('movement-pause-button').textContent = 'Pause';
    clearPlannedRoute();
    followDevice = false;
    setDevicePulse(false);
    updateActionState();
    if (data.error) {
      setStatus('Movement simulation stopped: ' + data.error, 'error');
    } else {
      setStatus('Movement simulation ended.', 'info');
    }
  }
}

// Backend event push: pywebview evaluates this in the page when the
// backend has something to report. Without a push (no window attached)
// the polling intervals keep the UI current instead.
window.__onBackendEvent = function (name, payload) {
  if (name === 'movement_status') {
    applyMovementSimulationStatus(payload);
  } else if (name === 'locations_changed') {
    if (!state.busy && state.editingId === null && rowMenu === null) {
      reloadLocations();
    }
  }
};

function updateMovementSimulationLine(data) {
  const el = byId('movement-status');
  if (!data || !data.current) {
    el.classList.add('hidden');
    return;
  }
  const line = (data.distance_m / 1000).toFixed(2) + ' km, ' +
    fmtElapsed(data.elapsed_s);
  const mode = data.following_roads ? 'following roads' : 'free movement';
  // The error text stays in the log panel: raw devicectl failures are
  // too long and too technical to read on this line.
  el.textContent = data.running
    ? (data.paused ? 'Paused (' : 'Running (') + mode + ') - ' + line
    : 'Stopped at ' + line;
  el.classList.toggle('running', Boolean(data.running));
  el.classList.remove('hidden');
}

// The header logo opens the full log in a second window; the main log
// panel only keeps the last few lines.
function openLogWindow() {
  return call('open_log_window').then(function (result) {
    if (!result.ok) setStatus(result.error, 'error');
  });
}

function fmtElapsed(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return String(minutes).padStart(2, '0') + ':' + String(rest).padStart(2, '0');
}

// --- live clocks ------------------------------------------------------

// Each row carries the UTC offset from the last list load; the offset is
// refreshed only then, so a DST transition mid-session can leave a ticked
// clock off by an hour until the list reloads.

function tickClocks() {
  const rows = document.querySelectorAll('.location');
  rows.forEach(function (li) {
    const offset = li.dataset.offset;
    if (!offset) return;
    const shifted = new Date(Date.now() + Number(offset) * 60000);
    const clock = li.querySelector('.location-clock');
    if (clock) clock.textContent = localDateTime(shifted);
  });
}

// The shifted instant is UTC on the wire, so read it back in UTC: the
// location's offset is already baked into the value. Date without year.

function localDateTime(shifted) {
  const iso = shifted.toISOString();
  return iso.slice(5, 10) + ' ' + iso.slice(11, 16);
}

// --- external links --------------------------------------------------

// pywebview has no back button: an in-app navigation (the Leaflet
// attribution, any future link) would replace the app UI for good. So
// every click on an http(s) anchor is intercepted on the capture phase
// (winning over Leaflet's own handlers) and routed to the backend,
// which validates the scheme and opens the system browser.

function onExternalLinkClick(event) {
  const target = event.target;
  if (!target || !target.closest) return;
  const anchor = target.closest('a');
  if (!anchor || !anchor.getAttribute) return;
  const href = anchor.getAttribute('href') || '';
  if (!/^https?:/i.test(href)) return;
  event.preventDefault();
  call('open_external', href);
}

// --- wiring -----------------------------------------------------------

function onDeviceChange() {
  state.selectedUdid = byId('device-select').value || null;
  updateActionState();
  syncDeviceSelection();
}

// A device switch drops the session highlight: the table's "current"
// row only makes sense for the device it was set on. The new device's
// applied position is recovered by matching a saved location.

function syncDeviceSelection() {
  state.lastAppliedId = null;
  const device = selectedDevice();
  if (!device) {
    renderLocations();
    return Promise.resolve();
  }
  return call('device_position', device.udid).then(function (result) {
    if (result.ok && result.data) {
      const position = result.data;
      const pool = state.mapLocations.length ? state.mapLocations : state.locations;
      const match = pool.find(function (location) {
        return location.latitude === position.latitude &&
          location.longitude === position.longitude;
      });
      state.lastAppliedId = match ? match.id : null;
    }
    renderLocations();
    return refreshDevicePosition();
  });
}

function onAnyClick(event) {
  const target = event.target;
  if (!target || !target.closest) return;
  if (!target.closest('button.remove')) {
    disarmAll();
  }
  if (rowMenu && !target.closest('.row-menu') &&
      !target.closest('.row-menu-button')) {
    closeRowMenu();
  }
  // Any button outside the editing row cancels the edit; the menu and
  // its own trigger are exempt so opening a menu still works.
  if (state.editingId && target.closest('button') &&
      !target.closest('tr.editing') &&
      !target.closest('.row-menu') &&
      !target.closest('.row-menu-button')) {
    cancelEdit();
  }
}

// Restore the persisted view preferences: sort, map state, tile layer
// and the last simulation speed.

function applyPrefs() {
  const prefs = loadPrefs();
  if (prefs.sortKey && ['name', 'latitude', 'longitude', 'timezone', 'local_time']
      .indexOf(prefs.sortKey) !== -1) {
    state.sortKey = prefs.sortKey;
    state.sortAscending = prefs.sortAscending !== false;
  }
  const pageSize = Number(prefs.pageSize);
  if (PAGE_SIZES.indexOf(pageSize) !== -1) {
    state.pageSize = pageSize;
    const sizeSelect = byId('page-size');
    if (sizeSelect) sizeSelect.value = String(pageSize);
  }
  const speed = Number(prefs.movementSpeed);
  if (isFinite(speed) && speed >= 0.5 && speed <= 40) {
    byId('movement-speed').value = String(speed);
  }
  const loopEl = byId('movement-loop');
  if (loopEl) loopEl.checked = prefs.movementLoop === true;
  const natural = byId('movement-natural');
  if (natural) natural.checked = prefs.movementNatural === true;
  const drift = byId('movement-drift');
  if (drift) drift.checked = prefs.movementDrift === true;
  const routingUrl = byId('movement-routing-url');
  if (routingUrl && typeof prefs.routingUrl === 'string') {
    routingUrl.value = prefs.routingUrl;
  }
  if (prefs.mapCollapsed === true) {
    const panel = byId('map-panel');
    if (panel) panel.classList.add('collapsed');
    const button = byId('map-toggle');
    button.textContent = 'Show map';
    button.setAttribute('aria-expanded', 'false');
  }
}

function init() {
  initMap();
  applyPrefs();
  byId('open-log').addEventListener('click', openLogWindow);
  byId('map-toggle').addEventListener('click', toggleMap);
  window.addEventListener('resize', function () {
    map.invalidateSize();
  });
  byId('refresh-devices').addEventListener('click', refreshDevices);
  byId('device-select').addEventListener('change', onDeviceChange);
  byId('search-form').addEventListener('submit', onSearchSubmit);
  byId('search-results').addEventListener('change', onSearchResultPick);
  byId('go-to-button').addEventListener('click', goTo);
  byId('add-form').addEventListener('submit', addLocation);
  byId('clear-location').addEventListener('click', clearSimulatedLocation);
  byId('save-position').addEventListener('click', saveDevicePosition);
  byId('location-filter').addEventListener('input', onLocationFilterInput);
  byId('import-locations').addEventListener('click', onImportLocationsClick);
  byId('locations-file-input').addEventListener('change', onLocationsFileChosen);
  byId('export-locations').addEventListener('click', onExportLocationsClick);
  byId('page-prev').addEventListener('click', onPagePrevClick);
  byId('page-next').addEventListener('click', onPageNextClick);
  byId('page-size').addEventListener('change', onPageSizeChange);
  byId('search-input').addEventListener('input', updateActionState);
  byId('movement-dest-button').addEventListener('click', onDestinationToggle);
  byId('movement-add-waypoint-button').addEventListener('click',
    onAddWaypointClick);
  byId('movement-clear-dest-button').addEventListener('click', clearRunRoute);
  byId('movement-clear-gpx').addEventListener('click', clearGpxRoute);
  byId('movement-start-button').addEventListener('click', startMovementSimulation);
  byId('movement-pause-button').addEventListener('click', toggleMovementSimulationPause);
  byId('movement-speed').addEventListener('change', onMovementSimulationSpeedChange);
  byId('movement-stop-button').addEventListener('click', stopMovementSimulation);
  byId('movement-loop').addEventListener('change', onMovementSimulationLoopChange);
  byId('movement-natural').addEventListener('change', onMovementSimulationNaturalChange);
  byId('movement-drift').addEventListener('change', onMovementSimulationDriftChange);
  byId('movement-routing-url').addEventListener('change', onRoutingUrlChange);
  byId('movement-import-gpx').addEventListener('click', onImportGpxClick);
  byId('gpx-file-input').addEventListener('change', onGpxFileChosen);
  byId('movement-export-gpx').addEventListener('click', onExportGpxClick);
  document.querySelectorAll('.sort-header').forEach(function (btn) {
    btn.dataset.label = btn.textContent;
    btn.addEventListener('click', function () {
      toggleSort(btn.dataset.sort);
    });
  });
  document.addEventListener('click', onAnyClick);
  document.addEventListener('click', onExternalLinkClick, true);
  const scroller = document.querySelector('.table-scroll');
  if (scroller) scroller.addEventListener('scroll', closeRowMenu);
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') {
      closeRowMenu();
      cancelEdit();
    }
  });
  updateActionState();
  setInterval(tickClocks, 1000);
  movementPollTimer = setInterval(pollMovementSimulationStatus, 1000);
  storeWatchTimer = setInterval(watchStoreChanges, 2000);
  checkEnvironment();
  // The locations load does not wait for the device scan: the scan can
  // block for seconds in the live-connection probe, and the table and
  // map should be usable right away. refreshDevicePosition still needs
  // the scan's selected device, so it stays chained after it.
  reloadLocations();
  scanDevices().then(refreshDevicePosition);
}

// Picks up edits made outside the app (the file was changed by hand or by
// another process). The token is a file mtime+size, so a check is cheap.

let storeToken = null;

function syncStoreToken() {
  if (!window.pywebview || !window.pywebview.api ||
      typeof window.pywebview.api.store_change_token !== 'function') {
    return;
  }
  call('store_change_token').then(function (result) {
    if (result.ok) storeToken = result.data;
  });
}

function watchStoreChanges() {
  if (state.busy || state.editingId !== null || rowMenu !== null) return;
  call('store_change_token').then(function (result) {
    if (!result.ok || state.busy || state.editingId !== null ||
        rowMenu !== null) {
      return;
    }
    if (storeToken !== null && result.data !== storeToken) {
      reloadLocations();
    }
    storeToken = result.data;
  });
}

if (window.pywebview && window.pywebview.api) {
  init();
} else {
  // pywebview 6 dispatches 'pywebviewready' once the api bridge is injected.
  window.addEventListener('pywebviewready', init);
}
