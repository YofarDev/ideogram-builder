import runpod
from runpod.serverless.utils import rp_upload
import json
import urllib.request
import urllib.parse
import re
import time
import os
import random
import requests
import base64
from io import BytesIO
import websocket
import uuid
import tempfile
import socket
import sys
import traceback
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

COMFY_API_AVAILABLE_INTERVAL_MS = int(os.environ.get("COMFY_API_AVAILABLE_INTERVAL_MS", 50))
COMFY_API_AVAILABLE_MAX_RETRIES = int(os.environ.get("COMFY_API_AVAILABLE_MAX_RETRIES", 0))
COMFY_API_FALLBACK_MAX_RETRIES = 500
COMFY_PID_FILE = "/tmp/comfyui.pid"
WEBSOCKET_RECONNECT_ATTEMPTS = int(os.environ.get("WEBSOCKET_RECONNECT_ATTEMPTS", 5))
WEBSOCKET_RECONNECT_DELAY_S = int(os.environ.get("WEBSOCKET_RECONNECT_DELAY_S", 3))

if os.environ.get("WEBSOCKET_TRACE", "false").lower() == "true":
    websocket.enableTrace(True)

COMFY_HOST = "127.0.0.1:8188"
REFRESH_WORKER = os.environ.get("REFRESH_WORKER", "false").lower() == "true"

WORKFLOW_TEMPLATES = {
    "turbo": "/workflow_template_turbo.json",
    "v1": "/workflow_template_lora.json",
    "moss": "/workflow_template_moss.json",
    "ideogram46": "/workflow_template_ideogram46.json",
}

_TEMPLATES = {}
_OBJECT_INFO = None

LORAS_DIR = "/comfyui/models/loras"

PRESET_INDEX = {"Quality": 1, "Default": 2, "Turbo": 3}

SEED_MAX = 2**50  # max accepted by the Seed (rgthree) node in the Ideogram templates

# MOSS-Image sampler presets, resolved server-side. Turbo β ships with the
# DMD distillation LoRA (node 4 of the template); the others bypass it.
# Legacy fallback only — images with the moss helper modules delegate to
# moss_config.MOSS_PRESETS (validated profiles, candidate presets, size policy).
MOSS_PRESETS = {
    "Turbo":   {"steps": 8,  "cfg": 1.0, "sampler": "euler",  "scheduler": "simple", "slg": None,        "dmd": True},
    "Fast":    {"steps": 25, "cfg": 2.5, "sampler": "er_sde", "scheduler": "simple", "slg": (0.0, 0.5), "dmd": False},
    "Quality": {"steps": 50, "cfg": 3.0, "sampler": "euler",  "scheduler": "simple", "slg": (0.0, 1.0), "dmd": False},
}

# Ideogram 4.6 dev samples without classifier-free guidance (one transformer
# pass per step), so every preset is euler + BasicGuider. TurboTime adds the
# community few-step transfer LoRA (baked into the image) at strength 1.
IDEOGRAM46_PRESETS = {
    "TurboTime":   {"steps": 4, "turbotime": True},
    "TurboTime8":  {"steps": 8, "turbotime": True},
    "Standard":    {"steps": 12, "turbotime": False},
}
IDEOGRAM46_TURBOTIME_LORA = "control/ideogram_4_turbotime_v1.safetensors"
# Official model limits: each side 256..8192, at most 4096x4096 pixels in total
# (so the app's 4096-long-side tier fits), aspect ratio at most 6:1.
IDEOGRAM46_MIN_SIDE = 256
IDEOGRAM46_MAX_SIDE = 8192
IDEOGRAM46_MAX_PIXELS = 4096 * 4096

# --- MOSS helper modules (optional; Ideogram image ships without them) --------

_MOSS_MODS = None
_MOSS_MODS_CHECKED = False
_MOSS_REQUEST_CACHE = {}
_MOSS_JOBS_IN_WORKER = 0


def _load_moss_modules():
    """Lazily import the MOSS-only helpers. The Ideogram image has none of them
    and must keep working — moss requests just fall back to the legacy builder."""
    global _MOSS_MODS, _MOSS_MODS_CHECKED
    if not _MOSS_MODS_CHECKED:
        _MOSS_MODS_CHECKED = True
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import comfy_metrics  # noqa: F401
            import moss_assets  # noqa: F401
            import moss_config  # noqa: F401
            import moss_workflow  # noqa: F401
            _MOSS_MODS = (moss_config, moss_workflow, moss_assets, comfy_metrics)
        except ImportError:
            _MOSS_MODS = None
    return _MOSS_MODS


def _get_object_info():
    """Cached /object_info schema, used to validate accelerator nodes before
    queuing. Returns None on failure (validation then skips rather than blocks)."""
    global _OBJECT_INFO
    if _OBJECT_INFO is None:
        try:
            response = requests.get(f"http://{COMFY_HOST}/object_info", timeout=30)
            response.raise_for_status()
            _OBJECT_INFO = response.json()
        except Exception as e:  # noqa: BLE001
            print(f"worker-ideogram4 - /object_info fetch failed (skipping schema check): {e}")
            return None
    return _OBJECT_INFO


# Fallback for a single-process RunPod worker. Modal explicitly resets this at
# each ComfyUI startup, including profile round trips in benchmark containers.
_WORKER_BOOT_ID = f"{uuid.uuid4().hex[:12]}-{os.getpid()}"


def reset_worker_identity():
    global _WORKER_BOOT_ID, _MOSS_JOBS_IN_WORKER, _OBJECT_INFO
    _WORKER_BOOT_ID = f"{uuid.uuid4().hex[:12]}-{os.getpid()}"
    _MOSS_JOBS_IN_WORKER = 0
    _OBJECT_INFO = None
    identity = f"{os.environ.get('HOSTNAME') or os.uname().nodename}-{_WORKER_BOOT_ID}"
    os.environ["MOSS_WORKER_INSTANCE_ID"] = identity
    return identity


def _worker_instance_id():
    return os.environ.get("MOSS_WORKER_INSTANCE_ID") or f"{os.environ.get('HOSTNAME') or os.uname().nodename}-{_WORKER_BOOT_ID}"


def _load_template(key):
    """Deep-copied workflow template, loaded lazily — each image ships only its own."""
    if key not in _TEMPLATES:
        if key not in WORKFLOW_TEMPLATES:
            raise ValueError(f"Unknown workflow '{key}'")
        path = WORKFLOW_TEMPLATES[key]
        if not os.path.exists(path):
            raise ValueError(f"Workflow '{key}' not available on this worker")
        with open(path) as f:
            _TEMPLATES[key] = json.load(f)
    return json.loads(json.dumps(_TEMPLATES[key]))


def _get_comfyui_pid():
    try:
        with open(COMFY_PID_FILE, "r") as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return None


def _is_comfyui_process_alive():
    pid = _get_comfyui_pid()
    if pid is None:
        return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def check_server(url, retries=0, delay=50):
    delay = max(1, delay)
    log_every = max(1, int(10_000 / delay))
    attempt = 0

    while True:
        process_status = _is_comfyui_process_alive()
        if process_status is False:
            return False

        try:
            response = requests.get(url, timeout=5)
            if response.status_code == 200:
                return True
        except requests.Timeout:
            pass
        except requests.RequestException:
            pass

        attempt += 1
        fallback = retries if retries > 0 else COMFY_API_FALLBACK_MAX_RETRIES
        if process_status is None and attempt >= fallback:
            return False

        if attempt % log_every == 0:
            elapsed_s = (attempt * delay) / 1000
            print(f"worker-ideogram4 - Still waiting for API server... ({elapsed_s:.0f}s elapsed, attempt {attempt})")

        time.sleep(delay / 1000)


def queue_workflow(workflow, client_id):
    payload = {"prompt": workflow, "client_id": client_id}
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    response = requests.post(f"http://{COMFY_HOST}/prompt", data=data, headers=headers, timeout=30)

    if response.status_code == 400:
        try:
            error_data = response.json()
            raise ValueError(f"Workflow validation failed: {error_data}")
        except json.JSONDecodeError:
            raise ValueError(f"ComfyUI validation failed: {response.text}")

    response.raise_for_status()
    return response.json()


def get_history(prompt_id):
    response = requests.get(f"http://{COMFY_HOST}/history/{prompt_id}", timeout=30)
    response.raise_for_status()
    return response.json()


def get_image_data(filename, subfolder, image_type):
    data = {"filename": filename, "subfolder": subfolder, "type": image_type}
    url_values = urllib.parse.urlencode(data)
    try:
        response = requests.get(f"http://{COMFY_HOST}/view?{url_values}", timeout=60)
        response.raise_for_status()
        return response.content
    except requests.Timeout:
        return None
    except requests.RequestException:
        return None


def _sanitize_filename(raw_name):
    """Derive a safe lora filename from a URL basename. Stays in LORAS_DIR."""
    name = os.path.basename(urllib.parse.urlparse(raw_name).path)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    if not name:
        name = "lora.safetensors"
    if not name.endswith(".safetensors"):
        name += ".safetensors"
    return name


def _resolve_unique_path(filename):
    """Avoid collisions: foo.safetensors → foo_2.safetensors if exists."""
    if not os.path.exists(os.path.join(LORAS_DIR, filename)):
        return filename
    stem, ext = os.path.splitext(filename)
    i = 2
    while True:
        candidate = f"{stem}_{i}{ext}"
        if not os.path.exists(os.path.join(LORAS_DIR, candidate)):
            return candidate
        i += 1


def _download_lora(source_url, filename):
    """Download a lora from source_url into LORAS_DIR (sub-paths allowed) atomically.
    Raises on failure."""
    # Accept the HF "blob" viewer URL and convert to the direct file URL
    source_url = source_url.replace("/blob/", "/resolve/")
    dest = os.path.join(LORAS_DIR, filename)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    headers = {}
    hf_token = os.environ.get("HF_TOKEN")
    hostname = urllib.parse.urlparse(source_url).hostname or ""
    if hf_token and hostname.endswith("huggingface.co"):
        headers["Authorization"] = f"Bearer {hf_token}"
    tmp = dest + ".tmp"
    try:
        with requests.get(source_url, stream=True, timeout=120, allow_redirects=True, headers=headers) as r:
            if r.status_code == 404:
                raise ValueError(f"Lora not found (404): {source_url}")
            if r.status_code == 403:
                raise ValueError(f"Lora access denied (403, private HF repos need HF_TOKEN on the worker): {source_url}")
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
        os.replace(tmp, dest)
    except requests.Timeout:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise ValueError(f"Lora download timed out (>120s): {source_url}")
    except requests.RequestException as e:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise ValueError(f"Lora download failed: {e}")
    return dest


def ensure_loras(loras):
    """Pre-flight: make sure every requested lora exists locally. Returns
    [{filename, strength}] populated for the workflow, or raises ValueError."""
    resolved = []
    seen_filenames = {}
    for lora in loras or []:
        filename = lora.get("filename")
        source_url = lora.get("source_url")
        if not filename:
            if not source_url:
                raise ValueError("Lora entry missing both filename and source_url")
            filename = _sanitize_filename(source_url)

        # Lexical containment: normpath catches ".." traversal, but unlike
        # realpath it tolerates symlinks under LORAS_DIR — Modal mounts the
        # LoRA volume at /comfyui/models/loras/user, and resolving that link
        # would wrongly reject every "user/..." filename.
        dest = os.path.normpath(os.path.join(LORAS_DIR, filename))
        if not dest.startswith(os.path.normpath(LORAS_DIR) + os.sep):
            raise ValueError(f"Unsafe lora filename rejected: {filename}")

        if not os.path.exists(dest):
            if not source_url:
                raise ValueError(f"Lora '{filename}' not present and no source_url given")
            filename = _resolve_unique_path(filename)
            print(f"worker-ideogram4 - Downloading lora {filename} from {source_url}")
            _download_lora(source_url, filename)

        # Track per-file resolved name for the Power Lora Loader nodes
        seen_filenames[lora.get("filename") or source_url] = filename
        resolved.append({
            "filename": filename,
            "strengths": lora.get("strengths") or {},
        })
    return resolved


def _populate_lora_loader(wf, node_id, loras, strength_key):
    """Fill a Power Lora Loader (rgthree) node with lora_1..n entries."""
    inputs = wf[node_id]["inputs"]
    # Drop any pre-existing lora_N slots from the template
    for key in list(inputs.keys()):
        if key.startswith("lora_"):
            del inputs[key]
    for i, lora in enumerate(loras, start=1):
        inputs[f"lora_{i}"] = {
            "on": True,
            "lora": lora["filename"],
            "strength": lora["strengths"].get(strength_key, 1.0),
        }
    if not loras:
        inputs["lora_1"] = {"on": False, "lora": "", "strength": 1.0}


def _resolve_seed(seed):
    """None or negative (the UI's "random" -1) → fresh server-side seed. Without
    this the template's hard-coded seed is reused and every "random" job repeats.
    Capped at 2**50: the Ideogram templates' Seed (rgthree) node rejects anything
    larger (KSampler on MOSS accepts more, but one range keeps them consistent)."""
    if seed is None or seed < 0:
        return random.randint(0, SEED_MAX)
    return seed


def build_workflow(workflow_key, import_json, width, height, preset, seed, loras, turbo_strength):
    if workflow_key == "v1":
        return _build_workflow_v1(import_json, width, height, preset, seed, loras)
    if workflow_key == "turbo":
        return _build_workflow_turbo(import_json, width, height, preset, seed, loras, turbo_strength)
    raise ValueError(f"Workflow '{workflow_key}' not available on this worker")


def _build_workflow_turbo(import_json, width, height, preset, seed, loras, turbo_strength):
    wf = _load_template("turbo")
    wf["98:27"]["inputs"]["value"] = width
    wf["98:28"]["inputs"]["value"] = height
    wf["160"]["inputs"]["seed"] = _resolve_seed(seed)
    if preset in PRESET_INDEX:
        wf["98:156"]["inputs"]["choice"] = preset
        wf["98:156"]["inputs"]["index"] = PRESET_INDEX[preset]
    wf["98:167"]["inputs"]["text"] = import_json
    wf["183"]["inputs"]["strength_model"] = turbo_strength
    _populate_lora_loader(wf, "186", loras, "positive")
    return wf


def _build_workflow_v1(import_json, width, height, preset, seed, loras):
    """Original dual-model lora workflow (fallback)."""
    wf = _load_template("v1")
    wf["98:27"]["inputs"]["value"] = width
    wf["98:28"]["inputs"]["value"] = height
    wf["188"]["inputs"]["value"] = import_json
    wf["160"]["inputs"]["seed"] = _resolve_seed(seed)
    if preset in PRESET_INDEX:
        wf["98:156"]["inputs"]["choice"] = preset
        wf["98:156"]["inputs"]["index"] = PRESET_INDEX[preset]
    _populate_lora_loader(wf, "166", loras, "positive")
    _populate_lora_loader(wf, "177", loras, "unconditional")
    return wf


def _build_workflow_ideogram46(import_json, width, height, preset, seed, loras):
    """Ideogram 4.6 dev text-to-image workflow. import_json is the structured
    caption as written (no magic-prompt rewriting); LoRAs chain through
    model-only loaders because there is no unconditional branch, so only the
    `positive` strength applies."""
    settings = IDEOGRAM46_PRESETS[preset]
    seed = _resolve_seed(seed)
    wf = _load_template("ideogram46")
    wf["9"]["inputs"]["text"] = import_json
    wf["11"]["inputs"]["noise_seed"] = seed
    wf["15"]["inputs"].update(steps=settings["steps"], width=width, height=height)
    wf["17"]["inputs"].update(width=width, height=height)

    model_ref = ["1", 0]
    if settings["turbotime"]:
        wf["19"] = {
            "inputs": {"model": model_ref, "lora_name": IDEOGRAM46_TURBOTIME_LORA, "strength_model": 1.0},
            "class_type": "LoraLoaderModelOnly",
        }
        model_ref = ["19", 0]
    for i, lora in enumerate(loras, start=1):
        node_id = str(189 + i)
        wf[node_id] = {
            "inputs": {
                "model": model_ref,
                "lora_name": lora["filename"],
                "strength_model": (lora.get("strengths") or {}).get("positive", 1.0),
            },
            "class_type": "LoraLoaderModelOnly",
        }
        model_ref = [node_id, 0]
    wf["12"]["inputs"]["model"] = model_ref
    return wf


def _build_workflow_moss(prompt, negative, width, height, preset, seed, loras, cfg_override=None):
    """MOSS-Image workflow (workflow_template_moss.json). Prompt is the compiled
    layout JSON or a plain caption; negative may be an empty string. At CFG 1
    the negative branch contributes nothing, so the text is blanked rather than
    encoded-then-ignored. cfg_override (None = preset CFG) replaces the preset
    CFG; steps/sampler/scheduler stay pinned to the preset."""
    settings = MOSS_PRESETS[preset]
    effective_cfg = settings["cfg"] if cfg_override is None else cfg_override
    if effective_cfg <= 1.0:
        negative = ""
    seed = _resolve_seed(seed)
    wf = _load_template("moss")
    wf["7"]["inputs"]["text"] = prompt
    wf["8"]["inputs"]["text"] = negative
    wf["9"]["inputs"]["width"] = width
    wf["9"]["inputs"]["height"] = height
    sampler = wf["10"]["inputs"]
    sampler["seed"] = seed
    sampler["steps"] = settings["steps"]
    sampler["cfg"] = effective_cfg
    sampler["sampler_name"] = settings["sampler"]
    sampler["scheduler"] = settings["scheduler"]
    if not settings["dmd"]:
        del wf["4"]
        wf["5"]["inputs"]["model"] = ["1", 0]
    if settings["slg"] is None:
        del wf["6"]
        wf["10"]["inputs"]["model"] = ["5", 0]
    else:
        wf["6"]["inputs"]["start_percent"] = settings["slg"][0]
        wf["6"]["inputs"]["end_percent"] = settings["slg"][1]
    _populate_lora_loader(wf, "5", loras, "positive")
    return wf


def handler(job):
    worker_started = time.monotonic()
    job_input = job["input"]
    job_id = job["id"]

    import_json = job_input.get("import_json")
    if import_json is None:
        return {"error": "Missing 'import_json' parameter"}
    if isinstance(import_json, (dict, list)):
        import_json = json.dumps(import_json)

    model = job_input.get("model", "ideogram")
    if model not in ("ideogram", "ideogram46", "moss"):
        return {"error": f"Unknown model '{model}'"}

    width = job_input.get("width", 1024)
    height = job_input.get("height", 1024)
    seed = job_input.get("seed")
    loras = job_input.get("loras") or []
    if isinstance(width, bool) or isinstance(height, bool) or not isinstance(width, int) or not isinstance(height, int):
        return {"error": "'width' and 'height' must be integers"}
    if width <= 0 or height <= 0:
        return {"error": "'width' and 'height' must be positive integers"}
    moss_mods = _load_moss_modules() if model == "moss" else None
    moss_request = None
    cfg_override = None
    if model == "moss":
        # `workflow` is ignored for MOSS; the preset resolves server-side.
        preset = job_input.get("preset", "Fast")
        negative_prompt = job_input.get("negative_prompt", "")
        # Optional on-model caption upsampling (official TextGenerate route on
        # the same Qwen encoder); off by default — rewriting can add content.
        enhance_caption = bool(job_input.get("enhance_caption", False))
        # Optional per-request CFG override: replaces the selected preset's
        # CFG while steps/sampler/scheduler stay pinned to the preset. The
        # range check also rejects NaN/inf (comparisons are False for both).
        cfg_override = job_input.get("cfg")
        if cfg_override is not None:
            if isinstance(cfg_override, bool) or not isinstance(cfg_override, (int, float)):
                return {"error": "'cfg' must be a number"}
            cfg_override = float(cfg_override)
            if not 1.0 <= cfg_override <= 10.0:
                return {"error": "'cfg' must be between 1.0 and 10.0"}
        if moss_mods is not None:
            moss_config = moss_mods[0]
            try:
                profile, preset_def, effective_steps = moss_config.validate_request_preset(preset, width, height)
            except moss_config.PresetUnsupportedError as e:
                return {"error": str(e)}
            except moss_config.ProfileError as e:
                return {"error": f"Deployment configuration error: {e}"}
            moss_request = {"profile": profile, "preset": preset_def, "effective_steps": effective_steps}
        elif preset not in MOSS_PRESETS:
            return {"error": f"Unknown MOSS preset '{preset}'"}
    else:
        preset = job_input.get("preset", "Default")
        workflow_key = job_input.get("workflow", "turbo")
        if workflow_key not in WORKFLOW_TEMPLATES:
            return {"error": f"Unknown workflow '{workflow_key}'"}
    turbo_strength = job_input.get("turbo_strength", 0.8)

    if model != "ideogram" and (width % 16 != 0 or height % 16 != 0):
        return {"error": f"'width' and 'height' must be multiples of 16 for {model}"}
    if model == "ideogram46":
        # `workflow`, `preset`-as-quality-mode and `turbo_strength` are Ideogram-4
        # concepts; the preset below is resolved server-side.
        preset = job_input.get("preset", "TurboTime")
        if preset not in IDEOGRAM46_PRESETS:
            return {"error": f"Unknown Ideogram 4.6 preset '{preset}'"}
        sides = (width, height)
        if min(sides) < IDEOGRAM46_MIN_SIDE or max(sides) > IDEOGRAM46_MAX_SIDE:
            return {"error": f"Ideogram 4.6 needs each side between {IDEOGRAM46_MIN_SIDE} and {IDEOGRAM46_MAX_SIDE} pixels"}
        if width * height > IDEOGRAM46_MAX_PIXELS:
            return {"error": "Ideogram 4.6 supports at most 4096x4096 pixels in total"}
        if max(sides) > 6 * min(sides):
            return {"error": "Ideogram 4.6 supports an aspect ratio of at most 6:1"}

    if not check_server(f"http://{COMFY_HOST}/", COMFY_API_AVAILABLE_MAX_RETRIES, COMFY_API_AVAILABLE_INTERVAL_MS):
        return {"error": f"ComfyUI server ({COMFY_HOST}) not reachable after multiple retries."}

    try:
        resolved_loras = ensure_loras(loras)
    except ValueError as e:
        return {"error": str(e)}

    if resolved_loras:
        summary = ", ".join(
            f"{l['filename']} (main={l['strengths'].get('positive', 1.0)}, uncond={l['strengths'].get('unconditional', 1.0)})"
            for l in resolved_loras
        )
        print(f"worker-ideogram4 - LoRAs active: {summary}")
    else:
        print(f"worker-ideogram4 - No LoRAs active (pass-through)")

    ws = None
    client_id = str(uuid.uuid4())
    prompt_id = None
    output_data = []
    errors = []
    moss_info = None
    metrics_collector = None

    try:
        if model == "moss":
            seed_used = _resolve_seed(seed)
            if moss_mods is not None:
                moss_config, moss_workflow, moss_assets, comfy_metrics = moss_mods
                try:
                    assets = moss_assets.resolve_profile_assets(moss_request["profile"])
                    adapter_ref = None
                    preset_def = moss_request["preset"]
                    if preset_def["adapter"] and preset_def["adapter"] != moss_request["profile"].get("merged_adapter"):
                        adapter_ref = moss_assets.resolve_adapter(preset_def["adapter"])[1]
                    template = _load_template("moss")
                    preset_with_steps = dict(preset_def)
                    preset_with_steps["effective_steps"] = moss_request["effective_steps"]
                    workflow, moss_info = moss_workflow.build_moss_workflow(
                        template, preset_name=preset, preset=preset_with_steps,
                        prompt=import_json, negative=negative_prompt, width=width, height=height,
                        seed=seed_used, loras=resolved_loras, profile=moss_request["profile"],
                        assets=assets, adapter_ref=adapter_ref, cfg_override=cfg_override,
                        spectrum_debug=os.environ.get("MOSS_BENCHMARK_MODE") == "true",
                        enhance_prompt=enhance_caption)
                except moss_assets.AssetError as e:
                    # A pinned candidate asset is missing (e.g. benchmark model
                    # not populated on the volume) — hard, readable failure,
                    # never an in-request download.
                    return {"error": str(e)}
                # Custom accelerator nodes must exist before we queue — an
                # absent Spectrum/TorchCompile node is a configuration error,
                # not a ComfyUI-side surprise.
                object_info = _get_object_info()
                if object_info is not None:
                    try:
                        moss_workflow.validate_accelerator_nodes(workflow, object_info)
                        if enhance_caption:
                            moss_workflow.validate_graph(
                                {moss_workflow.UPSAMPLER_NODE_ID: workflow[moss_workflow.UPSAMPLER_NODE_ID]},
                                object_info)
                    except moss_workflow.GraphValidationError as e:
                        return {"error": str(e)}
                global _MOSS_JOBS_IN_WORKER
                moss_info["first_generation_in_worker"] = _MOSS_JOBS_IN_WORKER == 0
                _MOSS_JOBS_IN_WORKER += 1
                moss_info["model_manifest_id"] = moss_assets.manifest_id()
                if comfy_metrics.metrics_enabled():
                    metrics_collector = comfy_metrics.MetricsCollector(
                        prompt_id=None,  # set once queued
                        request_id=job_id,
                        worker_instance_id=_worker_instance_id(),
                        runtime_profile=moss_request["profile"]["profile_id"],
                        node_stage_map=moss_info["node_stage_map"],
                        worker_started=worker_started,
                    )
                print(f"worker-ideogram4 - Workflow: moss, preset: {preset}, "
                      f"profile: {moss_request['profile']['profile_id']}, steps: {moss_request['effective_steps']}")
            else:
                workflow = _build_workflow_moss(import_json, negative_prompt, width, height, preset, seed, resolved_loras, cfg_override)
                print(f"worker-ideogram4 - Workflow: moss (legacy builder), preset: {preset}")
            used_seed = seed_used
        elif model == "ideogram46":
            workflow = _build_workflow_ideogram46(
                import_json, width, height, preset, seed, resolved_loras)
            used_seed = workflow["11"]["inputs"]["noise_seed"]
            print(f"worker-ideogram46 - preset: {preset}, steps: {IDEOGRAM46_PRESETS[preset]['steps']}")
        else:
            workflow = build_workflow(workflow_key, import_json, width, height, preset, seed, resolved_loras, turbo_strength)
            used_seed = workflow["160"]["inputs"]["seed"]
            print(f"worker-ideogram4 - Workflow: {workflow_key}, turbo_strength: {turbo_strength}")

        ws_url = f"ws://{COMFY_HOST}/ws?clientId={client_id}"
        ws = websocket.WebSocket()
        ws.connect(ws_url, timeout=10)

        queued = queue_workflow(workflow, client_id)
        prompt_id = queued.get("prompt_id")
        if not prompt_id:
            raise ValueError(f"Missing 'prompt_id' in queue response: {queued}")

        if metrics_collector is not None:
            metrics_collector.prompt_id = prompt_id
            metrics_collector.mark_queued()

        print(f"worker-ideogram4 - Queued workflow with ID: {prompt_id}")

        execution_done = False
        while True:
            if os.environ.get("MOSS_BENCHMARK_MODE") == "true" and time.monotonic() > float(os.environ.get("MOSS_BENCHMARK_DEADLINE", "inf")):
                requests.post(f"http://{COMFY_HOST}/interrupt", timeout=10).raise_for_status()
                raise TimeoutError("benchmark execution deadline exceeded")
            try:
                out = ws.recv()
                if isinstance(out, str):
                    message = json.loads(out)
                    if metrics_collector is not None:
                        metrics_collector.on_ws_message(message)
                    if message.get("type") == "executing":
                        data = message.get("data", {})
                        if data.get("node") is None and data.get("prompt_id") == prompt_id:
                            execution_done = True
                            break
                    elif message.get("type") == "execution_error":
                        data = message.get("data", {})
                        if data.get("prompt_id") == prompt_id:
                            errors.append(f"Execution error: Node {data.get('node_id')} - {data.get('exception_message')}")
                            break
            except websocket.WebSocketTimeoutException:
                continue
            except websocket.WebSocketConnectionClosedException as e:
                print(f"worker-ideogram4 - WebSocket disconnected, attempting reconnect...")
                if metrics_collector is not None:
                    metrics_collector.mark_reconnected()
                try:
                    new_ws = websocket.WebSocket()
                    new_ws.connect(ws_url, timeout=10)
                    ws = new_ws
                    continue
                except Exception as reconnect_err:
                    raise e

        if not execution_done and not errors:
            raise ValueError("Workflow execution did not complete")

        history = get_history(prompt_id)
        if prompt_id not in history:
            return {"error": f"Prompt ID {prompt_id} not found in history"}

        outputs = history[prompt_id].get("outputs", {})
        for node_id, node_output in outputs.items():
            if "images" in node_output:
                for image_info in node_output["images"]:
                    filename = image_info.get("filename")
                    subfolder = image_info.get("subfolder", "")
                    img_type = image_info.get("type")

                    if img_type == "temp":
                        continue
                    if not filename:
                        continue

                    image_bytes = get_image_data(filename, subfolder, img_type)
                    if not image_bytes:
                        errors.append(f"Failed to fetch image data for {filename}")
                        continue

                    file_extension = os.path.splitext(filename)[1] or ".png"

                    if os.environ.get("BUCKET_ENDPOINT_URL"):
                        with tempfile.NamedTemporaryFile(suffix=file_extension, delete=False) as temp_file:
                            temp_file.write(image_bytes)
                            temp_path = temp_file.name
                        try:
                            s3_url = rp_upload.upload_image(job_id, temp_path)
                            output_data.append({"filename": filename, "type": "s3_url", "data": s3_url})
                        except Exception as e:
                            errors.append(f"S3 upload error: {e}")
                        finally:
                            if os.path.exists(temp_path):
                                os.remove(temp_path)
                    else:
                        base64_image = base64.b64encode(image_bytes).decode("utf-8")
                        output_data.append({"filename": filename, "type": "base64", "data": base64_image})

    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        print(f"worker-ideogram4 - Error: {e}")
        traceback.print_exc()
        return {"error": f"An unexpected error occurred: {e}"}
    finally:
        if ws and ws.connected:
            ws.close()

    if not output_data:
        failure = {"error": "No images generated", "details": errors}
        # Keep partial timings for failed jobs — they explain where it died.
        if metrics_collector is not None:
            try:
                failure["metrics"] = metrics_collector.to_dict()
                failure["metrics"]["measurement_complete"] = False
            except Exception:  # noqa: BLE001
                pass
        return failure

    result = {"images": output_data, "seed": used_seed}
    if errors:
        result["errors"] = errors

    # Optional telemetry + reproducibility metadata (schema v1). Additive keys:
    # old clients reading only images/seed keep working unchanged. `generation`
    # records the recipe actually executed; `metrics` is MOSS_METRICS-gated.
    if moss_mods is not None and moss_info is not None:
        moss_config, _mw, moss_assets, _cm = moss_mods
        try:
            result["generation"] = moss_config.generation_metadata(
                moss_request["profile"], moss_request["preset"], moss_request["effective_steps"],
                preset_id=preset,
                model_manifest_id=moss_info.get("model_manifest_id"),
                first_generation_in_worker=moss_info.get("first_generation_in_worker", False),
                prompt_upsampler=moss_info.get("prompt_upsampler", False),
                cfg_override=cfg_override,
            )
        except Exception:  # noqa: BLE001 — metadata must never fail a result
            traceback.print_exc()
        if metrics_collector is not None:
            try:
                result["metrics"] = metrics_collector.to_dict()
            except Exception:  # noqa: BLE001
                pass

    if os.environ.get("MOSS_BENCHMARK_MODE") == "true" and moss_info is not None:
        result["benchmark"] = {"workflow": workflow}
    return result


if __name__ == "__main__":
    runpod.serverless.start({"handler": handler})
