'use strict';

// --- locations --------------------------------------------------------

function renderLocations() {
  const table = byId('location-table');
  table.textContent = '';
  const visible = queryLocationsAvailable() ? state.locations : visibleLocations();
  const empty = byId('no-locations');
  empty.classList.toggle('hidden', visible.length > 0);
  if (!visible.length) {
    const filtering = Boolean(
      state.filterText.trim() || state.activeTag || state.favoritesOnly
    );
    empty.textContent = filtering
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
  let list = sortedLocations();
  if (state.activeTag) {
    const wanted = String(state.activeTag).toLowerCase();
    list = list.filter(function (location) {
      return (location.tags || []).some(function (tag) {
        return String(tag).toLowerCase() === wanted;
      });
    });
  }
  if (state.favoritesOnly) {
    list = list.filter(function (location) {
      return Boolean(location.favorite);
    });
  }
  if (filter) {
    list = list.filter(function (location) {
      return String(location.name || '').toLowerCase().indexOf(filter) !== -1 ||
        String(location.timezone || '').toLowerCase().indexOf(filter) !== -1 ||
        (location.tags || []).some(function (tag) {
          return String(tag).toLowerCase().indexOf(filter) !== -1;
        });
    });
  }
  return list;
}

// Sort is a view concern: the stored order never changes, and a chosen
// sort survives reloads because it lives in state.

function sortedLocations() {
  let list = state.locations;
  if (state.sortKey) {
    const key = state.sortKey;
    const field = key === 'local_time' ? 'utc_offset_minutes' : key;
    const direction = state.sortAscending ? 1 : -1;
    list = list.slice().sort(function (a, b) {
      const va = a[field];
      const vb = b[field];
      // Missing values sort last in both directions, matching SQLite.
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      return direction * compareBy(a, b, field);
    });
  }
  // Favorites float to the top of whatever order the sort produced;
  // the sort is stable, so ties keep their relative order.
  if (state.favoritesFirst) {
    list = list.slice().sort(function (a, b) {
      return (a.favorite ? 0 : 1) - (b.favorite ? 0 : 1);
    });
  }
  return list;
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
    fields.tags = editInput((location.tags || []).join(', '), 'tags');
    fields.tags.placeholder = 'Tags (comma-separated)';
    nameCell.appendChild(fields.tags);
  } else {
    const nameRow = document.createElement('div');
    nameRow.className = 'location-name-row';
    nameRow.appendChild(favoriteToggle(location));
    const nameLine = document.createElement('span');
    nameLine.className = 'location-name';
    nameLine.textContent = location.name;
    nameRow.appendChild(nameLine);
    nameCell.appendChild(nameRow);
    if (location.tags && location.tags.length) {
      nameCell.appendChild(tagPills(location.tags));
    }
  }
  tr.appendChild(nameCell);

  tr.appendChild(coordCell(location, 'latitude', fields));
  tr.appendChild(coordCell(location, 'longitude', fields));

  const tzCell = document.createElement('td');
  tzCell.className = 'tz';
  tzCell.textContent = location.timezone || 'unknown';
  const offset = fmtUtcOffset(location.utc_offset_minutes);
  if (offset) {
    const offsetSpan = document.createElement('span');
    offsetSpan.className = 'tz-offset';
    offsetSpan.textContent = offset;
    tzCell.appendChild(offsetSpan);
    tzCell.title = offset;
  }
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

// The star beside a name: filled and accent-colored when the location is
// a favorite, hollow otherwise. A click toggles it without opening the
// row (the row click ignores buttons).

function favoriteToggle(location) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'fav-toggle' + (location.favorite ? ' active' : '');
  button.textContent = location.favorite ? '★' : '☆';
  const label = location.favorite
    ? 'Remove from favorites' : 'Add to favorites';
  button.setAttribute('aria-label', label);
  button.title = label;
  button.addEventListener('click', function () {
    toggleFavorite(location);
  });
  return button;
}

// Compact tag badges under a name; each one filters the table by its tag.

function tagPills(tags) {
  const line = document.createElement('div');
  line.className = 'location-tags';
  tags.forEach(function (tag) {
    const pill = document.createElement('button');
    pill.type = 'button';
    pill.className = 'tag-pill' + (state.activeTag === tag ? ' active' : '');
    pill.dataset.tag = tag;
    pill.textContent = tag;
    pill.addEventListener('click', function () {
      toggleTag(tag);
    });
    line.appendChild(pill);
  });
  return line;
}

function toggleFavorite(location) {
  const nowFavorite = !location.favorite;
  runBusy(function () {
    return call('set_favorite', location.id, nowFavorite).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      setStatus(
        nowFavorite ? 'Added to favorites.' : 'Removed from favorites.',
        'success'
      );
      return reloadLocations();
    });
  });
}

// Clicking a tag pill or chip filters by that tag; clicking the active
// one clears the filter.

function toggleTag(tag) {
  state.activeTag = state.activeTag === tag ? '' : tag;
  state.page = 1;
  renderTagFilterBar();
  reloadLocations({ refreshMap: false });
}

// UTC offset for a stored location, e.g. 540 -> 'UTC+9', -300 -> 'UTC-5',
// 330 -> 'UTC+5:30', 0 -> 'UTC+0'. Null/unknown minutes return ''.

function fmtUtcOffset(minutes) {
  if (minutes == null) return '';
  const total = Number(minutes);
  if (!isFinite(total)) return '';
  const sign = total < 0 ? '-' : '+';
  const abs = Math.abs(Math.round(total));
  const hours = Math.floor(abs / 60);
  const mins = abs % 60;
  return 'UTC' + sign + hours +
    (mins ? ':' + String(mins).padStart(2, '0') : '');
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
  ['name', 'latitude', 'longitude', 'tags'].forEach(function (field) {
    if (!fields[field]) return;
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
  const tags = fields.tags ? fields.tags.value : null;
  runBusy(function () {
    setStatus('Saving "' + location.name + '"...', 'info');
    const request = fields.tags
      ? call('update_location', location.id, name, latitude, longitude, tags)
      : call('update_location', location.id, name, latitude, longitude);
    return request.then(function (result) {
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
  if (rowMenu.row && rowMenu.row.classList) {
    rowMenu.row.classList.remove('menu-open');
  }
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
  const row = anchor && anchor.closest ? anchor.closest('tr') : null;
  if (row && row.classList) row.classList.add('menu-open');
  menu.row = row;

  // Turn the saved location into a route without pinning it first:
  // destination replaces the route, waypoint appends to it. A location
  // the iPhone is already at needs no destination action.
  if (!isCurrentDeviceLocation(location)) {
    const destItem = document.createElement('button');
    destItem.type = 'button';
    destItem.textContent = 'Set as destination';
    destItem.addEventListener('click', function () {
      closeRowMenu();
      setDestinationPoint(location, location.name);
    });
    menu.appendChild(destItem);
  }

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

  // Copy the coordinates as a plain "lat, lon" pair for pasting elsewhere.
  const copyItem = document.createElement('button');
  copyItem.type = 'button';
  copyItem.textContent = 'Copy coordinates';
  copyItem.addEventListener('click', function () {
    const text = Number(location.latitude).toFixed(6) + ', ' +
      Number(location.longitude).toFixed(6);
    copyText(text);
    closeRowMenu();
    setStatus('Copied coordinates: ' + text, 'info');
  });
  menu.appendChild(copyItem);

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

// Copy text to the clipboard: the async Clipboard API when available,
// otherwise a hidden textarea plus the legacy execCommand fallback.

function copyText(text) {
  if (typeof navigator !== 'undefined' && navigator.clipboard &&
      typeof navigator.clipboard.writeText === 'function') {
    return navigator.clipboard.writeText(text);
  }
  if (!document.body) return Promise.resolve();
  const area = document.createElement('textarea');
  area.value = text;
  document.body.appendChild(area);
  if (area.select) area.select();
  if (document.execCommand) document.execCommand('copy');
  document.body.removeChild(area);
  return Promise.resolve();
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
      state.sortAscending, state.page, state.pageSize,
      state.activeTag, state.favoritesOnly, state.favoritesFirst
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
          reloadTags();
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
    reloadTags();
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
  renderTagFilterBar();
  tickClocks();
  syncStoreToken();
}

let scrollTableOnReload = false;

function scrollTableToTop() {
  const scroller = document.querySelector &&
    document.querySelector('.table-scroll');
  if (scroller) scroller.scrollTop = 0;
}

// The filter box is a server-side query now: typing pauses are debounced
// so a fast typist fires one query, not one per keystroke.

let FILTER_DEBOUNCE_MS = 180;
let filterDebounceTimer = null;

function applyLocationFilter() {
  state.filterText = byId('location-filter').value;
  state.page = 1;
  if (queryLocationsAvailable()) {
    reloadLocations({ refreshMap: false });
  } else {
    renderLocations();
  }
}

function onLocationFilterInput() {
  const input = byId('location-filter');
  const clear = byId('filter-clear');
  if (clear) clear.classList.toggle('hidden', input.value.length === 0);
  if (filterDebounceTimer !== null) {
    clearTimeout(filterDebounceTimer);
    filterDebounceTimer = null;
  }
  if (FILTER_DEBOUNCE_MS > 0) {
    filterDebounceTimer = setTimeout(function () {
      filterDebounceTimer = null;
      applyLocationFilter();
    }, FILTER_DEBOUNCE_MS);
  } else {
    applyLocationFilter();
  }
}

function onFilterClearClick() {
  const input = byId('location-filter');
  input.value = '';
  state.filterText = '';
  state.page = 1;
  const clear = byId('filter-clear');
  if (clear) clear.classList.add('hidden');
  if (filterDebounceTimer !== null) {
    clearTimeout(filterDebounceTimer);
    filterDebounceTimer = null;
  }
  reloadLocations({ refreshMap: false });
  if (input && input.focus) input.focus();
}

// --- tags and favorites filter bar ------------------------------------

// The favorite chips live in the toolbar beside the filter input when
// the page provides #fav-filter-controls; the tag chips stay in their
// own bar. A minimal stub (or an older page) hands out a detached node
// for ids it does not define, so the toolbar control is only used when
// the document really holds it; otherwise the favorite chips fall back
// into the tag bar, which then behaves exactly as before.

function favFilterControls() {
  const controls = byId('fav-filter-controls');
  return controls && controls.isConnected === true ? controls : null;
}

function favoriteFilterChip() {
  const chip = document.createElement('button');
  chip.type = 'button';
  chip.className = 'filter-chip' + (state.favoritesOnly ? ' active' : '');
  chip.dataset.filter = 'favorites';
  chip.textContent = '★ Favorites';
  chip.setAttribute('aria-pressed', state.favoritesOnly ? 'true' : 'false');
  return chip;
}

function pinFirstFilterChip() {
  const chip = document.createElement('button');
  chip.type = 'button';
  chip.className = 'filter-chip' + (state.favoritesFirst ? ' active' : '');
  chip.dataset.action = 'favorites-first';
  chip.textContent = 'Pin ★ first';
  chip.setAttribute('aria-pressed', state.favoritesFirst ? 'true' : 'false');
  return chip;
}

function tagFilterChip(tag) {
  const chip = document.createElement('button');
  chip.type = 'button';
  chip.className = 'filter-chip tag-chip' +
    (state.activeTag === tag ? ' active' : '');
  chip.dataset.tag = tag;
  chip.textContent = tag;
  chip.setAttribute('aria-pressed', state.activeTag === tag ? 'true' : 'false');
  return chip;
}

function renderTagFilterBar() {
  const bar = byId('tag-filter-bar');
  const favControls = favFilterControls();
  const hasLocations = state.totalLocations > 0 || state.locations.length > 0;
  const favActive = Boolean(state.favoritesOnly || state.favoritesFirst);

  if (favControls) {
    favControls.textContent = '';
    // The favorite controls stay reachable whenever there is something
    // to filter; with nothing saved and no favorite filter on, the
    // whole toolbar row collapses.
    if (hasLocations || favActive) {
      favControls.classList.remove('hidden');
      favControls.appendChild(favoriteFilterChip());
      favControls.appendChild(pinFirstFilterChip());
    } else {
      favControls.classList.add('hidden');
    }
  }

  if (!bar) return;
  bar.textContent = '';

  if (favControls) {
    // The tag bar now carries only tag chips, so it disappears
    // completely when no tags are in use and saves a full row.
    if (!state.allTags.length) {
      bar.classList.add('hidden');
      return;
    }
    bar.classList.remove('hidden');
  } else {
    // No toolbar host: favorites and tags share the tag bar, which
    // hides while the library is empty and no filter is active.
    const anyActive = favActive || Boolean(state.activeTag);
    if (!hasLocations && !state.allTags.length && !anyActive) {
      bar.classList.add('hidden');
      return;
    }
    bar.classList.remove('hidden');
    bar.appendChild(favoriteFilterChip());
    bar.appendChild(pinFirstFilterChip());
  }

  state.allTags.forEach(function (tag) {
    bar.appendChild(tagFilterChip(tag));
  });
}

function onTagFilterBarClick(event) {
  const chip = event.target && event.target.closest
    ? event.target.closest('button') : null;
  if (!chip || !chip.dataset) return;
  if (chip.dataset.filter === 'favorites') {
    state.favoritesOnly = !state.favoritesOnly;
    state.page = 1;
    renderTagFilterBar();
    reloadLocations({ refreshMap: false });
    return;
  }
  if (chip.dataset.action === 'favorites-first') {
    state.favoritesFirst = !state.favoritesFirst;
    state.page = 1;
    savePrefs({ favoritesFirst: state.favoritesFirst });
    renderTagFilterBar();
    reloadLocations({ refreshMap: false });
    return;
  }
  if (chip.dataset.tag) toggleTag(chip.dataset.tag);
}

// The distinct tags in use, refreshed after a mutating reload. A bridge
// without list_tags (minimal harness, older backend) is left alone.

function reloadTags() {
  if (!window.pywebview || !window.pywebview.api ||
      typeof window.pywebview.api.list_tags !== 'function') {
    return Promise.resolve();
  }
  return call('list_tags').then(function (result) {
    if (!result.ok) return;
    state.allTags = result.data || [];
    renderTagFilterBar();
  });
}

// --- recent applied history -------------------------------------------

function reloadHistory() {
  if (!window.pywebview || !window.pywebview.api ||
      typeof window.pywebview.api.list_history !== 'function') {
    return Promise.resolve();
  }
  return call('list_history').then(function (result) {
    if (!result.ok) return;
    state.history = result.data || [];
    renderHistory();
  });
}

function renderHistory() {
  const section = byId('history-section');
  if (!section) return;
  const select = byId('history-select');
  const hasHistory = state.history.length > 0;
  section.classList.toggle('hidden', !hasHistory);
  if (!select) return;
  select.textContent = '';
  if (!hasHistory) return;
  state.history.forEach(function (entry, index) {
    const option = document.createElement('option');
    option.value = String(index);
    const coords = fmtCoord(entry.latitude) + ', ' + fmtCoord(entry.longitude);
    option.textContent = entry.name && entry.name !== coords
      ? entry.name + ' (' + coords + ')'
      : (entry.name || coords);
    select.appendChild(option);
  });
}

function onHistoryGoClick() {
  const device = selectedDevice();
  if (!device) {
    setStatus('Select a device first.', 'error');
    return;
  }
  const entry = state.history[Number(byId('history-select').value)];
  if (!entry) return;
  const applyAll = Boolean(
    state.applyAllDevices && state.devices.length >= 2 &&
    window.pywebview && window.pywebview.api &&
    window.pywebview.api.set_coordinates_all
  );
  runBusy(function () {
    setStatus('Applying recent spot to ' + device.name + '...', 'info');
    const request = applyAll
      ? call('set_coordinates_all', String(entry.latitude),
          String(entry.longitude), null, entry.name)
      : call('set_coordinates', device.udid, String(entry.latitude),
          String(entry.longitude), entry.name);
    return request.then(function (result) {
      syncStoppedMovementSimulation();
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      state.lastAppliedId = null;
      renderLocations();
      if (applyAll) {
        setStatus(multiDeviceMessage(
          'Sent ' + fmtCoord(entry.latitude) + ', ' +
          fmtCoord(entry.longitude) + ' to', result.data), 'success');
      } else {
        setStatus(
          'Sent ' + fmtCoord(entry.latitude) + ', ' +
          fmtCoord(entry.longitude) + ' to ' + device.name + '.',
          'success'
        );
      }
      setMapView([entry.latitude, entry.longitude], DEVICE_ZOOM);
      return refreshDevicePosition().then(reloadHistory)
        .then(refreshDeviceStatuses);
    });
  });
}

function onClearHistoryClick() {
  runBusy(function () {
    return call('clear_history').then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      state.history = [];
      renderHistory();
      setStatus('Cleared recent history.', 'success');
    });
  });
}

// The search box's clear (×) button appears only while it holds text.

function onSearchInput() {
  const input = byId('search-input');
  const clear = byId('search-clear');
  if (clear) clear.classList.toggle('hidden', input.value.length === 0);
  updateActionState();
}

function onSearchClearClick() {
  clearSearchPin();
  const input = byId('search-input');
  if (input && input.focus) input.focus();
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
    importLocationsText(String(reader.result));
  };
  reader.onerror = function () {
    setStatus('Import failed: the file could not be read.', 'error');
  };
  reader.readAsText(file);
  // Clearing the field lets the same file be chosen again.
  input.value = '';
}

// The raw text path is shared by the file picker and drag-and-drop.

function importLocationsText(text) {
  runBusy(function () {
    return call('import_locations', String(text)).then(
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

// --- place names (reverse geocoding) ----------------------------------

// A small client-side cache of resolved place names and a map of
// in-flight lookups, so concurrent requests for the same point share
// one backend call. The key rounds to four decimals, matching the
// backend cache's ~11 m resolution.
const placeNameCache = {};
const placeNamePending = {};

// The last name this code auto-filled into #name, so a resolved place
// name may replace it while text the user typed is never clobbered.
let lastAutoFilledName = null;

function placeNameKey(latitude, longitude) {
  return Number(latitude).toFixed(4) + ',' + Number(longitude).toFixed(4);
}

function cachedPlaceName(latitude, longitude) {
  const key = placeNameKey(latitude, longitude);
  return Object.prototype.hasOwnProperty.call(placeNameCache, key)
    ? placeNameCache[key] : null;
}

function reverseGeocodeAvailable() {
  return Boolean(
    window.pywebview && window.pywebview.api &&
    typeof window.pywebview.api.reverse_geocode === 'function'
  );
}

// Resolve a coordinate to a short place name, or null when the bridge
// is absent or the lookup fails. A failure stays silent: the caller
// falls back to showing the raw coordinates.
function resolvePlaceName(latitude, longitude) {
  const key = placeNameKey(latitude, longitude);
  if (Object.prototype.hasOwnProperty.call(placeNameCache, key)) {
    return Promise.resolve(placeNameCache[key]);
  }
  if (!reverseGeocodeAvailable()) return Promise.resolve(null);
  if (placeNamePending[key]) return placeNamePending[key];
  const request = call(
    'reverse_geocode', String(latitude), String(longitude)
  ).then(function (result) {
    delete placeNamePending[key];
    if (!result || !result.ok) return null;
    const name = result.data && result.data.name ? result.data.name : null;
    placeNameCache[key] = name;
    return name;
  }, function () {
    delete placeNamePending[key];
    return null;
  });
  placeNamePending[key] = request;
  return request;
}

// A placeholder name carries no information ("pinned point", "waypoint
// 3"), so a real resolved name may replace it.
function isGenericPointName(name) {
  if (!name) return true;
  const text = String(name).trim().toLowerCase();
  return text === '' || text === 'pinned point' ||
    text === 'device position' || /^waypoint \d+$/.test(text);
}

// The human-readable name of a point: its own real name, or a cached
// reverse-geocoded name, or null when neither is known.
function humanReadablePointName(point) {
  if (!point) return null;
  if (point.name && !isGenericPointName(point.name)) return point.name;
  return cachedPlaceName(point.latitude, point.longitude);
}

// A point label for text lines: the place name when known, otherwise
// the formatted coordinates.
function formatPointLabel(point) {
  if (!point) return '';
  return humanReadablePointName(point) ||
    (fmtCoord(point.latitude) + ', ' + fmtCoord(point.longitude));
}

// Attach a resolved name to every route point at the same coordinate
// that still lacks a real name, then refresh the places that show it.
function attachResolvedPlaceName(latitude, longitude, name) {
  let changed = false;
  [state.runWaypoints, state.routeWaypoints].forEach(function (list) {
    list.forEach(function (point) {
      if (Number(point.latitude) !== Number(latitude) ||
          Number(point.longitude) !== Number(longitude)) {
        return;
      }
      if (!isGenericPointName(point.name)) return;
      point.name = name;
      changed = true;
    });
  });
  if (!changed) return;
  if (typeof renderRunRoute === 'function') renderRunRoute();
  if (typeof updateMapRouteControl === 'function') updateMapRouteControl();
}

// Resolve the place name of every route point that has none yet. Called
// whenever the route changes; repeat lookups are served by the cache.
function resolveWaypointNames() {
  state.runWaypoints.forEach(function (point) {
    if (!isGenericPointName(point.name)) return;
    resolvePlaceName(point.latitude, point.longitude).then(function (name) {
      if (name) attachResolvedPlaceName(point.latitude, point.longitude, name);
    });
  });
}

// When a raw point is pinned, look up its place name in the background
// and, once it arrives, update the pin, its popup and an untouched name
// field. The pin lands immediately, so nothing waits on the network.
function resolvePinnedPlaceName(latitude, longitude, previousAutoName) {
  resolvePlaceName(latitude, longitude).then(function (name) {
    if (!name) return;
    const pin = state.searchPin;
    if (!pin) return;
    if (Number(pin.latitude) !== Number(latitude) ||
        Number(pin.longitude) !== Number(longitude)) {
      return;
    }
    pin.name = name;
    if (searchMarker && typeof searchMarker.setPopupContent === 'function') {
      searchMarker.setPopupContent(searchPinPopup(pin));
    }
    const field = byId('name');
    if (field && (field.value === '' || field.value === previousAutoName)) {
      field.value = name;
      lastAutoFilledName = name;
    }
    updateActionState();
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
  if (searchMarker && typeof searchMarker.bindPopup === 'function') {
    searchMarker.bindPopup(searchPinPopup(result), MAP_POPUP_OPTIONS);
  }
  if (searchMarker && typeof searchMarker.on === 'function') {
    // Clicking the pin opens its own popup; without stopping the click
    // it would also reach the map and drop a second pin underneath.
    searchMarker.on('click', function (event) {
      if (typeof L !== 'undefined' && L.DomEvent &&
          typeof L.DomEvent.stopPropagation === 'function' && event) {
        L.DomEvent.stopPropagation(event);
      }
    });
  }
}

// The pinned point's marker carries its own action popup, so the point
// can be used right where it sits instead of going back to the panel.

function searchPinPopup(result) {
  const popup = document.createElement('div');
  const header = document.createElement('div');
  header.className = 'popup-header';
  const name = document.createElement('strong');
  name.className = 'popup-title';
  name.textContent = result.name || 'Pinned point';
  const coords = document.createElement('div');
  coords.className = 'popup-coords';
  coords.textContent = fmtCoord(result.latitude) + ', ' +
    fmtCoord(result.longitude);
  header.appendChild(name);
  header.appendChild(coords);
  popup.appendChild(header);

  const actions = document.createElement('div');
  actions.className = 'popup-actions';

  const goButton = document.createElement('button');
  goButton.type = 'button';
  goButton.className = 'primary popup-action-full';
  goButton.textContent = 'Go here';
  goButton.dataset.needsDevice = 'true';
  goButton.disabled = !state.selectedUdid || state.busy;
  goButton.addEventListener('click', function () {
    if (searchMarker && typeof searchMarker.closePopup === 'function') {
      searchMarker.closePopup();
    }
    goTo();
  });

  const destButton = document.createElement('button');
  destButton.type = 'button';
  destButton.textContent = 'Set dest';
  destButton.addEventListener('click', function () {
    setDestinationPoint(result, result.name || 'pinned point');
  });

  const waypointButton = document.createElement('button');
  waypointButton.type = 'button';
  waypointButton.textContent = '+ Waypoint';
  waypointButton.addEventListener('click', function () {
    addWaypointPoint(result, result.name || 'pinned point');
  });

  const copyButton = document.createElement('button');
  copyButton.type = 'button';
  copyButton.textContent = 'Copy coords';
  copyButton.addEventListener('click', function () {
    const text = Number(result.latitude).toFixed(6) + ', ' +
      Number(result.longitude).toFixed(6);
    copyText(text);
    setStatus('Copied coordinates: ' + text, 'info');
  });

  const clearButton = document.createElement('button');
  clearButton.type = 'button';
  clearButton.textContent = 'Clear pin';
  clearButton.addEventListener('click', function () {
    clearSearchPin();
  });

  [goButton, destButton, waypointButton, copyButton, clearButton]
    .forEach(function (button) { actions.appendChild(button); });
  popup.appendChild(actions);
  return popup;
}

// Drop the search pin on the map and reveal the add row. A zoom of 14
// pans/zooms to the pin (search results, pasted coordinates); a map click
// passes null because the point is already under the cursor.

function pinSearchResult(result, zoom) {
  cancelDeviceFollow();
  state.searchPin = result;
  drawSearchMarker(result);
  if (zoom != null) map.setView([result.latitude, result.longitude], zoom);
  // A named result prefills the name; a raw pin keeps the field's value
  // and resolves a place name in the background instead. The name field
  // is never auto-cleared: the next pin is often a nearby variant of the
  // same place.
  if (result.name) {
    byId('name').value = result.name;
    lastAutoFilledName = result.name;
  }
  byId('add-form').classList.remove('hidden');
  updateActionState();
  if (!result.name) {
    resolvePinnedPlaceName(result.latitude, result.longitude,
      lastAutoFilledName);
  }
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
  const clear = byId('search-clear');
  if (clear) clear.classList.add('hidden');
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
  const applyAll = Boolean(
    state.applyAllDevices && state.devices.length >= 2 &&
    window.pywebview && window.pywebview.api &&
    window.pywebview.api.set_coordinates_all
  );
  runBusy(function () {
    setStatus('Sending point to ' + device.name + '...', 'info');
    const label = state.searchPin && state.searchPin.name
      ? state.searchPin.name : null;
    let request;
    if (applyAll) {
      request = call('set_coordinates_all', String(target.latitude),
        String(target.longitude), null, label);
    } else if (label !== null) {
      request = call('set_coordinates', device.udid, String(target.latitude),
        String(target.longitude), label);
    } else {
      request = call('set_coordinates', device.udid, String(target.latitude),
        String(target.longitude));
    }
    return request.then(function (result) {
      syncStoppedMovementSimulation();
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      // A transient point belongs to no saved location, so the table's
      // current highlight must not mark any row.
      state.lastAppliedId = null;
      renderLocations();
      if (applyAll) {
        setStatus(multiDeviceMessage(
          'Sent ' + fmtCoord(target.latitude) + ', ' +
          fmtCoord(target.longitude) + ' to', result.data), 'success');
      } else {
        setStatus(
          'Sent ' + fmtCoord(target.latitude) + ', ' +
          fmtCoord(target.longitude) + ' to ' + device.name + '.',
          'success'
        );
      }
      setMapView([target.latitude, target.longitude], DEVICE_ZOOM);
      return refreshDevicePosition().then(reloadHistory)
        .then(refreshDeviceStatuses);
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
    const tagsInput = byId('add-tags');
    const tags = tagsInput ? tagsInput.value.trim() : '';
    const request = tags
      ? call('add_location', name, String(pin.latitude),
          String(pin.longitude), tags)
      : call('add_location', name, String(pin.latitude), String(pin.longitude));
    return request.then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      if (tagsInput) tagsInput.value = '';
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
  const applyAll = Boolean(
    state.applyAllDevices && state.devices.length >= 2 &&
    window.pywebview && window.pywebview.api &&
    window.pywebview.api.set_location_all
  );
  runBusy(function () {
    setStatus('Applying "' + location.name + '" to ' +
      (applyAll ? 'all connected devices' : device.name) + '...', 'info');
    const request = applyAll
      ? call('set_location_all', location.id)
      : call('set_location', device.udid, location.id);
    return request.then(function (result) {
      syncStoppedMovementSimulation();
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      state.lastAppliedId = location.id;
      if (applyAll) {
        setStatus(multiDeviceMessage(
          'Applied "' + location.name + '" to', result.data), 'success');
      } else {
        setStatus(
          'Applied "' + location.name + '" at ' +
          fmtCoord(location.latitude) + ', ' +
          fmtCoord(location.longitude) + ' to ' + device.name + '.',
          'success'
        );
      }
      setMapView([location.latitude, location.longitude], DEVICE_ZOOM);
      return reloadLocations().then(refreshDevicePosition)
        .then(reloadHistory).then(refreshDeviceStatuses);
    });
  });
}

// The log line for a set_location_all / set_coordinates_all reply: how
// many devices took the point, plus a failure count when any failed.
function multiDeviceMessage(prefix, data) {
  const applied = (data && data.applied) || [];
  const errors = (data && data.errors) || {};
  const failed = Object.keys(errors).length;
  let message = prefix + ' ' + applied.length + ' device(s)';
  if (failed > 0) message += ' (' + failed + ' failed)';
  return message + '.';
}

// The footer button turns the device's live position into a named pin,
// ready to be typed over and saved as a location.

function saveDevicePosition() {
  if (!state.devicePosition) {
    setStatus('Set a location on the device first.', 'error');
    return;
  }
  const latitude = state.devicePosition.latitude;
  const longitude = state.devicePosition.longitude;
  pinSearchResult({
    name: 'Device position',
    latitude: latitude,
    longitude: longitude,
  }, DEVICE_ZOOM);
  // Replace the generic label with the real place name, unless the user
  // already typed one into the field.
  resolvePlaceName(latitude, longitude).then(function (name) {
    if (!name) return;
    const pin = state.searchPin;
    if (!pin || Number(pin.latitude) !== Number(latitude) ||
        Number(pin.longitude) !== Number(longitude)) {
      return;
    }
    const field = byId('name');
    if (field && (field.value === '' || field.value === 'Device position')) {
      field.value = name;
      pin.name = name;
      lastAutoFilledName = name;
    }
  });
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
      return reloadLocations().then(refreshDevicePosition)
        .then(refreshDeviceStatuses);
    });
  });
}
