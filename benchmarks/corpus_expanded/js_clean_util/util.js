function sum(values) {
  return values.reduce((acc, v) => acc + v, 0);
}

function safeGet(obj, key, fallback) {
  if (Object.prototype.hasOwnProperty.call(obj, key)) {
    return obj[key];
  }
  return fallback;
}

function fetchJson(url) {
  return fetch(url).then((r) => r.json()).catch(() => null);
}

module.exports = { sum, safeGet, fetchJson };
