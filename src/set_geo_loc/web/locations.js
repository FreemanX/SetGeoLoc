'use strict';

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
    reloadLocations({ refreshMap: false });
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

  // Turn the saved location into a route without pinning it first:
  // destination replaces the route, waypoint appends to it.
  const destItem = document.createElement('button');
  destItem.type = 'button';
  destItem.textContent = 'Set as destination';
  destItem.addEventListener('click', function () {
    closeRowMenu();
    setDestinationPoint(location, location.name);
  });
  menu.appendChild(destItem);

  const waypointItem = document.createElement('button');
  waypointItem.type = 'button';
  waypointItem.textContent = 'Add as waypoint';
  waypointItem.addEventListener('click', function () {
    closeRowMenu();
    addWaypointPoint(location, location.name);
  });
  menu.appendChild(waypointItem);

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

// True once list_locations has supplied the full pin set, so view-only
// reloads (sort, filter, paging) can skip the redundant fetch.
let mapLocationsLoaded = false;

function reloadLocations(options) {
  const refreshMap = !options || options.refreshMap !== false;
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
      if (refreshMap || !mapLocationsLoaded) {
        return refreshMapLocations().then(function () {
          finishLocationReload(true);
        });
      }
      finishLocationReload(false);
    });
  }
  return call('list_locations').then(function (result) {
    if (!result.ok) {
      setStatus('Could not load locations: ' + result.error, 'error');
      return;
    }
    state.locations = result.data;
    state.mapLocations = result.data;
    mapLocationsLoaded = true;
    state.totalLocations = result.data.length;
    state.totalPages = 1;
    state.page = 1;
    finishLocationReload(true);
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
    if (result.ok) mapLocationsLoaded = true;
  });
}

function finishLocationReload(shouldRenderMarkers) {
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
  if (shouldRenderMarkers !== false) renderMarkers();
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
    reloadLocations({ refreshMap: false });
  } else {
    renderLocations();
  }
}

function onPagePrevClick() {
  if (state.page > 1) {
    state.page -= 1;
    scrollTableOnReload = true;
    reloadLocations({ refreshMap: false });
  }
}

function onPageNextClick() {
  if (state.page < state.totalPages) {
    state.page += 1;
    scrollTableOnReload = true;
    reloadLocations({ refreshMap: false });
  }
}

function onPageSizeChange() {
  state.pageSize = Number(byId('page-size').value);
  state.page = 1;
  scrollTableOnReload = true;
  savePrefs({ pageSize: state.pageSize });
  reloadLocations({ refreshMap: false });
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
