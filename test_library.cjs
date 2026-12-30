const assert = require("node:assert/strict");
const html = require("node:fs").readFileSync("index.html", "utf8");
const index = html.slice(
  html.indexOf("const fields = {"),
  html.indexOf("// End library index"),
);
const labels = { language: "Language", adapter: "Adapter / LoRA" };
const { libraryEntry, searchTerms, searchable } = new Function(
  "labels",
  index + ";return {libraryEntry,searchTerms,searchable}",
)(labels);
const row = {
  id: "Auto",
  kind: "language",
  tags: [],
  runtimes: [],
  files: [{ name: "Qwen-4.1-35B-Q4_K_M.gguf", modified: 123 }],
  size: 8 * 1024 ** 3,
  repo: "Example/Qwen-4.1",
  description: "A long context version",
};
const entry = libraryEntry(row);
assert.equal(entry.name, "Qwen-4.1");
assert.deepEqual(entry.format, ["GGUF"]);
assert.deepEqual(entry.quant, ["Q4_K_M"]);
assert.equal(entry.latest, 123);
assert.equal(entry.source, "Hugging Face");
assert.equal(entry.creator, "Example");
assert.equal(entry.storage, "5 – <15 GiB");
assert(searchable(row, searchTerms('Qwen4.1 Q4-K-M "long context"')));
assert(!searchable(row, searchTerms('"context long"')));
const lora = {
  ...row,
  repo: "",
  civitai: {
    type: "LoRA",
    baseModel: "Wan 2.2",
    name: "Ink",
    creator: "Jérôme",
    trainedWords: ["水墨"],
  },
  files: [{ name: "ink.safetensors" }],
};
assert.equal(libraryEntry(lora).kind, "adapter");
assert.equal(libraryEntry(lora).base, "Wan 2.2");
assert.equal(libraryEntry(lora).source, "Civitai");
assert.deepEqual(libraryEntry(lora).format, ["SafeTensors"]);
assert(searchable(lora, searchTerms("jerome wan2.2 水墨")));
assert(!searchable(lora, searchTerms("jerome wan2.2 anime")));
assert.equal(lora.kind, "language");
assert.equal(libraryEntry({ ...row, id: "LoRA-example" }).kind, "adapter");
assert.equal(
  libraryEntry({ ...row, id: "LoRA-example", kind: "runtime" }).kind,
  "runtime",
);
const linked = {
  ...row,
  repo: "",
  originUrl: "https://github.com/acme/project/releases/tag/v1",
};
assert.equal(libraryEntry(linked).source, "GitHub");
assert(searchable(linked, searchTerms("acme/project")));
assert.equal(
  libraryEntry({ ...linked, originUrl: "https://huggingface.co/acme/project" })
    .source,
  "Hugging Face",
);
assert.equal(
  libraryEntry({ ...linked, originUrl: "https://civitai.red/models/123" })
    .source,
  "Civitai",
);
