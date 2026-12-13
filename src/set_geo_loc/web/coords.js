'use strict';

// Coordinate parsing for the place-search input. Kept in its own file so
// it can be loaded by node and tested directly.

// Parse "lat, lon" text: two decimal numbers (optional minus, optional
// fraction) separated by a comma, whitespace tolerated. Returns
// {lat, lon} or null for anything else (a place name, a single number).
// Range checking is not done here; it happens when the location is added.

const COORDINATE_PATTERN =
  /^\s*(-?(?:\d+(?:\.\d+)?|\.\d+))\s*,\s*(-?(?:\d+(?:\.\d+)?|\.\d+))\s*$/;

function parseCoordinates(text) {
  const match = COORDINATE_PATTERN.exec(String(text));
  if (!match) return null;
  return { lat: Number(match[1]), lon: Number(match[2]) };
}

// Browser: expose a global for app.js; node: export for the tests.
if (typeof window !== 'undefined') {
  window.parseCoordinates = parseCoordinates;
} else if (typeof module !== 'undefined' && module.exports) {
  module.exports = { parseCoordinates: parseCoordinates };
}
