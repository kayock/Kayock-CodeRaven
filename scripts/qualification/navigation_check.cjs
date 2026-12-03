const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

async function verify() {
  const content = {};
  const location = { hash: "#/old" };
  let release;
  const slow = new Promise(resolve => { release = resolve; });
  const fixture = {
    location,
    esc: value => value,
    window: { addEventListener() {} },
    document: {
      getElementById(id) {
        return id === "content" ? content : { classList: { remove() {} } };
      },
      querySelectorAll() { return []; },
    },
    Views: {
      async old(el) { await slow; el.innerHTML = "old"; },
      async latest(el) { el.innerHTML = "latest"; },
    },
  };
  vm.createContext(fixture);
  const source = path.join(__dirname, "../../web/js/main.js");
  vm.runInContext(fs.readFileSync(source, "utf8"), fixture);
  const first = vm.runInContext("render()", fixture);
  location.hash = "#/latest";
  const second = vm.runInContext("render()", fixture);
  release();
  await Promise.all([first, second]);
  assert.equal(content.innerHTML, "latest");
  console.log("PASS last route wins when earlier navigation finishes late");
}
verify().catch(error => { console.error(error); process.exitCode = 1; });
