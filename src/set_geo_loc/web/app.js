'use strict';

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

// The apply-to-all toggle is a plain preference: it changes where the
// next apply or Go sends its point, nothing more.
function onApplyAllDevicesChange() {
  state.applyAllDevices = Boolean(byId('apply-all-devices').checked);
  savePrefs({ applyAllDevices: state.applyAllDevices });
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
  // The row menu's Remove and the saved-routes Delete arm on the first
  // click; a click anywhere else disarms them.
  if (!target.closest('button.remove') &&
      !target.closest('#saved-route-delete')) {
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
  if (isFinite(speed) && speed >= 0.5 && speed <= 160) {
    byId('movement-speed').value = String(speed);
  }
  const stepEl = byId('movement-step-seconds');
  const step = Number(prefs.movementStepSeconds);
  if (stepEl && isFinite(step) && step >= 1 && step <= 10) {
    stepEl.value = String(step);
  }
  const profileEl = byId('movement-routing-profile');
  if (profileEl &&
      ['driving', 'foot', 'bike', 'custom'].indexOf(prefs.routingProfile) !== -1) {
    profileEl.value = prefs.routingProfile;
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
  // An out-of-range or unreadable height is ignored: the CSS default
  // stands rather than snapping the map to a bound.
  const mapHeight = Number(prefs.mapHeightPct);
  if (isFinite(mapHeight) && mapHeight >= MAP_HEIGHT_MIN_PCT &&
      mapHeight <= MAP_HEIGHT_MAX_PCT) {
    applyMapHeightPct(mapHeight);
  }
  state.favoritesFirst = prefs.favoritesFirst === true;
  state.applyAllDevices = prefs.applyAllDevices === true;
  const applyBox = byId('apply-all-devices');
  if (applyBox) applyBox.checked = state.applyAllDevices;
  const favFirstToggle = document.querySelector
    ? document.querySelector('[data-action="favorites-first"]') : null;
  if (favFirstToggle && 'checked' in favFirstToggle) {
    favFirstToggle.checked = state.favoritesFirst;
  }
  renderTagFilterBar();
}

function init() {
  initMap();
  applyPrefs();
  initMapSplitter();
  initFileDrop();
  byId('open-log').addEventListener('click', openLogWindow);
  byId('map-toggle').addEventListener('click', toggleMap);
  window.addEventListener('resize', function () {
    map.invalidateSize();
  });
  byId('refresh-devices').addEventListener('click', refreshDevices);
  byId('device-select').addEventListener('change', onDeviceChange);
  byId('apply-all-devices').addEventListener('change', onApplyAllDevicesChange);
  byId('search-form').addEventListener('submit', onSearchSubmit);
  byId('search-results').addEventListener('change', onSearchResultPick);
  byId('go-to-button').addEventListener('click', goTo);
  byId('add-form').addEventListener('submit', addLocation);
  byId('clear-location').addEventListener('click', clearSimulatedLocation);
  byId('save-position').addEventListener('click', saveDevicePosition);
  byId('location-filter').addEventListener('input', onLocationFilterInput);
  byId('filter-clear').addEventListener('click', onFilterClearClick);
  byId('tag-filter-bar').addEventListener('click', onTagFilterBarClick);
  if (byId('fav-filter-controls')) {
    byId('fav-filter-controls').addEventListener('click', onTagFilterBarClick);
  }
  byId('history-go').addEventListener('click', onHistoryGoClick);
  byId('clear-history').addEventListener('click', onClearHistoryClick);
  byId('import-locations').addEventListener('click', onImportLocationsClick);
  byId('locations-file-input').addEventListener('change', onLocationsFileChosen);
  byId('export-locations').addEventListener('click', onExportLocationsClick);
  byId('page-prev').addEventListener('click', onPagePrevClick);
  byId('page-next').addEventListener('click', onPageNextClick);
  byId('page-size').addEventListener('change', onPageSizeChange);
  byId('search-input').addEventListener('input', onSearchInput);
  byId('search-clear').addEventListener('click', onSearchClearClick);
  byId('movement-dest-button').addEventListener('click', onDestinationToggle);
  byId('movement-add-waypoint-button').addEventListener('click',
    onAddWaypointClick);
  byId('movement-clear-dest-button').addEventListener('click', clearRunRoute);
  byId('movement-reverse-route').addEventListener('click',
    onReverseRouteClick);
  byId('movement-save-route').addEventListener('click', onSaveRouteClick);
  byId('route-name-form').addEventListener('submit', onRouteNameSubmit);
  byId('route-name-cancel').addEventListener('click', cancelRouteForm);
  byId('saved-route-select').addEventListener('change', updateActionState);
  byId('saved-route-load').addEventListener('click', onLoadRouteClick);
  byId('saved-route-rename').addEventListener('click', onRenameRouteClick);
  byId('saved-route-delete').addEventListener('click', onDeleteRouteClick);
  byId('movement-clear-gpx').addEventListener('click', clearGpxRoute);
  byId('movement-start-button').addEventListener('click', startMovementSimulation);
  byId('movement-pause-button').addEventListener('click', toggleMovementSimulationPause);
  byId('movement-speed').addEventListener('change', onMovementSimulationSpeedChange);
  byId('movement-step-seconds').addEventListener('change', onMovementSimulationStepChange);
  byId('movement-routing-profile').addEventListener('change', onRoutingProfileChange);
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
  document.addEventListener('keydown', onKeyDown);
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
  reloadTags();
  reloadHistory();
  reloadRoutes();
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
      reloadRoutes();
    }
    storeToken = result.data;
  });
}

// --- keyboard shortcuts ------------------------------------------------

// A shortcut must never steal a keystroke from a field: typing a space
// in the filter is not a request to pause the run. Buttons count as
// typing targets because Space activates the focused button.

function isTypingTarget(target) {
  if (!target) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName ? String(target.tagName).toUpperCase() : '';
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' ||
    tag === 'BUTTON';
}

function focusAndSelect(id) {
  const el = byId(id);
  if (!el || typeof el.focus !== 'function') return;
  el.focus();
  if (typeof el.select === 'function') el.select();
}

function onKeyDown(event) {
  if (event.key === 'Escape') {
    closeRowMenu();
    cancelEdit();
    cancelRouteForm();
    return;
  }
  const modifier = event.metaKey || event.ctrlKey;
  const key = event.key ? String(event.key).toLowerCase() : '';
  if (modifier && key === 'f') {
    event.preventDefault();
    focusAndSelect('location-filter');
    return;
  }
  if (modifier && key === 'k') {
    event.preventDefault();
    focusAndSelect('search-input');
    return;
  }
  if ((event.key === ' ' || event.code === 'Space') &&
      !event.metaKey && !event.ctrlKey && !event.altKey &&
      !isTypingTarget(event.target) && state.movementRunning) {
    event.preventDefault();
    toggleMovementSimulationPause();
  }
}

// --- drag-and-drop file import -----------------------------------------

// A dropped file imports like the Import buttons do: a .gpx route goes
// to the movement panel's GPX import, a .json file to the saved
// locations import. Anything else is reported in the log.

function handleDroppedFile(file) {
  if (!file || !file.name) return;
  const name = String(file.name).toLowerCase();
  if (name.endsWith('.gpx')) {
    if (state.busy) {
      setStatus('Wait for the current operation to finish.', 'error');
      return;
    }
    const reader = new FileReader();
    reader.onload = function () {
      importGpxText(String(reader.result), file.name);
    };
    reader.onerror = function () {
      showGpxStatus('GPX import failed: the file could not be read.');
    };
    reader.readAsText(file);
    return;
  }
  if (name.endsWith('.json')) {
    if (state.busy) {
      setStatus('Wait for the current operation to finish.', 'error');
      return;
    }
    const reader = new FileReader();
    reader.onload = function () {
      importLocationsText(String(reader.result));
    };
    reader.onerror = function () {
      setStatus('Import failed: the file could not be read.', 'error');
    };
    reader.readAsText(file);
    return;
  }
  setStatus('Unsupported file. Drop a .gpx route or .json locations file.',
    'error');
}

// Only a drag that carries files is treated as an import: text or
// element drags inside the app must not raise the overlay. The depth
// counter survives the dragenter/dragleave pairs that fire as the
// pointer crosses child elements.

function isFileDrag(event) {
  const types = event && event.dataTransfer && event.dataTransfer.types;
  if (!types) return false;
  if (typeof types.indexOf === 'function') return types.indexOf('Files') !== -1;
  if (typeof types.contains === 'function') return types.contains('Files');
  return false;
}

function setDropOverlayVisible(visible) {
  const overlay = byId('drop-overlay');
  if (!overlay) return;
  overlay.classList.toggle('hidden', !visible);
  overlay.setAttribute('aria-hidden', visible ? 'false' : 'true');
}

function initFileDrop() {
  let dragDepth = 0;

  document.addEventListener('dragenter', function (event) {
    if (!isFileDrag(event)) return;
    event.preventDefault();
    dragDepth += 1;
    setDropOverlayVisible(true);
  });

  document.addEventListener('dragover', function (event) {
    if (!isFileDrag(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
  });

  document.addEventListener('dragleave', function (event) {
    if (!isFileDrag(event)) return;
    event.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) setDropOverlayVisible(false);
  });

  document.addEventListener('drop', function (event) {
    if (!isFileDrag(event)) return;
    event.preventDefault();
    dragDepth = 0;
    setDropOverlayVisible(false);
    const files = event.dataTransfer && event.dataTransfer.files;
    if (files && files.length) handleDroppedFile(files[0]);
  });
}

if (window.pywebview && window.pywebview.api) {
  init();
} else {
  // pywebview 6 dispatches 'pywebviewready' once the api bridge is injected.
  window.addEventListener('pywebviewready', init);
}
