"""Tests for the Ideogram 4.6 dev branch of runpod/handler.py — no GPU needed.

Run: uv run --with pytest --with requests --with websocket-client pytest runpod
"""
import base64
import sys
import types
from pathlib import Path

import pytest

RUNPOD_DIR = Path(__file__).resolve().parent

sys.path.insert(0, str(RUNPOD_DIR))
import handler  # noqa: E402  (conftest stubs the runpod package)

TEMPLATE = str(RUNPOD_DIR / "workflow_template_ideogram46.json")
HISTORY = {"pid1": {"status": {"status_str": "success"},
                    "outputs": {"18": {"images": [{"filename": "ideogram46_00001_.png",
                                                    "subfolder": "", "type": "output"}]}}}}
CAPTION = '{"high_level_description":"a fox","compositional_deconstruction":{"background":"snow","elements":[]}}'


@pytest.fixture(autouse=True)
def repo_template(monkeypatch):
    """Point the template path at the repo file and reset the lazy cache."""
    monkeypatch.setitem(handler.WORKFLOW_TEMPLATES, "ideogram46", TEMPLATE)
    monkeypatch.setattr(handler, "_TEMPLATES", {})


def build46(**overrides):
    kwargs = dict(import_json=CAPTION, width=1024, height=768,
                  preset="Standard", seed=5, loras=[])
    kwargs.update(overrides)
    return handler._build_workflow_ideogram46(**kwargs)


def run_handler(**input_data):
    input_data.setdefault("import_json", CAPTION)
    return handler.handler({"input": input_data, "id": "test"})


# --- graph wiring -------------------------------------------------------------


def test_guidance_free_graph_matches_the_official_recipe():
    """No CFG: euler + BasicGuider with the 4.6 schedule (mu/std/alpha)."""
    wf = build46(width=832, height=1216)
    assert wf["12"]["class_type"] == "BasicGuider"
    assert wf["12"]["inputs"] == {"model": ["1", 0], "conditioning": ["9", 0]}
    assert wf["10"]["inputs"]["sampler_name"] == "euler"
    assert wf["13"]["class_type"] == "SamplerCustomAdvanced"
    assert wf["13"]["inputs"]["sigmas"] == ["15", 0]
    assert wf["15"]["inputs"] == {"steps": 12, "width": 832, "height": 1216,
                                  "mu": 1.25, "std": 2.25, "alpha": 0.25}
    assert wf["17"]["inputs"] == {"width": 832, "height": 1216, "batch_size": 1}
    assert "19" not in wf                        # no adapter on the Standard preset


def test_caption_is_passed_through_verbatim():
    """The app already writes structured captions; nothing rewrites them."""
    raw = "  " + CAPTION + "\n"
    assert build46(import_json=raw)["9"]["inputs"]["text"] == raw
    assert build46(import_json=raw)["9"]["inputs"]["clip"] == ["2", 0]


def test_official_int8_weights_are_loaded():
    wf = build46()
    assert wf["1"]["inputs"]["unet_name"] == "ideogram_4.6_int8_convrot.safetensors"
    assert wf["2"]["inputs"]["type"] == "ideogram4"
    assert wf["3"]["inputs"]["vae_name"] == "flux2-vae.safetensors"


@pytest.mark.parametrize("preset, steps", [("TurboTime", 4), ("TurboTime8", 8)])
def test_turbotime_presets_insert_the_adapter_before_user_loras(preset, steps):
    wf = build46(preset=preset, loras=[
        {"filename": "user/ideogram46/style.safetensors", "strengths": {"positive": 0.8, "unconditional": 0.5}},
    ])
    assert wf["15"]["inputs"]["steps"] == steps
    assert wf["19"]["class_type"] == "LoraLoaderModelOnly"
    assert wf["19"]["inputs"] == {"model": ["1", 0],
                                  "lora_name": handler.IDEOGRAM46_TURBOTIME_LORA,
                                  "strength_model": 1.0}
    # Base → TurboTime → user LoRA → guider.
    assert wf["190"]["inputs"]["model"] == ["19", 0]
    assert wf["12"]["inputs"]["model"] == ["190", 0]


def test_user_loras_chain_model_only_with_the_positive_strength():
    """There is no unconditional branch, so only `positive` can apply."""
    wf = build46(loras=[
        {"filename": "user/ideogram46/a.safetensors", "strengths": {"positive": 1.0, "unconditional": 0.5}},
        {"filename": "user/ideogram46/b.safetensors", "strengths": {"positive": 1.4, "unconditional": 0.0}},
    ])
    assert wf["190"]["inputs"] == {"model": ["1", 0], "lora_name": "user/ideogram46/a.safetensors", "strength_model": 1.0}
    assert wf["191"]["inputs"] == {"model": ["190", 0], "lora_name": "user/ideogram46/b.safetensors", "strength_model": 1.4}
    assert wf["12"]["inputs"]["model"] == ["191", 0]


def test_lora_without_a_strength_defaults_to_one():
    wf = build46(loras=[{"filename": "x.safetensors", "strengths": {}}])
    assert wf["190"]["inputs"]["strength_model"] == 1.0


def test_each_build_gets_a_fresh_template():
    build46(preset="TurboTime", loras=[{"filename": "x.safetensors"}])
    wf = build46()
    assert "19" not in wf and "190" not in wf


# --- seeds --------------------------------------------------------------------


def test_seed_randomised_when_missing_or_negative():
    seeds = {build46(seed=s)["11"]["inputs"]["noise_seed"] for s in (None, -1) for _ in range(3)}
    assert len(seeds) == 6
    assert all(0 <= s <= handler.SEED_MAX for s in seeds)


def test_seed_passthrough():
    assert build46(seed=123)["11"]["inputs"]["noise_seed"] == 123


# --- handler() input validation -----------------------------------------------


@pytest.fixture(autouse=True)
def no_server(monkeypatch):
    """Validation must fail before the handler contacts ComfyUI."""
    def boom(url, retries=0, delay=50):
        raise AssertionError("check_server must not be reached")
    monkeypatch.setattr(handler, "check_server", boom)
    yield


def test_unknown_model_is_still_rejected():
    assert "Unknown model" in run_handler(model="ideogram5")["error"]


def test_unknown_preset_is_rejected():
    assert "Unknown Ideogram 4.6 preset" in run_handler(model="ideogram46", preset="Quality")["error"]


@pytest.mark.parametrize("width, height", [(1000, 1024), (1024, 1000)])
def test_dimensions_must_be_multiples_of_16(width, height):
    assert "multiples of 16" in run_handler(model="ideogram46", width=width, height=height)["error"]


@pytest.mark.parametrize("width, height", [(240, 1024), (1024, 240), (8208, 16)])
def test_each_side_has_official_bounds(width, height):
    assert "each side between" in run_handler(model="ideogram46", width=width, height=height)["error"]


def test_total_pixel_budget():
    # Each side is legal on its own; only the area is over.
    assert "at most 4096x4096 pixels" in run_handler(model="ideogram46", width=4112, height=4096)["error"]
    # The budget is 4096x4096 in TOTAL, so the app's "4M" tier (4096 on the
    # long side) and a full 4096² canvas are both accepted. An unknown preset
    # stands in for "got past the size checks" — it is rejected right after them.
    for width, height in ((4096, 4096), (2304, 4096), (2720, 4096)):
        error = run_handler(model="ideogram46", width=width, height=height, preset="nope")["error"]
        assert error == "Unknown Ideogram 4.6 preset 'nope'"


def test_aspect_ratio_is_capped_at_six_to_one():
    for width, height in ((8192, 1360), (1360, 8192)):
        assert "at most 6:1" in run_handler(model="ideogram46", width=width, height=height)["error"]
    # Exactly 6:1 is allowed.
    for width, height in ((8160, 1360), (1360, 8160)):
        error = run_handler(model="ideogram46", width=width, height=height, preset="nope")["error"]
        assert error == "Unknown Ideogram 4.6 preset 'nope'"


# --- end to end against a fake ComfyUI ----------------------------------------


class FakeWS:
    def __init__(self):
        self.connected = True
        self.done = False

    def connect(self, *a, **k):
        pass

    def recv(self):
        self.done = not self.done
        return '{"type":"executing","data":{"node":null,"prompt_id":"pid1"}}'

    def close(self):
        self.connected = False


def fake_comfy(monkeypatch, captured=None):
    def queue(wf, cid):
        if captured is not None:
            captured["wf"] = wf
        return {"prompt_id": "pid1"}

    fake_module = types.SimpleNamespace(
        WebSocket=FakeWS,
        WebSocketTimeoutException=type("T", (Exception,), {}),
        WebSocketConnectionClosedException=type("C", (Exception,), {}),
        enableTrace=lambda *_: None,
    )
    monkeypatch.setattr(handler, "check_server", lambda *a, **k: True)
    monkeypatch.setattr(handler, "queue_workflow", queue)
    monkeypatch.setattr(handler, "get_history", lambda pid: HISTORY)
    monkeypatch.setattr(handler, "get_image_data", lambda *a: b"PNGDATA")
    monkeypatch.setattr(handler, "websocket", fake_module)
    monkeypatch.delenv("BUCKET_ENDPOINT_URL", raising=False)


def test_flow_returns_the_image_and_the_used_seed(monkeypatch):
    captured = {}
    fake_comfy(monkeypatch, captured)
    result = run_handler(model="ideogram46", import_json=CAPTION, preset="TurboTime",
                         seed=42, width=1024, height=768)
    assert result == {"images": [{"filename": "ideogram46_00001_.png", "type": "base64",
                                  "data": base64.b64encode(b"PNGDATA").decode()}],
                      "seed": 42}
    assert captured["wf"]["15"]["inputs"]["steps"] == 4
    # MOSS-only response blocks must not leak into a 4.6 result.
    assert "generation" not in result and "metrics" not in result


def test_flow_downloads_a_missing_lora_from_its_source(monkeypatch, tmp_path):
    fake_comfy(monkeypatch)
    monkeypatch.setattr(handler, "LORAS_DIR", str(tmp_path))
    downloaded = {}

    def fake_download(url, filename):
        downloaded[url] = filename
        dest = tmp_path / filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x")

    monkeypatch.setattr(handler, "_download_lora", fake_download)
    source = "https://huggingface.co/me/urasawa_ideogram46_lora_v1/resolve/main/urasawa_ideogram46_lora_v1.safetensors"
    result = run_handler(model="ideogram46", import_json=CAPTION, seed=1,
                         loras=[{"source_url": source, "strengths": {"positive": 1.0}}])
    assert "error" not in result
    assert downloaded == {source: "urasawa_ideogram46_lora_v1.safetensors"}


def test_ideogram4_requests_keep_their_own_validation():
    """The 4.6 checks must not tighten Ideogram 4 or change its error wording."""
    assert "must be positive integers" in run_handler(import_json="{}", width=0)["error"]
    assert "Unknown workflow" in run_handler(workflow="nope")["error"]
