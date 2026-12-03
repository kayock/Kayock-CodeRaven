const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const timers = [];
const sources = [];
class FixtureSource {
  constructor(url) {
    this.url = url;
    this.listeners = {};
    this.closed = false;
    sources.push(this);
  }
  close() { this.closed = true; }
  addEventListener(name, handler) { this.listeners[name] = handler; }
}
const fixture = vm.createContext({
  EventSource: FixtureSource,
  setTimeout(fn, delay) { timers.push({ fn, delay }); },
  window: { addEventListener() {} },
  document: { getElementById() { return { addEventListener() {} }; } },
});
const file = path.join(__dirname, "../../web/js/main.js");
vm.runInContext(fs.readFileSync(file, "utf8"), fixture);
const app = vm.runInContext("App", fixture);
const log = { isConnected: true, dataset: { lastId: "17" } };
app.attachSSE(7, log);
for (const delay of [1000, 2000, 4000, 8000, 15000, 15000]) {
  const stream = sources.at(-1);
  stream.onerror();
  const retry = timers.shift();
  assert.equal(retry.delay, delay);
  retry.fn();
  assert.match(sources.at(-1).url, /\/7\/events\?last_event_id=17$/);
}
sources.at(-1).onerror();
assert.equal(timers.length, 0);

app.attachSSE(7, log);
sources.at(-1).onerror();
const stale = timers.shift();
app.attachSSE(8, log);
const current = sources.at(-1);
stale.fn();
assert.equal(sources.at(-1), current);
current.listeners["stream-close"]();
assert.ok(current.closed);
assert.equal(timers.length, 0);
console.log("PASS SSE cursor, bounded backoff, stale retry, terminal close");
