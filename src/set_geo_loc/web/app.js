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
};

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

function setStatus(message, kind) {
  const el = byId('status');
  el.textContent = message;
  el.className = 'status' + (kind ? ' ' + kind : '');
  el.classList.toggle('hidden', !message);
}

function setBusy(busy) {
  busyCount += busy ? 1 : -1;
  if (busyCount < 0) busyCount = 0;
  state.busy = busyCount > 0;
  updateActionState();
}

function updateActionState() {
  const deviceChosen = Boolean(state.selectedUdid);
  const buttons = document.querySelectorAll('button');
  buttons.forEach(function (btn) {
    const needsDevice = btn.dataset.needsDevice === 'true';
    const baseDisabled = needsDevice && !deviceChosen;
    btn.disabled = baseDisabled || state.busy;
  });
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
    return;
  }
  select.disabled = false;
  const placeholder = document.createElement('option');
  placeholder.value = '';
  placeholder.textContent = 'Select a device...';
  select.appendChild(placeholder);
  state.devices.forEach(function (device) {
    const option = document.createElement('option');
    option.value = device.udid;
    option.textContent = deviceLabel(device);
    select.appendChild(option);
  });
  const stillThere = state.devices.some(function (d) {
    return d.udid === state.selectedUdid;
  });
  if (!stillThere) state.selectedUdid = null;
  select.value = state.selectedUdid || '';
}

function selectedDevice() {
  return state.devices.find(function (d) {
    return d.udid === state.selectedUdid;
  });
}

function refreshDevices() {
  setStatus('Looking for devices...', 'info');
  return runBusy(function () {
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
  });
}

// --- locations --------------------------------------------------------

function renderLocations() {
  const table = byId('location-table');
  table.textContent = '';
  byId('no-locations').classList.toggle('hidden', state.locations.length > 0);
  sortedLocations().forEach(function (location) {
    table.appendChild(locationRow(location));
  });
  updateSortHeaders();
}

// Sort is a view concern: the stored order never changes, and a chosen
// sort survives reloads because it lives in state.

function sortedLocations() {
  if (!state.sortKey) return state.locations;
  const key = state.sortKey;
  const direction = state.sortAscending ? 1 : -1;
  return state.locations.slice().sort(function (a, b) {
    return direction * compareBy(a, b, key);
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
  renderLocations();
  updateActionState();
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
  const tr = document.createElement('tr');
  tr.className = 'location';
  tr.dataset.id = location.id;
  tr.dataset.offset = location.utc_offset_minutes == null
    ? '' : String(location.utc_offset_minutes);

  const nameCell = document.createElement('td');
  const nameLine = document.createElement('div');
  nameLine.className = 'location-name';
  nameLine.textContent = location.name;
  if (location.id === state.lastAppliedId) {
    const badge = document.createElement('span');
    badge.className = 'badge';
    badge.textContent = 'current';
    nameLine.appendChild(badge);
  }
  nameCell.appendChild(nameLine);
  tr.appendChild(nameCell);

  tr.appendChild(numCell(fmtCoord(location.latitude)));
  tr.appendChild(numCell(fmtCoord(location.longitude)));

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
  actionsCell.appendChild(locationActions(location));
  tr.appendChild(actionsCell);
  return tr;
}

function numCell(text) {
  const td = document.createElement('td');
  td.className = 'num';
  td.textContent = text;
  return td;
}

function locationActions(location) {
  const actions = document.createElement('div');
  actions.className = 'location-actions';

  const setButton = document.createElement('button');
  setButton.type = 'button';
  setButton.textContent = 'Set';
  setButton.dataset.needsDevice = 'true';
  setButton.addEventListener('click', function () {
    applyLocation(location);
  });
  actions.appendChild(setButton);

  const removeButton = document.createElement('button');
  removeButton.type = 'button';
  removeButton.className = 'remove';
  removeButton.textContent = 'Remove';
  removeButton.addEventListener('click', function () {
    armRemove(removeButton, location);
  });
  actions.appendChild(removeButton);
  return actions;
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

function reloadLocations() {
  return call('list_locations').then(function (result) {
    if (!result.ok) {
      setStatus('Could not load locations: ' + result.error, 'error');
      return;
    }
    state.locations = result.data;
    if (state.lastAppliedId && !state.locations.some(function (l) {
      return l.id === state.lastAppliedId;
    })) {
      state.lastAppliedId = null;
    }
    renderLocations();
    updateActionState();
    tickClocks();
  });
}

function addLocation(event) {
  event.preventDefault();
  const name = byId('name').value.trim();
  const lat = byId('latitude').value.trim();
  const lon = byId('longitude').value.trim();
  const validation = validateInput(name, lat, lon);
  if (validation) {
    setStatus(validation, 'error');
    return;
  }
  runBusy(function () {
    setStatus('Saving ' + name + '...', 'info');
    return call('add_location', name, lat, lon).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      byId('name').value = '';
      byId('latitude').value = '';
      byId('longitude').value = '';
      setStatus('Saved "' + name + '".', 'success');
      return reloadLocations();
    });
  });
}

function validateInput(name, lat, lon) {
  if (!name) return 'Enter a name.';
  const latNum = Number(lat);
  const lonNum = Number(lon);
  if (!isFinite(latNum) || latNum < -90 || latNum > 90) {
    return 'Latitude must be a number between -90 and 90.';
  }
  if (!isFinite(lonNum) || lonNum < -180 || lonNum > 180) {
    return 'Longitude must be a number between -180 and 180.';
  }
  return '';
}

function removeLocation(location) {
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
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      state.lastAppliedId = location.id;
      setStatus('Applied "' + location.name + '" to ' + device.name + '.', 'success');
      return reloadLocations();
    });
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
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      state.lastAppliedId = null;
      setStatus('Cleared simulated location on ' + device.name + '.', 'success');
      return reloadLocations();
    });
  });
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

// --- wiring -----------------------------------------------------------

function onDeviceChange() {
  state.selectedUdid = byId('device-select').value || null;
  updateActionState();
}

function onAnyClick(event) {
  if (!event.target.closest || !event.target.closest('button.remove')) {
    disarmAll();
  }
}

function init() {
  byId('refresh-devices').addEventListener('click', refreshDevices);
  byId('device-select').addEventListener('change', onDeviceChange);
  byId('add-form').addEventListener('submit', addLocation);
  byId('clear-location').addEventListener('click', clearSimulatedLocation);
  document.querySelectorAll('.sort-header').forEach(function (btn) {
    btn.dataset.label = btn.textContent;
    btn.addEventListener('click', function () {
      toggleSort(btn.dataset.sort);
    });
  });
  document.addEventListener('click', onAnyClick);
  updateActionState();
  setInterval(tickClocks, 1000);
  setInterval(watchStoreChanges, 2000);
  refreshDevices().then(reloadLocations);
}

// Picks up edits made outside the app (the file was changed by hand or by
// another process). The token is a file mtime+size, so a check is cheap.

let storeToken = null;

function watchStoreChanges() {
  if (state.busy) return;
  call('store_change_token').then(function (result) {
    if (!result.ok) return;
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
