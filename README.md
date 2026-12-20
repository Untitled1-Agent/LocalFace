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

## Fill your library

- **Hugging Face** — Click **Add model**, enter the admin key, enter a public `owner/model` and preview the files. Select only the weights you need or include the tokenizer, config and other files for a full model. Review the total before downloading. The service uses the selected revision and verifies provided LFS checksums.
- **Direct link** — Choose a public HTTPS file URL, a filename and a new folder name. Include the publisher's SHA-256 if available. Avoid links that require a login.
- **SMB** — Under **Shares → models**, enable SMB export with **Private** security and give your Unraid user read/write access. Connect via Finder with `smb://NAS-IP/models` or Windows File Explorer with `\\NAS-IP\models`. Copy one directory per model. The visible page checks for updates every 15 seconds. Use a leading dot on the folder until a large transfer finishes, then rename it.

LocalFace skips hidden paths, symlinks, and files ending in `.part`, `.tmp` or `.crdownload`. Reserve `.localface.json` for descriptions and the `.localface-import-*` namespace for temporary imports. Interrupted imports are discarded on restart. One import runs at a time. Choose a new folder for each version to avoid overwriting existing models. Manage deletion through SMB.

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
| GET /api/status | Inspect current or last import |
| POST /api/preview | Send repo to list available files and revision |
| POST /api/import | Send id, repo, revision and files (array of paths), or id, url, filename and optional sha256 |
| POST /api/edit | Send id, title and description |

POST requests take JSON and the `X-Admin-Key` header. The API uses a local folder ID. It does not intercept Hugging Face client requests or support private repositories.

## Maintenance

Check `docker logs localface` if startup fails. To update, let imports finish, stop and remove only the LocalFace container from Unraid's Docker tab, then run the installer again. Keep the models and appdata directories. To uninstall, remove the container and optionally the LocalFace appdata folder. The share remains.

The service uses Python 3.13 and its standard library. Run `python3 -m unittest -v` for local tests. [MIT license](LICENSE).
