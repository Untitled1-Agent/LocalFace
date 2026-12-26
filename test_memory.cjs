const assert = require("node:assert/strict");
const html = require("node:fs").readFileSync("index.html", "utf8");
const source = html.slice(
  html.indexOf("// Memory estimate helpers"),
  html.indexOf("// End memory estimate helpers"),
);
const { estimateMemory, memoryBudget, validMachine, defaultMachine } =
  new Function(
    source +
      "\nreturn {estimateMemory, memoryBudget, validMachine, defaultMachine}",
  )();
const GiB = 1024 ** 3;
const weight = (n, name = "Q4.gguf") => ({ name, size: Math.ceil(n * GiB) });
const estimate = (files, profile = defaultMachine) =>
  estimateMemory(files, profile);
for (const [size, state] of [
  [12, "fits"],
  [23, "tight"],
  [26, "tight"],
  [27, "over"],
  [32, "over"],
  [33, "exceeds"],
]) {
  assert.equal(estimate([weight(size), weight(30, "notes.txt")]).state, state);
}
assert.equal(estimate([weight(22.1)]).state, "tight");
assert.equal(memoryBudget(defaultMachine).budget, 26);
assert.equal(memoryBudget({ machine: "gpu", capacity: 32 }).budget, 29);
assert.equal(memoryBudget({ machine: "cpu", capacity: 4 }).budget, 0);
assert.equal(
  estimate([weight(12)], { machine: "gpu", capacity: 8 }).state,
  "exceeds",
);
for (const ext of ["gguf", "safetensors", "bin"]) {
  const first = weight(14, "sub/model-00001-of-00002." + ext);
  const second = weight(14, "sub/model-00002-of-00002." + ext);
  assert.equal(estimate([first]).state, "unknown");
  assert.equal(estimate([first, second]).state, "over");
}
assert.equal(
  estimate([weight(23), weight(4, "mmproj-f16.gguf")]).state,
  "over",
);
for (const files of [
  [],
  [weight(1, "model.zip")],
  [weight(20, "config.json")],
  [weight(10), weight(16, "Q8.gguf")],
  [{ name: "model.gguf" }],
  [weight(0)],
  [weight(1, "mmproj.gguf")],
]) {
  assert.equal(estimate(files).state, "unknown");
}
for (const bad of [
  { machine: "cpu", capacity: -1 },
  { machine: "apple", capacity: "32" },
  { machine: "toString", capacity: 32 },
  null,
])
  assert.equal(validMachine(bad), false);
assert.ok(validMachine({ machine: "gpu", capacity: 47 }));
