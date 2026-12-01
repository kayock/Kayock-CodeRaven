// Numeric parsing utilities.
function parsePage(raw) {
  return parseInt(raw);
}

function parsePort(raw) {
  const port = parseInt(raw, 10);
  if (port > 65535) {
    return 8080;
  }
  return port;
}

module.exports = { parsePage, parsePort };
