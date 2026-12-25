# How-to guides

- [Install an inference engine](#install-an-inference-engine)
- [Add a model from Hugging Face](#add-a-model-from-hugging-face)
- [Add a model file you already have](#add-a-model-file-you-already-have)
- [Save start settings as a profile](#save-start-settings-as-a-profile)
- [Use a model from another application](#use-a-model-from-another-application)
- [Switch the GPU between models from a script or an agent](#switch-the-gpu-between-models-from-a-script-or-an-agent)
- [Share the GPU between jobs](#share-the-gpu-between-jobs)
- [Pass extra arguments to an engine](#pass-extra-arguments-to-an-engine)
- [See how models are used](#see-how-models-are-used)
- [Change the theme or the layout](#change-the-theme-or-the-layout)
- [Add an engine that isn't in the catalog](#add-an-engine-that-isnt-in-the-catalog)
- [Move the models folder](#move-the-models-folder)
- [Start the launcher at boot](#start-the-launcher-at-boot)
- [Add a UI language](#add-a-ui-language)
- [Troubleshooting](#troubleshooting)

On the first start, the dashboard says where to begin:

![First start](images/first-run-cyber.png)

## Install an inference engine

**Settings → Inference engines** lists the engines the launcher knows, what they run, and whether your
GPU can run them. **Install** runs the engine's script in the background (estimated size and time on the
button); its log shows in the page. Engines go to `~/llm/<engine>` and are added to `engines.json`.
When a system tool the script needs is missing, the row says which one and gives the command to run
instead of an **Install** button.

No sudo is needed: engines are built against a CUDA toolkit made of NVIDIA's pip wheels. The system tools
for builds are the only prerequisite: `sudo apt install git cmake ninja-build build-essential`. The Vulkan
build of llama.cpp (AMD, Intel) also needs the Vulkan and SPIR-V headers and `glslc`:
`sudo apt install libvulkan-dev spirv-headers glslc` (Arch: `vulkan-headers spirv-headers shaderc`).

**Update** on an installed engine runs its script again (pull and rebuild).

![The engine catalog](images/engines-cyber.png)

## Add a model from Hugging Face

1. **Models → Download from Hugging Face**: type a repository, `organization/name`, then **Browse**.
2. Every variant (quantization) gets a verdict computed from your GPU, your installed engines and your free
   disk: runs on the GPU, needs a partial offload, doesn't fit, or needs an engine you don't have. In that
   last case the launcher suggests an engine from the catalog. A text-to-speech model (Qwen3-TTS and the
   like) is served by vLLM-Omni: install it from the suggestion when the verdict asks for it.

![The Hugging Face verdict: an engine to install is suggested](images/hf-tts-verdict-cyber.png)

3. Tick the variants you want and **Download the selection**. The files go to the models folder.
4. In **Library**, **Add as a model** opens the model form with the file and the engine filled in. Pick a
   port, check the params, **Save**.

![The model form, engine and section prefilled](images/model-form-cyber.png)

The model is now on the **Dashboard**: **Start**, and the card shows its state, VRAM, RAM and CPU.

For gated models, accept the license on huggingface.co and start the launcher with `HF_TOKEN` set.

## Add a model file you already have

Copy the file into the models folder (default `~/hominfer_models`): it shows up in **Library**, then
**Add as a model**. Or use **Models → Add a model** and type the file's full path.

Files on a Windows drive (`/mnt/c`, `/mnt/d`) work under WSL but load much slower than files inside
the WSL file system.

## Save start settings as a profile

On a model card, change the params (context, sessions, vision, device…), then **Save profile…** and give it
a name. The profile menu then switches all of them at once. Profiles are stored in `models.json`.

## Use a model from another application

A running card shows the model's API: **Local** (`http://127.0.0.1:<port>/v1` for most engines) and
**LAN** (the same from other machines). Point any OpenAI-compatible client to it.

## Switch the GPU between models from a script or an agent

`hominfer swap <id>` (or `POST /api/swap/<id>`, body = start options) stops the running models that
use the GPU or the target's port, starts `<id>`, and returns once it answers:

```sh
hominfer swap flux      # -> {"state": "ready", "stopped": ["qwen4"]}
# ... generate ...
hominfer swap qwen4     # back to the LLM
```

`POST /api/restart/<id>` (body = start options) stops `<id>` and starts it again with those options, nothing
else stops; it returns once the model answers. The page's **Restart…** uses it to change, say, the number of
parallel sessions of a running model.

The call blocks until the model is ready (up to 10 minutes) and fails with the engine's error if it
stops while loading; one swap runs at a time. An agent that runs on the model it swaps away must not
drive the swap from that model's own turn: do it from code (a tool), between two model calls.

For images, install **stable-diffusion.cpp** from the catalog (headless, no web UI). Its model points
at the diffusion weights; the VAE and the text encoder go in **Advanced arguments**
(`--vae /path/ae.safetensors --llm /path/encoder.gguf`, plus `--offload-to-cpu` if VRAM is short).
Once swapped in, generate through the OpenAI API:

```sh
curl -s http://127.0.0.1:<port>/v1/images/generations -H 'Content-Type: application/json' \
  -d '{"prompt": "a red fox in the snow", "size": "1024x1024", "response_format": "b64_json"}'
```

## Share the GPU between jobs

A swap stops the models in its way, even when another job is using one of them. A job avoids that by
taking a **lease**: "I am using this model" until it is done. It waits its turn when the GPU is busy
with something else.

```sh
hominfer lease qwen4 -- ./run-agent.sh                    # any running settings are fine
hominfer lease qwen4 --profile "Long context" -- ./run-agent.sh
```

The command starts once the model answers, with its port in `HOMINFER_PORT_MODEL`. The lease is renewed
while the command runs and released when it ends, fails or gets Ctrl-C; the exit code is the command's.

**Leases are cooperative.** Engine ports are not proxied: a program that calls a model without a lease
still works, and nothing protects the model it uses.

### The API

| Route | Body | Answer |
|---|---|---|
| `POST /api/leases` | `{"model", "holder", "profile"?, "ttl_s"?}` | the lease |
| `POST /api/leases/<token>/renew` | `{}` | the lease; 404 when unknown or expired |
| `POST /api/leases/<token>/release` | `{}` | `{"ok": true}`, also when already gone |
| `GET /api/leases` | | the granted and queued leases, without their tokens |

A lease is `{"token", "model", "holder", "state", "position", "port", "error"}`. No call waits: renew the
lease on a timer and read its `state`: `queued` (`position` 1 is next), `loading`, `ready` or `failed`
(see `error`).

- `holder`: who takes the lease, shown on the page and in the errors.
- `profile`: a profile of the model. Its values are compared with what the model runs with, and the model
  is restarted when they differ. Without it, any running settings are fine.
- `ttl_s`: from 5 to 3600, 120 by default. A lease not renewed in that time disappears, queued ones included.
- `"model": null`: the whole GPU with no model on it (a render, a game editor). The GPU models are stopped,
  nothing starts.

### Who waits for what

- There is one queue, first come, first served. A lease is granted at once when its model already runs with
  the right settings, `max_leases` ([models.json](configuration.md#modelsjson)) is not reached and nobody
  is queued.
- A swap starts when no lease is left on the models it stops, then gives their running requests up to
  60 seconds to end (for engines with `metrics.sessions`). After it, the queued leases for the same model
  and settings are granted together.
- A model set to run on the CPU (the `device_param` of its engine) starts without waiting for the GPU.
- `stop`, `swap` and `restart` answer 409 and name the holders when they would stop a leased model, and so
  does starting a GPU model during a whole-GPU lease. `"force": true` in the body does it anyway and drops
  those leases: their next renewal answers 404. On the page, **Stop** asks first, then forces.
- Leases are kept in memory: restarting Hominfer forgets them.

Release a lease before asking for another model that needs the GPU. A job that keeps a lease on one and
waits for the other waits for itself, and `hominfer swap` is refused by the job's own lease.

## Pass extra arguments to an engine

In the model form, **Advanced arguments** are appended to the end of the engine's command
(`--flag value --other`). **Command** on the card shows the exact command line the model runs with.

## See how models are used

**Stats** shows, per model and per engine, how long it was up, how long it was busy serving requests,
the most requests it ran at once and how its busy time splits between 1, 2, 3… sessions at once. Pick the
last 24 hours, 7, 30 or 90 days, or any date range. Sessions are counted for engines that expose them
(`metrics.sessions` in `engines.json`). History is kept 90 days in `~/.local/state/hominfer/stats.json`.

## Change the theme or the layout

**Settings → Theme**: auto (follows the system), light, dark, cyber, pixel or neo. **Settings → Layout**:
*classic* (one scrolling page) or *cockpit* (a dense console with side panes). To add your own, see
[Theming](theming.md).

## Add an engine that isn't in the catalog

Add a block to `engines.json` (the launcher creates the file when it installs its first engine; otherwise
create it), then restart the launcher (`just restart`, or Ctrl+C and `just run`). The command is a plain
argv with placeholders:

```json
{
  "my-engine": {
    "label": "My engine",
    "kinds": ["llm"],
    "file_ext": [".gguf"],
    "command": ["~/llm/my-engine/serve", "--model", "{file}", "--port", "{port}", "--ctx", "{ctx}"],
    "health": "/health",
    "endpoint": "/v1",
    "procs": ["serve"],
    "params": {"ctx": {"label": "Context", "default": "8192"}}
  }
}
```

Every key is described in [Configuration](configuration.md#enginesjson), and
[`engines.example.json`](../engines.example.json) has a complete example, including an engine that
downloads its own weights. To make it installable for everyone, see [Contributing](../CONTRIBUTING.md).

## Move the models folder

**Settings → Models folder**: type a path or **Browse…** the launcher machine's folders (your Windows
drives are under `/mnt`). New downloads go there; files already downloaded are not moved. The change is
refused while a download is running.

## Start the launcher at boot

```sh
just install-service   # from a checkout: systemd service, started at boot (under WSL: when WSL starts)
# installed with install.sh: rerun it with --service [--lan] instead
just logs-service      # follow its logs
just restart           # after an update of the code; stops the models it started
```

Under WSL, systemd must be enabled (`[boot] systemd=true` in `/etc/wsl.conf`). To reach the page from
other machines, WSL's mirrored networking is the simplest (`networkingMode=mirrored` in `.wslconfig`).

## Add a UI language

Copy `hominfer/locales/en.json` to `hominfer/locales/<code>.json` (e.g. `de.json`), translate the values and set
`"lang.name"` to the language's own name. Restart: it appears in **Settings → Language**.
`just test` checks that every key used by the page and the server exists in every language.

## Troubleshooting

- **The page shows raw keys (`ui.…`) or `undefined` after an update**: it was loaded from the previous
  version. Reload it (Ctrl+F5).
- **A model doesn't start**: **Logs** on its card shows the engine's output and **Command** the command
  line it ran. A port already taken, or not enough free VRAM, is reported on the card.
- **A model restarted by itself**: its engine died or stopped answering after being ready, and the
  launcher restarted it (at most 3 times an hour; the dashboard's events say so). `"restart": false` on
  its engine in `engines.json` turns this off.
- **"Ready (external)"**: the model was started outside the launcher (or by a previous run). The launcher
  measures it and can stop it, but its logs are wherever it was started from.
- **Delete is greyed out in the Library**: the file is used by a model. Hover the button to see which
  one; remove the model from **Launcher models** first.
