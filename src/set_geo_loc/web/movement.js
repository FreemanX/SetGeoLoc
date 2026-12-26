'use strict';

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
