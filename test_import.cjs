const assert = require("node:assert/strict");
const html = require("node:fs").readFileSync("index.html", "utf8");
// Run the actual production helpers without a browser or external dependencies.
const source = html.slice(
  html.indexOf("function modelSource("),
  html.indexOf("// End import planning"),
);
const { modelSource, importChoices, suggestedFolder, mediaKind } = new Function(
  source + "\nreturn {modelSource, importChoices, suggestedFolder,mediaKind}",
)();
const root = "https://huggingface.co/example/Demo";
const repo = { repo: "example/Demo" };
assert.deepEqual(modelSource("example/Demo"), repo);
assert.deepEqual(modelSource(root + "/?download=true"), repo);
assert.deepEqual(modelSource("https://hf.co/example/Demo/tree/main/FP16/"), {
  ...repo,
  prefix: "FP16/",
});
for (const type of ["blob", "resolve"]) {
  assert.deepEqual(
    modelSource(root + "/" + type + "/main/sub/A%20B.gguf?download=true"),
    { ...repo, file: "sub/A B.gguf" },
  );
}
const direct = "https://example.org/a%20file.gguf?download=1&value=2";
assert.deepEqual(modelSource(direct + "#files"), {
  url: direct,
  filename: "a file.gguf",
});
for (const invalid of [
  "http://example.org/file",
  "https://user@example.org/file",
  root + "/resolve/dev/model.gguf",
  root + "/tree/abc123",
  root + "/blob/main/../bad",
  root + "?revision=test",
  root + "/blob/main/sub%2Ffile",
  "https://huggingface.co/spaces/example/demo",
  "https://example.org/a%2Fb",
]) {
  assert.throws(() => modelSource(invalid), Error, invalid);
}
const files = (names) => names.map((name) => ({ name, size: 1 }));
const shards = ["Q4/A-00001-of-00002.gguf", "Q4/A-00002-of-00002.gguf"];
const mixed = files([
  ...shards,
  "Q8/A.gguf",
  "config.json",
  "model.safetensors",
  "pytorch_model.bin",
  "onnx/model.onnx",
  "tokenizer.json",
  "README.md",
]);
const plans = importChoices(repo, mixed);
assert.equal(plans.length, 5);
assert.deepEqual(plans[0].files, files(shards));
assert.deepEqual(
  plans[2].files,
  files(["model.safetensors", "config.json", "tokenizer.json"]),
);
assert.deepEqual(importChoices({ ...repo, prefix: "Q4/" }, mixed), [plans[0]]);
assert.deepEqual(importChoices({ ...repo, file: shards[1] }, mixed), [
  plans[0],
]);
assert.deepEqual(
  importChoices({ ...repo, file: "config.json" }, mixed)[0].files,
  files(["config.json"]),
);
assert.throws(() => importChoices({ ...repo, file: "missing" }, mixed), /main/);
assert.throws(
  () => importChoices({ ...repo, file: shards[1] }, mixed.slice(1)),
  /missing shards/,
);
assert.deepEqual(importChoices(repo, files(shards.slice(1))), []);
assert.equal(
  suggestedFolder("Demo", [{ id: "demo" }, { id: "Demo-2" }]),
  "Demo-3",
);

const components = files([
  "model_index.json",
  "unet/diffusion_pytorch_model.safetensors",
  "unet/diffusion_pytorch_model.fp16.safetensors",
  "vae/diffusion_pytorch_model.safetensors",
  "text_encoder/model.safetensors",
  "text_encoder/pytorch_model.bin",
  "scheduler/scheduler_config.json",
  "tokenizer/vocab.json",
  "tokenizer/merges.txt",
  "unet/config.json",
  "preview.png",
]);
const pipelines = importChoices(repo, components);
assert.equal(pipelines.length, 2);
for (const plan of pipelines) {
  assert.equal(plan.files.length, 8);
  assert.equal(
    plan.files.filter((f) => f.name.startsWith("unet/diffusion")).length,
    1,
  );
  assert.equal(
    plan.files.some((f) => f.name.endsWith(".bin")),
    false,
  );
  assert.ok(plan.files.includes(components[7]));
}
assert.deepEqual(
  importChoices({ ...repo, file: components[3].name }, components)[0].files,
  [components[3]],
);
assert.equal(mediaKind(["image-text-to-text", "text-to-image"], []), "");
assert.equal(mediaKind(["image-to-video", "diffusers"], components), "video");
assert.equal(mediaKind(["text-to-image", "lora"], []), "adapter");
assert.equal(mediaKind(["text-to-image"], components), "image");

for (const path of [
  "models/123/name?modelVersionId=8",
  "api/download/models/8?fileId=7",
  "model-versions/8",
  "api/v1/model-versions/8",
  "api/download/models/8?type=Model&format=SafeTensor&size=full&fp=fp16",
]) {
  const url = "https://civitai.com/" + path;
  assert.deepEqual(modelSource(url), { civitai: url });
}
for (const path of [
  "models/123?token=secret",
  "models/8?fileId=1&fileId=2",
  "models/8?key=test",
  "unknown/8",
]) {
  assert.throws(() => modelSource("https://civitai.com/" + path), /tokens/);
}
assert.deepEqual(
  modelSource(
    "https://www.civitai.com/models/3/sky?modelVersionId=22&utm_medium=share#sample",
  ),
  { civitai: "https://civitai.com/models/3/sky?modelVersionId=22" },
);
for (const path of [
  "models/7?modelVersionId=secret",
  "models/8?fileId=0",
  "api/download/models/1?modelVersionId=3",
  "models/1?utm_source=share&token=secret",
]) {
  assert.throws(() => modelSource("https://civitai.com/" + path), /tokens/);
}
for (const path of [
  "models/123?modelVersionId=22",
  "api/download/models/22?fileId=25",
  "model-versions/22",
]) {
  const url = "https://civitai.red/" + path;
  assert.deepEqual(modelSource(url), { civitai: url });
  assert.deepEqual(modelSource("https://www.civitai.red/" + path), {
    civitai: url,
  });
}
for (const url of [
  "https://civitai.red/models/2?token=sample",
  "https://api.civitai.red/models/2",
  "https://civitai.red/api/download/models/25?auth=sample",
]) {
  assert.throws(() => modelSource(url), /tokens/);
}
