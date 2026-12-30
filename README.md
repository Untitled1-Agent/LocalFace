# LocalFace

A small model library for your LAN. Store ordinary files on Unraid, browse the collection in a browser and pull models to other devices. One Docker container. No GPU, database or inference runtime.

## Install on Unraid

Start the array and Docker. Use a trusted private network with a stable server IP, and keep the service off the public internet. The installer uses the existing **models** share or creates one using Unraid defaults. For a particular storage pool or disk policy, create that share first. Reserve enough space for every file you select.

Paste this in the Unraid web terminal after reviewing [install.sh](install.sh). It runs as root.

```bash
curl -fsSL https://raw.githubusercontent.com/Untitled1-Agent/LocalFace/main/install.sh | bash
```

Open the printed address and save the generated admin key. If port 8090 is busy or you use multiple interfaces, replace the final `bash` with `NAS_IP=your-private-IPv4 PORT=8092 bash`, substituting your LAN address.

The container runs as UID 99 and GID 100. Give this account write access to the models share for imports and edits. The installer leaves existing share permissions alone. Keep `/mnt/user/appdata/localface` private. It contains the app and `admin.env` key file.

**Access model** — Anyone who can reach the HTTP port can list and download files. Imports and edits require the admin key. HTTP is unencrypted, including the key in transit. Only allow trusted clients on the network and trusted writers on SMB. Never forward the port to the internet.

## Sign in once

Choose **Sign in** or start adding a model. Enter the admin key from installation. **Remember this browser** is selected by default. It survives restarts and renews automatically while you use the library, with no fixed sign-out date. After 90 days of inactivity, sign in again. Opening or returning to the tab, interacting with it and signed-in actions refresh the session, with disk writes limited to once per hour. Idle background polling does not extend it. When upgrading, old sessions with one day or less remaining keep their original expiry because they cannot be distinguished from temporary sessions. On shared devices uncheck it for a session cookie with a one-day server limit. Use **Admin → Sign out** to revoke this browser immediately. If a session ends while editing, sign in again and retry the action without closing the form.

Bookmark one consistent address, including its port. LocalFace uses a host-bound HttpOnly, SameSite=Strict cookie limited to `/api/localface/`, marked Secure when signing in over HTTPS. Browsers share cookies across ports on the same host, so only use trusted services there. Reverse proxies must preserve the original Host and Origin. No admin key is stored in browser storage by the app. A new admin key invalidates old sessions once the container is recreated with the new environment value.

The hidden `.localface-sessions` directory contains signed expiry records for random device tokens. It is excluded from the library and download endpoints. Discarded sessions can leave small stale records. To revoke all browsers and clear them, stop LocalFace, delete only this directory from the model share, then restart. Keep SMB writes limited to trusted users.

## Check model fit

Use **Settings** to choose the machine running the model. Select Apple silicon unified memory, system RAM for CPU inference, or VRAM for one dedicated GPU. Pick a preset or enter a custom size in GiB. The initial 32 GiB Apple silicon profile is an example. LocalFace does not detect your hardware. Your choice stays in this browser for this server address, or in this tab if browser storage is unavailable.

The estimate updates when you choose files or a version and appears again in model details. Select the profile there to change it without losing your selection. LocalFace sums known weight sizes, including numbered shards and a selected GGUF projector. Multiple alternatives, incomplete sets, archives and direct links without a known size show **Fit unknown**. Downloads are always allowed regardless of this estimate.

The weight budget sets aside 4 GiB for system RAM or unified memory, or 1 GiB for GPU overhead, plus 2 GiB for the runtime and context. **Likely fits** means the weights take less than 85% of that budget. **Tight fit** covers 85% through 100%. **Over budget** leaves less than the estimated overhead. **Weights exceed memory** means the weight files alone exceed the selected capacity. Actual needs depend on how the runtime loads the model, context length, concurrent requests, draft models and other apps. Partial GPU offloading can change the result. The NAS free-space check is separate.

## Fill your library

Choose **Add model** and paste a public Civitai or Hugging Face model URL, `owner/model`, or a direct HTTPS file link. Review the folder, selected files and size, then choose **Download to NAS**. Pasting only requests repository metadata. For a direct link, LocalFace checks the file size during the download. The source menu also offers device uploads, packages and SMB instructions.

- **Hugging Face** — Model pages and `tree/main` folders suggest a version or let you choose one. Paste a `blob/main` or `resolve/main` link for a particular file. A numbered GGUF shard selects the matching set. Other branches and commit URLs are rejected. LocalFace checks that main still matches the preview before importing and verifies published LFS checksums.
- **Expert mode** — Review or change individual files, destination, type, metadata and runtime links. GGUF defaults to the chosen weights. For vision, add the matching projector here. For repository imports of other formats, check the suggested configuration and tokenizer files. A matching local llama.cpp runtime for GGUF or oMLX for MLX Community safetensors is suggested when unique. Test runtime compatibility on the intended device.
- **Direct link** — LocalFace derives names from the URL. Add a publisher checksum or override the filename in Expert mode. Choose **Direct link or package** for manual entry, including URLs without filenames. Avoid links that require a login.

- **Upload from device** — Choose **Add model → Upload from device**. Pick multiple files or a folder including subfolders. Review the selection and new folder name, choose metadata or links, then select **Upload to NAS**. Keep the tab open. Progress and cancel controls stay in the form. Canceled or interrupted uploads must start again. Once the server receives all bytes, it can finish publishing even if you disconnect. Existing folders are never merged. For very large transfers or unsupported browsers use SMB.
- **SMB** — Under **Shares → models**, enable SMB export with **Private** security and give your Unraid user read/write access. Connect via Finder with `smb://NAS-IP/models` or Windows File Explorer with `\\NAS-IP\models`. Copy one directory per model. The visible page checks for updates every 15 seconds. Use a leading dot on the folder until a large transfer finishes, then rename it.

**Free space** — LocalFace checks the models share for the selected files plus 64 MiB of headroom before uploading or downloading. For direct links and missing file sizes it checks the response length when available, otherwise each incoming chunk. It checks again during long transfers and before publishing. Failed transfers discard the staged files. This is a check, not a reservation. Unraid can report enough space across the share while a single disk or pool fills up. Check the share’s allocation rules and minimum free space, and ensure the largest file fits on its destination disk. Files copied directly over SMB bypass these checks.

LocalFace skips hidden paths, symlinks, and files ending in `.part`, `.tmp` or `.crdownload`. Reserve `.localface.json` for descriptions and the `.localface-import-*` namespace for temporary imports. Interrupted imports are discarded on restart. One import runs at a time. Choose a new folder for each version to avoid overwriting existing models. Manage deletion through SMB.

## Find and describe models

Open the source link next to a model, LoRA or runtime to read its original description, release notes and license. On a phone, expand the entry first. For manually copied files, use **Edit details → Original source link** to supply a public Hugging Face, Civitai, GitHub or Abliterated Models link. Source links are visible to library readers. Never paste passwords or access tokens. An uploaded file’s source is a reference only. LocalFace tracks verified imports separately.

To permanently remove a shared model, expand it and choose **Delete from NAS** below the files. Sign in as an administrator and confirm the folder and size. This removes the NAS folder for everyone. Mac copies and separate runtime folders stay in place. Finish transfers and unlink any models that use this folder first.

Search across names, descriptions, filenames, repository IDs, linked folders and metadata. **Filters** shows the available values and counts for each group. Pick several options in a group to match any of them. Combine groups to narrow the results. For example, choose **Input → Image** and **Output → Text**. Counts reflect the search and other groups. Click an active chip to remove one filter or **Clear all** to start over.

Expand an entry to see its capabilities and tags. Click a chip to filter the library. In **Edit details → Capabilities & tags**, select multiple inputs and outputs, enter the original producer and any separate quantizer, and add your own tags. Language, speech and selected public model cards have offline defaults. Confirm model capabilities against the actual files and runtime, especially for image and video inputs.

Hugging Face imports save suggestions from the task, tags and model card. For older repository imports, use **Suggest from Hugging Face** to request current public information and review it before saving. LocalFace skips previously saved fields, including explicitly cleared ones. Ordinary browsing stays offline. An uploader may only have converted someone else's model, so producer is left blank when unclear.

License and openness are independent. Use an SPDX identifier or the exact custom license name. Public availability alone does not establish an open-source release. Check the original terms for your revision before use. The Piper voice presets leave license unknown because a dataset license alone does not establish the terms of a voice model.

## Civitai

The regular Unraid update includes authenticated Studio lookups for image and video generation data, model versions, verified SafeTensors, SFT, GGUF checkpoint and tensor-only PyTorch transfers and scanned JSON or ZIP workflows up to 5 MiB. An exact image or video ID requests metadata across the ratings available to the account. Studio controls media previews separately. Sign in to Studio with LocalFace and configure the account for each site below. Existing keys survive updates. Studio uses the matching site's account through an administrator session. A configured key does not guarantee that a creator published their workflow or that Civitai returns it.

Studio can request the separate Generation Data resource list for an image or video on either site. The NAS sends the configured key only to the matching site. If the site denies media read access or omits credits, Studio can still use the standard media record. No browser cookies or additional credentials are required by LocalFace.

Paste a model page from `civitai.com` or `civitai.red`, for example `https://civitai.com/models/123/name` with an optional `?modelVersionId=456`, a `/model-versions/456` link or an `/api/download/models/456?fileId=789` link. Without a version, the preview starts with the first public version listed by Civitai. Change it in the version selector. With multiple matching weight files, select one. The download link filters `type=Model`, `format`, `size` and `fp` are respected. LocalFace checks that the preview is current before downloading and verifies the selected file's size and SHA-256. Only public model files with both values are supported. Never paste credentials in a link.

**Downloads that require an account.** Create an API key in your Civitai account settings. Use the narrowest permissions available for model downloads. On an existing NAS, update LocalFace first. Run this in the Unraid web console.

```bash
curl -fsSL https://raw.githubusercontent.com/Untitled1-Agent/LocalFace/main/install.sh | bash -s -- --civitai
```

Choose `com`, `red` or explicitly `both`, then paste the API key at the hidden prompt. For separate keys, run once per domain. Open **Admin → Civitai downloads and Studio metadata** to see which sites have a key. The status shows presence only. Retry your model link to check access. LocalFace sends a bearer header on the first HTTPS request for each model, version and file on the selected site. Redirects and ordinary direct links receive no key. This supports sign-in requirements on published, downloadable public versions. Paid access, private versions and generation-only restrictions still apply. LocalFace never buys content.

Run the command again to rotate a key. Append `com --remove`, `red --remove` or `both --remove` after `--civitai` to remove local access. Changes apply to new requests without restarting. Revoke a compromised key at Civitai. Keep the NAS appdata share and backups private. The original installer uses `appdata/localface/web/.civitai.com.key` and `.civitai.red.key`, readable by UID 99 (mode 0400). Other trusted processes with that UID and filesystem access can read them. Every LocalFace administrator can request downloads. LAN readers can access saved models and metadata.

**Already have the file?** Choose **Upload file instead** in the preview or on a failed transfer. For a restricted download with public file metadata, choose **Upload this file**. Pick a copy you have permission to use. LocalFace keeps the selected folder, type, tags and runtime links. The server rechecks the public version and file ID, compares the byte count and SHA-256, then saves under the original filename. A mismatch leaves the library unchanged.

If Civitai cannot return a usable preview, choose **Upload file instead** or open **Upload from device** directly. Add an optional Civitai link, choose the model type and add tags under **Capabilities & tags**. The resulting link is labeled **Unverified source**. Only the model, version and file IDs from the link are retained. User-supplied metadata cannot establish a file match.

For matched files, the source link, creator, resource type, base model, version, file ID, digest, trigger words and available usage flags stay with the model through edits. Tags and triggers are searchable. LocalFace preserves available model and LoRA creator notes. Studio can cache selected example media in the library. A usage flag does not establish a license. Check the creator's current terms and the base model's license before reuse. Civitai adapters require a compatible base model. Checkpoints default to image generation unless a known video family is recognized. Review the type, inputs and runtime suggestions in Expert mode. LocalFace does not execute downloaded files.

For API imports, send authenticated `POST /api/preview` with `{"civitai":"https://civitai.com/models/123"}`. Review `versions`, `civitai` and `files`. To change versions, preview the link again with `modelVersionId`. Send `POST /api/import` with a new folder `id`, the same `civitai` link, the preview's `revision` and one numeric `fileId` from `files[].id`. Track `/api/status` as for other imports. Use the local Hub ID when downloading these models from the NAS.

## Image and video generation

Paste a public Hugging Face model link as usual. LocalFace uses the model's task and tags to distinguish generators, adapters and vision models that return text. For uploads, direct links or edits, choose **Image generation**, **Video generation** or **Adapter / LoRA** under **Library type**. Use **Generation task** for text or image inputs and video transformations. Adjust inputs, outputs, license and searchable tags in **Capabilities & tags**. SMB folders can use the prefixes `Image-`, `Video-` and `Adapter-`.

For a [Diffusers pipeline](https://huggingface.co/docs/diffusers/using-diffusers/loading), check the proposed bundle under **Expert mode**. LocalFace groups common component folders, keeps model indexes, scheduler and tokenizer files, prefers SafeTensors and separates common precision variants. A file link still selects that file or its shard set. Check custom layouts against the publisher's instructions. An adapter needs its matching base model. Memory fit depends on the complete workflow, resolution, frame count and offloading.

**Runtimes → Add runtime → ComfyUI** stores the Apple silicon [Comfy Desktop 1.4.0 installer](https://github.com/Comfy-Org/Comfy-Desktop/releases/tag/v1.4.0) from the project's [official distribution channel](https://github.com/Comfy-Org/Comfy-Desktop#download). The preset pins the arm64 DMG's size and SHA-256. **First launch requires internet** to [install ComfyUI and dependencies](https://docs.comfy.org/installation/desktop/install). Prepare your workflows, nodes and supporting models before going offline. A unique local ComfyUI runtime can be suggested for generators. Verify the pairing and folder layout yourself. Some Diffusers pipelines need conversion or a different runtime. You can link another runtime manually.

## Keep newer runtime packages alongside existing ones

Open **Runtimes → Runtime updates**. Sign in and choose **Check now** to check all supported engines and download eligible updates, or **Enable daily checks** to repeat this automatically. Daily checks start on the next minute tick if due and run 24 hours after the last completed check. A busy import defers the scheduled check. A manual check during a transfer gives a retry message.

- LocalFace checks the official GitHub releases for [Splash](https://github.com/incoai/splash/releases), [oMLX](https://github.com/jundot/omlx/releases), [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx/releases) and [llama.cpp](https://github.com/ggml-org/llama.cpp/releases). It reads the latest release, or the highest stable version among sherpa-onnx’s six recent releases to exclude nightly builds and model bundles. The panel reports skipped builds, including prereleases, unfamiliar asset names and missing digests. ComfyUI Desktop remains a manual preset.
- Each eligible Apple silicon package must be newer than the bundled preset, at most 1 GiB and match the official asset URL, byte count and SHA-256. LocalFace stages it in a new versioned folder under the usual storage checks. Updates continue regardless of how many versions you already have. Check available disk space regularly. Without paired Studio reports, older packages accumulate.
- The panel shows the latest check, release link and checksum when available. This verifies the transferred bytes at check time. Test the new runtime on your Mac before switching. LocalFace never executes packages or changes existing model links. Keep your working version as a fallback. Clients should independently validate each candidate against official metadata before using it, even when a folder name matches.
- Daily checks default to off. The signed setting and last report live in the hidden `.localface-updates` file. Rotating the admin key invalidates the saved setting at restart. Re-enable it if desired.

### Protect working versions with Studio

In **Runtimes → Runtime updates**, select **Pair Studio**. Copy the token into Studio settings on one Mac. Use a separate token for each Mac. It can report successful runtime versions only. It cannot change settings, import files or run a cleanup. **Revoke** removes a pairing and releases its version protections. Use a trusted LAN, as HTTP carries the pairing token in clear text.

Choose **Keep two** (default) or **Keep one** working version per engine and task. After every paired device has reported a recognized success, successful release checks can retire old automatic downloads of that engine. LocalFace protects the newest version and the combined working versions across all paired Macs. For an engine a paired Mac has never successfully used, the newest one or two prior updates remain as fallbacks. Stale or unpaired Macs do not send new information, so pair each Mac before relying on its history.

Only packages recorded during a verified automatic or **Check now** download by this release are managed. Presets, older untracked folders, manually imported files, SMB additions, edited packages, model links and offline kits are excluded. An unreadable card, unverified newest folder or invalid retention state can pause cleanup without blocking downloads. LocalFace checks file identity, metadata and checksums before retiring a package. Avoid editing runtime folders during checks. Interrupted retirement can leave a hidden `.localface-retire-*` folder to inspect manually.

The signed `.localface-retention` file stores download provenance, preferences, hashed device credentials and the last two successes per device, engine and task. Rotating the admin key invalidates this file. With the container stopped, archive the invalid file outside the share before pairing again. Existing packages become unmanaged. No model names, prompts or outputs are required.

## Build an offline Mac kit

**Models** holds weights, generators, adapters, draft models and speech models. **Runtimes** holds the tools that open them. LocalFace serves the files. Your Mac runs them.

1. With internet access, open **Runtimes → Add runtime**. Select just the Apple silicon packages you want, or add a custom HTTPS URL. The presets include llama.cpp, Splash, oMLX and sherpa-onnx. Manual presets download only after confirmation. For SMB, prefix each runtime folder with `Runtime-`.
2. From **Models**, expand a model and choose **Edit details** to set its type, link one or more runtimes and optionally select a draft. The runtime view links back to the models that use it. Suggestions for recognized folder names are editable. A link records your intended pairing, not a compatibility guarantee.
3. For speech, choose **Models → Add model → Direct link or package** and select Whisper Turbo for speech to text or a Piper voice for text to speech. Store the sherpa-onnx runtime once for both. SMB folders starting with `STT-` and `TTS-` also appear in the corresponding filters.
4. Before disconnecting, verify every required file is present. For GGUF, include all numbered shards and, for vision, the matching projector. For Splash, add its DFlash2 folder, including config, indexes and all weights. For MLX, include configuration and tokenizer files. Check each release's OS and memory requirements and test on the target machine.

On a Mac already set up and connected to the NAS, open LocalFace. Expand one model, choose **Get offline copy instructions**, select a runtime and review the included folders. Download the restore script. Inspect it, then use Terminal to run it with the actual filename.

```bash
bash ~/Downloads/LocalFace.sh
```

The script uses macOS tools and the NAS address you visited. It fetches only the listed folders, resumes partial transfers and checks SHA-256 against the [preset digest](packages.json) for recognized packages or the NAS copy for other files. Hashing large files can take several minutes. Only use a trusted network. Checksums delivered over the same HTTP connection do not authenticate the server.

The files and a plain-text setup guide are saved under `~/LocalFace`. Follow the guide manually. LocalFace never executes a downloaded model or runtime. Keep normal macOS protections enabled. Device activation, first-launch security checks, licensing and some third-party runtimes may require internet. Test the actual setup before relying on it offline. Custom runtimes need their own instructions.

Scripts reference the selected files by path. Keep the NAS address and folders unchanged during recovery. If verification fails, inspect and move aside the conflicting file or partial transfer and run the script again. Matching files are reused.

## Connect a Hugging Face download client

Expand a model and choose **Connect app** for the endpoint, repository ID and a pinned command for macOS/Linux, Windows PowerShell or Python. The **Hub endpoint** link below the library also shows the URL. Use your server's address, including `/hf`, as the client's custom **Hub download URL**. Leave the token empty. Use trusted LAN clients that allow HTTP.

Replace the sample ID with the **Local repository ID** shown for your folder. Run this in the directory where you want the client cache.

```bash
HF_ENDPOINT=http://NAS-IP:8090/hf HF_HUB_DISABLE_IMPLICIT_TOKEN=1 HF_HUB_CACHE=.localface-cache hf download localface/example-0123456789
```

```python
from huggingface_hub import HfApi, snapshot_download

endpoint = "http://NAS-IP:8090/hf"
hub = HfApi(endpoint=endpoint, token=False)
for model in hub.list_models():
    print(model.id, model.sha)

folder = snapshot_download("localface/example-0123456789",
                           endpoint=endpoint, token=False,
                           cache_dir=".localface-cache")
```

Set environment variables before starting the process. Use a separate cache per server because clients can reuse previously downloaded files, even when a server returns a miss. [Disable implicit token sending](https://huggingface.co/docs/huggingface_hub/en/package_reference/environment_variables#hfhubdisableimplicittoken) and never pass a real Hugging Face token or the LocalFace admin key. The server ignores authorization on these read-only routes. Client telemetry and update checks are independent of LocalFace.

- **Repository IDs** — Every non-runtime folder has a stable local ID until renamed. A valid original two-part Hugging Face ID also works when exactly one folder claims it. Duplicate IDs require the local IDs. The `localface/` namespace is reserved. The native `/api/models` response exposes `hub.id`, `hub.localId` and `hub.sha`.
- **Snapshots** — Only the locally stored files are listed, even for a partial import. There is no upstream fallback. Missing files need a separate import or SMB copy. Supported revisions are `main` and the current 40-character local snapshot ID. This ID and file ETags track names and filesystem metadata, not content checksums or upstream Git history. Changing or moving files can invalidate previous pins. Keep folders unchanged during transfers.
- **Metadata** — The Hub list and model info reflect the latest saved tags and offline suggestions. A known license appears in `cardData.license` and as a lowercase `license:` tag. The license field determines this tag, even when a custom tag uses that prefix. Speech types and single recognized task tags provide `pipeline_tag`. Otherwise it stays unset. Try `hub.list_models(filter=["multimodal", "license:apache-2.0"])` to require both tags, or `hub.list_models(pipeline_tag="text-to-speech")`. Tag filters ignore case. Metadata edits appear on the next request without changing the file revision.
- **Compatibility** — Supports Hub model listing and basic author/search filters, model info, refs, directory trees, paths-info, file existence, HEAD, GET, single ranges and snapshots. No writes, datasets, Spaces, Git, Xet, gated access, hosted inference or arbitrary Hub features. Some clients hardcode their own domains or require HTTPS. The native JSON API remains at `/api/models`.

### Run a GGUF with llama.cpp and connect Hermes

Use a compatible chat model, its actual GGUF filename and a build of llama.cpp that supports custom Hub endpoints. Start the server on the computer running Hermes. Ensure that no Hugging Face credentials are configured for that process. If set, `MODEL_ENDPOINT` takes precedence in llama.cpp.

```bash
env -u MODEL_ENDPOINT -u HF_TOKEN HF_ENDPOINT=http://NAS-IP:8090/hf \
  llama-server --host 127.0.0.1 --port 8080 \
  -hf localface/example-0123456789 -hff model.gguf --alias local-chat
```

In [Hermes provider settings](https://hermes-agent.nousresearch.com/docs/user-guide/configuration/), select a custom OpenAI-compatible provider with base URL `http://127.0.0.1:8080/v1` and model `local-chat`. LocalFace supplies files and llama-server answers chat requests. For agent workflows choose a model with suitable tool-calling support.

## Download from another device

Search the library, expand a model, then click a filename or **Copy link**. For assistants and scripts, use the JSON API. Replace the sample host and filenames.

```bash
base=http://NAS-IP:8090
curl -fsS "$base/api/models?q=quill"
curl -fC - -o weights.gguf "$base/files/Quill/weights.gguf"
```

Use the URL returned in each file's `url` field, prefixed with the server address. The file route supports HEAD and single byte ranges for resumable LAN transfers. Keep filenames immutable during downloads. A model directory can contain arbitrary nested files.

| Method and route | Purpose |
| --- | --- |
| GET /api/models | List model directories with file URLs, optional search via q |
| GET /api/updates | Daily setting, retention count, paired count, check time, running status and last results |
| POST /api/updates | Admin only. Send `{"enabled":true}` or `{"enabled":false}` to configure the schedule, or `{"check":true}` to start a check and save eligible packages. Set `{"keep":1}` or `{"keep":2}` separately |
| POST /api/runtime-pair | Admin only. Send `{"name":"Studio"}` to issue a token displayed once. Up to 16 pairings |
| POST /api/runtime-devices | Admin only. Send `{}` to see device IDs and last success times |
| POST /api/runtime-revoke | Admin only. Send `{"device":"ID"}` |
| POST /api/runtime-report | Send the scoped `X-LocalFace-Runtime` token with `{"seq":1,"results":[{"mode":"chat","id":"Runtime-Splash-1.9.0","sha":"<64 lowercase hex characters>"}]}`. Up to 64 successes in chronological order, 16 KiB total. Increment the sequence per batch. Retrying an identical batch returns its acknowledgement. Unknown versions are counted under `ignored`. Older servers without this endpoint require an upgrade |
| GET /api/packages | Optional Apple silicon presets |
| GET /api/guide?id=ID&runtime=RUNTIME&draft=1 | Local setup steps for the selected linked folders |
| GET /restore.sh?id=ID&runtime=RUNTIME&draft=1 | Download a transfer script. Omit runtime or draft to skip them |
| GET /sha256/ID/FILE | SHA-256 digest of one stored file. The first request for a manually copied file may require reading the entire file |
| POST /api/origin | Admin only. Supply a folder `id`, a current file `oid` and an `originUrl` to fill a missing source. Existing links remain unchanged. An optional `originRevision` records a Hugging Face commit |
| GET /api/status | Inspect current or last import |
| POST /api/civitai | Admin only. Send `{}` for `com` and `red` configuration booleans. Keys are managed in the console only |
| POST /api/preview | Send repo to list available files and revision |
| POST /api/import | Send id, repo, revision and files (array of paths), or id, url, filename and optional sha256 |
| POST /api/edit | Send id and the fields to change |

Model records expose the public `originUrl` when known and `fileHashes` keyed by filename. LocalFace computes digests while importing or uploading. The server keeps a signed cache in the library root at `.localface-hashes`. Changing a file, replacing it, or rotating the admin key invalidates the corresponding cached hashes. Missing hashes can be recalculated via the SHA-256 endpoint.

Metadata fields on model records are optional on import and edit. Omitted values remain unchanged. Clear text with `""`, lists with `[]`, and openness with `unknown`. The read-only `savedFields` list distinguishes stored metadata from defaults.

| Field | Values |
| --- | --- |
| inputs, outputs | Arrays containing text, image, audio, video, code, document, embeddings, 3d or other |
| producer, quantizer | Names of up to 120 characters each |
| license | Up to 240 characters |
| openness | unknown, open-weights, open-source or restricted |
| tags | Up to 32 strings of up to 80 characters each, without commas |

Use these fields as case-insensitive query parameters on `GET /api/models`. Repeat a key for alternatives. For example, `/api/models?inputs=image&inputs=video&outputs=text&tags=research` finds research models that accept image or video and produce text.

Model records also expose `kind` (language, image, video, adapter, draft, stt, tts, runtime or other), `runtimes` (a list of folder IDs) and `draft` (one folder ID or an empty string). These optional fields are accepted on import and edit. URL-encode IDs in links.

To preflight a transfer, send authenticated `POST /api/space` with `{"bytes":123456}`. Success returns `needed` (including headroom) and `available` in bytes. Storage shortages and unavailable capacity return HTTP 507 here and on uploads. Asynchronous import failures appear under `/api/status`. Server checks apply even if the client skips preflight.

Administrative API requests use the `X-Admin-Key` header and JSON except for `POST /api/upload`. This streaming route takes a fixed Content-Length with an eight-digit zero-padded ASCII manifest byte count, a UTF-8 JSON manifest, then each file's bytes in order. Supply a new folder `id`, a `files` array of objects containing relative `name` and integer byte `size`, and optional metadata as for import. Limits are 10,000 files and a 1 MiB manifest. The server stages transfers outside visible library entries and publishes the folder after completion. One upload or import runs at a time.

Use the standard authenticated upload frame. For one matched file, include the same `civitai` URL, `revision` from preview and selected numeric `fileId` used for import. A preview with `uploadOnly: true` permits matching a local copy only. For an optional unverified source, send `civiSource` as a URL instead of those three fields. This path makes no Civitai requests and produces a separate `civiSource` string in the catalog.

The API uses a local folder ID. It does not intercept Hugging Face client requests or support private repositories.

## Manage in Unraid

Refresh **Docker** after installation. Click the green LocalFace icon for **WebUI** or **Edit**. Unraid stores your local template in `/boot/config/plugins/dockerMan/templates-user/my-localface.xml`. This is a private Docker template on your server. It takes no additional container or plugin.

- **Model library** sets the host folder mounted at `/models`. Changing it switches libraries without moving files.
- **Advanced View → Extra Parameters** contains `--publish LAN-IP:8090:8090/tcp`. Change only the first port to select a new host port. Keep the LAN address, the final container port, and all other arguments intact. Keep **Bridge** networking. On multi-interface systems, set **WebUI** to the chosen LAN IP in place of `[IP]` if necessary.
- **Application files** points to the installed code. The key stays in `admin.env`. Keep that file and the matching `--env-file` argument. Unraid's image update checks cover the Python runtime only.

### Existing installations and recovery

**Moving from an older installation without a template?** Let downloads finish. Note any custom IP and port, then stop and remove only the `localface` container. Keep both appdata and models. Run the same install command with your original IP and port if customized. It reuses your admin key and existing models.

**Already have the template?** The installer stops before overwriting it. To restore a removed container with your saved settings, use **Docker → Add Container**, pick the saved `localface` template and apply it. The appdata directory must still contain the application and key.

### Upgrade the running application

Let transfers finish and leave the original `localface` container running. Avoid starting any new imports. Run this command in the Unraid web console.

```bash
curl -fsSL https://raw.githubusercontent.com/Untitled1-Agent/LocalFace/main/install.sh | bash -s -- --update
```

This checks for the original application mount and idle importer, backs up the app files, refreshes them and restarts the same container. It keeps your admin key, template, models and custom port. If the startup check fails, the installer attempts to restore the previous files. If interrupted, copy the files from the printed backup folder to `appdata/localface/web` and restart the container.

Check `docker logs localface` if startup fails. To uninstall, remove the container and optionally its saved template and LocalFace appdata folder. The share remains.

The service uses Python 3.13 and its standard library. Run `python3 -m unittest -v` for local tests. Install `huggingface_hub` in the test environment to include the optional SDK integration test. [MIT license](LICENSE).

## Optional Studio downloads through the NAS

Update LocalFace first. These options apply to Studio’s Chat model importer when the NAS is the download destination. The importer supports Hugging Face model links and repository choices from Abliterated Models cards. Public downloads work without a Hugging Face account. Review each model’s terms before installing. [Gated models](https://huggingface.co/docs/hub/models-gated) require a signed-in request on the Hugging Face model page and approval for that same account.

Review [setup-downloads.sh](setup-downloads.sh) before using it as root in the Unraid console. Run only the commands for the options you need. Enter credentials at the prompts. Keep the appdata directory and its backups private.

**Hugging Face account** — Enter a read token with access to the intended repositories. Trusted Studio users can use the configured account to add approved files to the shared library. Anyone who can reach the library can download those files. Check the license allows sharing with those users. Replace `hf` with `hf-remove` to remove the token.

```bash
curl -fsSL https://raw.githubusercontent.com/Untitled1-Agent/LocalFace/main/setup-downloads.sh | bash -s -- hf
```

**Private Internet Access** — Enter your PIA VPN username and password.

```bash
curl -fsSL https://raw.githubusercontent.com/Untitled1-Agent/LocalFace/main/setup-downloads.sh | bash -s -- pia
```

**Mullvad** — Use the IPv4 address including `/32` and private key from a dedicated Mullvad WireGuard configuration.

```bash
curl -fsSL https://raw.githubusercontent.com/Untitled1-Agent/LocalFace/main/setup-downloads.sh | bash -s -- mullvad
```

Each VPN needs TUN and creates a [Gluetun](https://github.com/qdm12/gluetun/releases/tag/v3.41.4) container with NET_ADMIN, [read-only credential files](https://github.com/qdm12/gluetun-wiki/blob/main/setup/advanced/docker-secrets.md) and a proxy on the `localface-downloads` Docker network. Keep other containers off this network. The helper publishes no proxy ports. Select the healthy provider in Studio before previewing the link. If the route is unavailable, the request fails. VPN routing covers the selected model previews and downloads only. Other traffic, including Civitai, keeps its usual route. A VPN cannot guarantee anonymity, especially when using an account.

Regular LocalFace updates preserve the token and Docker connections. If you recreate the LocalFace container, reconnect it with `docker network connect localface-downloads localface`. Check `localface-pia` or `localface-mullvad` in Docker if setup times out. The helper leaves existing provider containers in place.

### Model and LoRA details

Expand a Civitai model or LoRA and choose **Examples & details** to open its gallery, trigger words, formatted description and version notes. Sign in to view the gallery. LocalFace stores these details by site and version in `.localface-guides` on the models share. **Refresh from Civitai** updates them explicitly. A background worker fills missing entries for existing and newly imported models and LoRAs, using the configured account for each site. Studio can reuse these files and keep a local cache.

The worker saves up to 16 public examples per version. Images can be up to 16 MiB and videos up to 48 MiB. Signed query links are excluded and media hosts receive no account credentials. To reclaim preview storage, remove only the `.media` files in `.localface-guides`. LocalFace can fetch missing examples again on startup or when a guide opens. Download permissions and file availability are checked separately.
