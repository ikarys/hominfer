import json
from types import SimpleNamespace

from hominfer.services.model_editor import ModelEditor
from hominfer.services.registry import Registry


def test_saving_the_form_keeps_the_keys_it_does_not_edit(tmp_path):
    engine = {"label": "E", "command": ["serve", "--port", "{port}"], "health": "/", "endpoint": "/v1",
              "procs": ["serve"], "params": {}}
    model = {"kind": "llm", "name": "Old", "engine": "e", "port": 8000, "vram_mib": 100, "max_leases": 2}
    (tmp_path / "engines.json").write_text(json.dumps({"e": engine}))
    (tmp_path / "models.json").write_text(json.dumps({"m": model}))
    registry = Registry(tmp_path / "engines.json", tmp_path / "models.json", listen_port=8090)
    ModelEditor(registry, SimpleNamespace(is_running=lambda mid: False), None).save("m", {"name": "New"})
    assert json.loads((tmp_path / "models.json").read_text())["m"] == model | {"name": "New"}
    assert registry.models["m"]["max_leases"] == 2
