'use strict';

// --- movement simulation ---------------------------------------------

// The player lives in the backend; the frontend starts and stops it and
// polls the status once a second while a run is active. There is no
// start-from picker: the run starts from the position the app last set
// when there is one, and otherwise from the route's first waypoint
// (or lone destination), which only the backend knows.

// Route-based run: the pinned points become the waypoints the route
// visits in order; without any the simulation wanders freely.

// The default step interval matches the backend default; a run started
// without an explicit step_seconds keeps the 9-argument call shape.
const DEFAULT_STEP_SECONDS = 3;

// The URLs the named routing profiles resolve to, learned from
// set_routing_profile replies so a typed URL can be recognised as a
// built-in profile instead of always becoming "custom".
const ROUTING_PROFILE_URLS = {};

// The step interval field, or the default when it is missing or blank.
function movementStepSecondsValue() {
  const input = byId('movement-step-seconds');
  if (!input || String(input.value).trim() === '') return DEFAULT_STEP_SECONDS;
  return Number(input.value);
}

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

// Build the route straight from a saved location: the row menu and the
// map popup both offer these two actions, so a route can be assembled
// without pinning points first.

function setDestinationPoint(point, label) {
  if (!point) return;
  resetGpxState();
  setRunWaypoints([waypointFromPoint(point)]);
  reportRouteChange('Destination set to ' + (label || 'the point') + '.');
}

function addWaypointPoint(point, label) {
  if (!point) return;
  setRunWaypoints(state.runWaypoints.concat([waypointFromPoint(point)]));
  reportRouteChange('Waypoint added: ' + (label || 'the point') + '.');
}

// Copy a source point into a route waypoint, keeping its place name
// when it carries a real one.
function waypointFromPoint(point) {
  const waypoint = {latitude: point.latitude, longitude: point.longitude};
  if (point.name) waypoint.name = point.name;
  return waypoint;
}

// A route change reaches an active run through the backend; otherwise
// it is just a log line. Keeps the live push and the status message in
// one place, so the two never fire together.

function reportRouteChange(message) {
  if (state.movementRunning) {
    pushRunWaypoints(message, 'success');
  } else {
    setStatus(message, 'info');
  }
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
  resolveWaypointNames();
}

// Waypoint markers are draggable and clickable: a drag moves one point
// of the route, a click removes it. Both go through setRunWaypoints, so
// the map, the hint and the backend all stay in step.

function moveRunWaypoint(index, latitude, longitude, name) {
  if (index < 0 || index >= state.runWaypoints.length) return;
  const next = state.runWaypoints.slice();
  const waypoint = {latitude: latitude, longitude: longitude};
  // A moved point has a new location, so a passed name only survives
  // when the caller explicitly supplies one; otherwise the background
  // resolver names it again.
  if (name) waypoint.name = name;
  next[index] = waypoint;
  setRunWaypoints(next);
  if (state.movementRunning) {
    pushRunWaypoints('Waypoint moved.', 'info');
  }
}

function removeRunWaypoint(index) {
  if (index < 0 || index >= state.runWaypoints.length) return;
  const next = state.runWaypoints.slice();
  next.splice(index, 1);
  setRunWaypoints(next);
  if (state.movementRunning) {
    pushRunWaypoints('Waypoint removed.', 'info');
  }
}

// Move a waypoint to a new position in the route, so a multi-stop run
// can be reordered from the map without rebuilding it.

function reorderRunWaypoint(fromIndex, toIndex) {
  const length = state.runWaypoints.length;
  if (fromIndex < 0 || fromIndex >= length ||
      toIndex < 0 || toIndex >= length ||
      fromIndex === toIndex) {
    return;
  }
  const next = state.runWaypoints.slice();
  const moved = next.splice(fromIndex, 1)[0];
  next.splice(toIndex, 0, moved);
  setRunWaypoints(next);
  reportRouteChange('Waypoint order updated.');
}

// Route draw mode: while it is on, a map click appends a waypoint
// instead of pinning a search result.

function toggleRouteDrawMode() {
  state.routeDrawMode = !state.routeDrawMode;
  if (typeof updateMapRouteControl === 'function') {
    updateMapRouteControl();
  }
  setStatus(state.routeDrawMode
    ? 'Route draw mode on: click map to add waypoints.'
    : 'Route draw mode off.', 'info');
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
        syncRouteProgress(result.data);
        updateMapRouteControl();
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
  updateReverseRouteVisibility();
  renderWaypointMarkers();
  updateMapRouteControl();
}

// The reverse button appears once a route has two or more points: a
// single point has no direction to reverse. Shared by the route render
// and the GPX preview/clear helpers, because either can change the
// answer.

function updateReverseRouteVisibility() {
  const button = byId('movement-reverse-route');
  if (!button || !button.classList) return;
  const reversible = state.runWaypoints.length >= 2 ||
    Boolean(state.gpxPoints && state.gpxPoints.length >= 2);
  button.classList.toggle('hidden', !reversible);
}

function routeHint() {
  if (!state.runWaypoints.length) return 'No destination: free roam.';
  if (state.runWaypoints.length === 1) {
    return 'Destination: ' + formatPointLabel(state.runWaypoints[0]);
  }
  return 'Waypoints: ' + state.runWaypoints.map(function (point) {
    return formatPointLabel(point);
  }).join(' > ');
}

// The route as the backend and the map want it: [[lat, lon], ...].

function waypointPairs() {
  return state.runWaypoints.map(function (point) {
    return [point.latitude, point.longitude];
  });
}

function pinnedPoint() {
  const point = {
    latitude: state.searchPin.latitude,
    longitude: state.searchPin.longitude,
  };
  if (state.searchPin.name) point.name = state.searchPin.name;
  return point;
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
  if (!isFinite(speed) || speed < 0.5 || speed > 160) {
    setStatus('Speed must be between 0.5 and 160 km/h.', 'error');
    return;
  }
  const stepSeconds = movementStepSecondsValue();
  if (!isFinite(stepSeconds) || stepSeconds < 1 || stepSeconds > 10) {
    setStatus('Step interval must be between 1 and 10 seconds.', 'error');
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
    if (stepSeconds !== DEFAULT_STEP_SECONDS) {
      savePrefs({ movementStepSeconds: stepSeconds });
    }
    const args = [
      'start_movement_simulation', device.udid, String(speed),
      dest ? String(dest.latitude) : null,
      dest ? String(dest.longitude) : null,
      loop, natural, drift, state.gpxPoints,
      route.length > 1 ? waypointPairs() : null,
    ];
    // A non-default interval adds the tenth argument; the default keeps
    // the original 9-argument call shape.
    if (stepSeconds !== DEFAULT_STEP_SECONDS) args.push(String(stepSeconds));
    return call.apply(null, args).then(function (result) {
      if (!result.ok) {
        // Includes "no location set on the device": with no position set
        // and no waypoint or destination there is nowhere to start.
        setStatus(result.error, 'error');
        return;
      }
      state.movementRunning = Boolean(result.data.running);
      state.movementPaused = false;
      byId('movement-pause-button').textContent = 'Pause';
      // Route progress first: the marker numbers read state.routeIndex,
      // and syncRunWaypoints renders them when the route changed.
      syncRouteProgress(result.data);
      syncRunWaypoints(result.data);
      renderWaypointMarkers();
      updateMapRouteControl();
      if (state.movementRunning && result.data.current) {
        beginDeviceTrail(result.data.current);
        setMapView([result.data.current.lat, result.data.current.lon],
          DEVICE_ZOOM);
        followDevice = true;
      }
      updateMovementSimulationLine(result.data);
      updatePlannedRoute(result.data);
      updateActionState();
      refreshDeviceStatuses();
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
      state.routeWaypoints = [];
      state.routeIndex = null;
      byId('movement-pause-button').textContent = 'Pause';
      followDevice = false;
      trackDeviceOnStatus(result.data);
      updateMovementSimulationLine(result.data);
      clearPlannedRoute();
      setDevicePulse(false);
      updateActionState();
      renderWaypointMarkers();
      updateMapRouteControl();
      refreshDeviceStatuses();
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
      syncRouteProgress(result.data);
      updateMapRouteControl();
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
  if (!isFinite(speed) || speed < 0.5 || speed > 160) {
    setStatus('Speed must be between 0.5 and 160 km/h.', 'error');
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

// The step interval is live like the speed: the value is remembered for
// the next run and, while a run is active, pushed right away.

function onMovementSimulationStepChange() {
  const stepSeconds = movementStepSecondsValue();
  if (!isFinite(stepSeconds) || stepSeconds < 1 || stepSeconds > 10) {
    setStatus('Step interval must be between 1 and 10 seconds.', 'error');
    return;
  }
  savePrefs({ movementStepSeconds: stepSeconds });
  if (!state.movementRunning) return;
  runBusy(function () {
    return call('set_movement_simulation_step_seconds',
      String(stepSeconds)).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      updateMovementSimulationLine(result.data);
      setStatus('Step interval set to ' + stepSeconds + ' s.', 'success');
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

// A named routing profile points the backend at its fixed endpoint; the
// reply's URL fills the routing field, so the two controls agree.

function onRoutingProfileChange() {
  const select = byId('movement-routing-profile');
  const profile = select ? String(select.value) : '';
  if (!profile) return;
  savePrefs({ routingProfile: profile });
  if (profile === 'custom') return;
  runBusy(function () {
    return call('set_routing_profile', profile).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      const url = result.data && result.data.url;
      if (url) {
        ROUTING_PROFILE_URLS[profile] = url;
        const input = byId('movement-routing-url');
        if (input) input.value = url;
        savePrefs({ routingUrl: url });
      }
      setStatus('Routing profile: ' + profile + '.', 'success');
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
      // A URL that matches a known profile keeps that profile; anything
      // else is a custom endpoint.
      const select = byId('movement-routing-profile');
      if (select) {
        let profile = 'custom';
        Object.keys(ROUTING_PROFILE_URLS).forEach(function (key) {
          if (ROUTING_PROFILE_URLS[key] === url) profile = key;
        });
        select.value = profile;
        savePrefs({ routingProfile: profile });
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
    importGpxText(String(reader.result), file.name);
  };
  reader.onerror = function () {
    showGpxStatus('GPX import failed: the file could not be read.');
  };
  reader.readAsText(file);
  // Clearing the field lets the same file be chosen again.
  input.value = '';
}

// The raw text path is shared by the file picker and drag-and-drop.

function importGpxText(text, filename) {
  runBusy(function () {
    return call('import_gpx', String(text)).then(
      function (result) {
        if (!result.ok) {
          showGpxStatus('GPX import failed: ' + result.error);
          return;
        }
        state.gpxPoints = result.data.points;
        const source = filename ? ' from ' + filename : '';
        showGpxStatus('Imported ' + result.data.count + ' points' + source +
          '; the next run follows this route.');
        previewGpxRoute(result.data.points);
        byId('movement-clear-gpx').classList.remove('hidden');
      }
    );
  });
}

// Show the imported route on the map as soon as it lands, and offer to
// drop it again.

function previewGpxRoute(points) {
  updatePlannedRoute({ planned_path: points });
  updateReverseRouteVisibility();
  updateActionState();
  fitMapToPoints(points);
}

// Drop the imported GPX route from the frontend: state, buttons and
// preview. An active run is told separately, because only the backend
// can replan it.

function resetGpxState() {
  state.gpxPoints = null;
  byId('movement-clear-gpx').classList.add('hidden');
  const status = byId('movement-gpx-status');
  if (status) {
    status.textContent = '';
    status.classList.add('hidden');
  }
  clearPlannedRoute();
  updateReverseRouteVisibility();
  updateActionState();
}

function clearGpxRoute() {
  resetGpxState();
  if (!state.movementRunning) return;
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

// --- saved routes -----------------------------------------------------

// The saved-routes panel: a dropdown of named routes plus load, rename
// and delete. Routes live in the same store as locations, so a reload
// follows any store change. Names are typed inline, never through a
// native dialog (pywebview/WKWebView suppress those).

let routeFormMode = null;   // 'save' while naming, 'rename' while editing
let editingRouteId = null;  // the route being renamed, or null

function reloadRoutes() {
  if (!window.pywebview || !window.pywebview.api ||
      typeof window.pywebview.api.list_routes !== 'function') {
    return Promise.resolve();
  }
  return call('list_routes').then(function (result) {
    if (!result.ok) {
      setStatus('Could not load routes: ' + result.error, 'error');
      return;
    }
    state.routes = result.data || [];
    renderSavedRoutes();
    updateActionState();
  });
}

function renderSavedRoutes() {
  const select = byId('saved-route-select');
  const previous = select.value;
  select.textContent = '';
  if (!state.routes.length) {
    const option = document.createElement('option');
    option.value = '';
    option.textContent = 'No saved routes';
    select.appendChild(option);
    select.disabled = true;
    return;
  }
  state.routes.forEach(function (route) {
    const option = document.createElement('option');
    option.value = route.id;
    option.textContent = route.name + ' (' + route.waypoints.length + ' pts)';
    select.appendChild(option);
  });
  select.disabled = false;
  // Keep the chosen route across a reload when it still exists;
  // otherwise fall back to the first one.
  const stillThere = state.routes.some(function (route) {
    return route.id === previous;
  });
  select.value = stillThere ? previous : state.routes[0].id;
}

function selectedRoute() {
  const id = selectedRouteId();
  if (!id) return null;
  return state.routes.find(function (route) {
    return route.id === id;
  }) || null;
}

// Select a route by id after a reload; the dropdown is the single
// source of truth for load, rename and delete.

function selectRoute(routeId) {
  if (!routeId) return;
  byId('saved-route-select').value = routeId;
  updateActionState();
}

function onReverseRouteClick() {
  if (state.runWaypoints.length >= 2) {
    setRunWaypoints(state.runWaypoints.slice().reverse());
    reportRouteChange('Route reversed.');
    return;
  }
  if (state.gpxPoints && state.gpxPoints.length >= 2) {
    state.gpxPoints = state.gpxPoints.slice().reverse();
    previewGpxRoute(state.gpxPoints);
    setStatus('GPX route reversed.', 'info');
  }
}

// --- save and rename inline form -------------------------------------

function onSaveRouteClick() {
  if (!routePointsAvailable()) {
    setStatus('Plan a route first.', 'error');
    return;
  }
  openRouteForm('save', null);
}

function onRenameRouteClick() {
  const route = selectedRoute();
  if (!route) return;
  openRouteForm('rename', route.id);
}

function openRouteForm(mode, routeId) {
  routeFormMode = mode;
  editingRouteId = routeId;
  const input = byId('route-name-input');
  const route = mode === 'rename' ? selectedRoute() : null;
  input.value = route ? route.name : '';
  byId('route-name-form').classList.remove('hidden');
  if (typeof input.focus === 'function') input.focus();
}

function cancelRouteForm() {
  routeFormMode = null;
  editingRouteId = null;
  const form = byId('route-name-form');
  if (form) form.classList.add('hidden');
  const input = byId('route-name-input');
  if (input) input.value = '';
}

function onRouteNameSubmit(event) {
  if (event && typeof event.preventDefault === 'function') {
    event.preventDefault();
  }
  const name = byId('route-name-input').value.trim();
  if (!name) {
    setStatus('Enter a route name.', 'error');
    return;
  }
  if (routeFormMode === 'rename' && editingRouteId) {
    renameRoute(editingRouteId, name);
    return;
  }
  saveRoute(name);
}

// Save the planned waypoints, or the imported GPX track when no
// waypoints were planned: either can become a named route.

function saveRoute(name) {
  const points = state.runWaypoints.length
    ? waypointPairs()
    : (state.gpxPoints || []).slice();
  runBusy(function () {
    return call('add_route', name, points).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      const savedId = result.data && result.data.id;
      cancelRouteForm();
      setStatus('Saved route "' + name + '".', 'success');
      return reloadRoutes().then(function () {
        selectRoute(savedId);
      });
    });
  });
}

function renameRoute(routeId, name) {
  runBusy(function () {
    // No waypoints argument: the stored points stay as they are.
    return call('update_route', routeId, name).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      cancelRouteForm();
      setStatus('Renamed route to "' + name + '".', 'success');
      return reloadRoutes().then(function () {
        selectRoute(routeId);
      });
    });
  });
}

// --- load and delete --------------------------------------------------

function onLoadRouteClick() {
  const route = selectedRoute();
  if (!route) return;
  resetGpxState();
  const points = route.waypoints.map(function (pair) {
    return {latitude: pair[0], longitude: pair[1]};
  });
  setRunWaypoints(points);
  const message = 'Loaded route "' + route.name + '".';
  if (state.movementRunning) {
    pushRunWaypoints(message, 'success');
  } else {
    setStatus(message, 'success');
  }
  fitMapToPoints(route.waypoints);
}

// Zoom the map to a route's points; a collapsed map skips the fit, as
// it does for every other map view change. Shared by the GPX preview
// and a loaded route.

function fitMapToPoints(pairs) {
  if (!map || typeof map.fitBounds !== 'function') return;
  if (typeof isMapCollapsed === 'function' && isMapCollapsed()) return;
  if (typeof L === 'undefined' || typeof L.latLngBounds !== 'function') return;
  const options = pairs.length === 1 ? { maxZoom: 14 } : {};
  map.fitBounds(L.latLngBounds(pairs), mapFitOptions(options));
}

// Delete keeps its two-step confirmation inside the button: the first
// click arms it for four seconds, the second one deletes. A click
// anywhere else disarms it through disarmAll().

function onDeleteRouteClick() {
  const button = byId('saved-route-delete');
  const route = selectedRoute();
  if (!route || !button) return;
  if (button.dataset.armed === 'true') {
    clearTimeout(Number(button.dataset.timer));
    disarm(button);
    deleteRoute(route);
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

function deleteRoute(route) {
  runBusy(function () {
    return call('remove_route', route.id).then(function (result) {
      if (!result.ok) {
        setStatus(result.error, 'error');
        return;
      }
      setStatus('Deleted route "' + route.name + '".', 'success');
      return reloadRoutes();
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
  state.routeWaypoints = [];
  state.routeIndex = null;
  byId('movement-pause-button').textContent = 'Pause';
  clearPlannedRoute();
  setDevicePulse(false);
  updateActionState();
  renderWaypointMarkers();
  updateMapRouteControl();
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
  const known = state.runWaypoints.concat(state.routeWaypoints);
  const remaining = data.waypoints.map(function (point) {
    const next = { latitude: point.lat, longitude: point.lon };
    const match = known.filter(function (candidate) {
      return candidate.latitude === next.latitude &&
        candidate.longitude === next.longitude;
    })[0];
    if (match && match.name) next.name = match.name;
    return next;
  });
  if (sameRoute(remaining, state.runWaypoints)) return;
  setRunWaypoints(remaining);
}

// Live progress from the active run: the full ordered route and the
// index of the waypoint it walks toward. A name already known for the
// same coordinates is carried over, so the list keeps its labels.
function syncRouteProgress(data) {
  if (data && data.running && Array.isArray(data.route_waypoints) &&
      data.route_waypoints.length) {
    const known = state.routeWaypoints.concat(state.runWaypoints);
    state.routeWaypoints = data.route_waypoints.map(function (point) {
      const next = {latitude: point.lat, longitude: point.lon};
      const match = known.filter(function (candidate) {
        return candidate.latitude === next.latitude &&
          candidate.longitude === next.longitude;
      })[0];
      if (match && match.name) next.name = match.name;
      return next;
    });
    state.routeIndex = data.route_index != null ? data.route_index : 0;
  } else if (data && !data.running) {
    state.routeWaypoints = [];
    state.routeIndex = null;
  }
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
  // Route progress first, so the markers read the new routeIndex;
  // syncRunWaypoints renders them only when the remaining list changed,
  // so a pure progress step (or a loop-back) needs its own render.
  const previousIndex = state.routeIndex;
  const previousLength = state.routeWaypoints.length;
  syncRouteProgress(data);
  syncRunWaypoints(data);
  if (state.routeIndex !== previousIndex ||
      state.routeWaypoints.length !== previousLength) {
    renderWaypointMarkers();
  }
  updateMapRouteControl();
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
    renderWaypointMarkers();
    updateMapRouteControl();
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
      reloadRoutes();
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
  let text = data.running
    ? (data.paused ? 'Paused (' : 'Running (') + mode + ') - ' + line
    : 'Stopped at ' + line;
  // Remaining distance and ETA are only meaningful while a run moves;
  // a free roam has neither, so the suffix stays off.
  if (data.running && data.remaining_m != null) {
    text += ' \u00b7 ' + fmtDistance(data.remaining_m) + ' left';
    if (data.eta_s != null) {
      text += ' (ETA ' + fmtElapsed(data.eta_s) + ')';
    }
  }
  el.textContent = text;
  el.classList.toggle('running', Boolean(data.running));
  el.classList.remove('hidden');
}

// A distance in metres as a compact human string: kilometres with two
// decimals from a kilometre up, whole metres below that.
function fmtDistance(meters) {
  const value = Number(meters);
  if (!isFinite(value)) return '';
  if (Math.abs(value) >= 1000) return (value / 1000).toFixed(2) + ' km';
  return Math.round(value) + ' m';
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
