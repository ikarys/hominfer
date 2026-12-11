from types import SimpleNamespace

from hominfer.services.library import Library


def test_items_report_which_model_uses_what(tmp_path):
    (tmp_path / "qwen").mkdir()
    (tmp_path / "qwen" / "q4.gguf").write_bytes(b"x")
    (tmp_path / "qwen" / "q8.gguf").write_bytes(b"x")
    (tmp_path / "loose.gguf").write_bytes(b"x")
    registry = SimpleNamespace(
        models={"a": {"name": "A", "engine_id": "e", "config": {"file": str(tmp_path / "qwen" / "q4.gguf")}}},
        engines={"e": {}})
    lib = Library(lambda: tmp_path, registry, downloads=None)
    items = {it["path"]: it for it in lib.items()}
    assert items["qwen"]["used_by"] == ["A"]
    assert {f["name"]: f["used_by"] for f in items["qwen"]["files"]} == {"q4.gguf": ["A"], "q8.gguf": []}
    assert items["loose.gguf"]["used_by"] == []


def _lib(models_dir, files):
    """A library whose models use files (model id -> path)."""
    registry = SimpleNamespace(engines={"e": {}}, models={
        mid: {"name": mid, "engine_id": "e", "config": {"file": str(f)}} for mid, f in files.items()})
    return Library(lambda: models_dir, registry, downloads=SimpleNamespace(busy=lambda p: False))


def test_remove_unused_deletes_the_library_entry_holding_the_file(tmp_path):
    (tmp_path / "qwen").mkdir()
    (tmp_path / "qwen" / "q4.gguf").write_bytes(b"x")
    _lib(tmp_path, {}).remove_unused(str(tmp_path / "qwen" / "q4.gguf"))
    assert not (tmp_path / "qwen").exists()


def test_remove_unused_keeps_a_file_another_model_uses(tmp_path):
    (tmp_path / "qwen").mkdir()
    (tmp_path / "qwen" / "q4.gguf").write_bytes(b"x")
    (tmp_path / "qwen" / "q8.gguf").write_bytes(b"x")
    _lib(tmp_path, {"b": tmp_path / "qwen" / "q8.gguf"}).remove_unused(str(tmp_path / "qwen" / "q4.gguf"))
    assert (tmp_path / "qwen" / "q4.gguf").exists()


def test_remove_unused_outside_the_models_folder_deletes_only_a_plain_file(tmp_path):
    models, other = tmp_path / "models", tmp_path / "elsewhere"
    models.mkdir()
    other.mkdir()
    (other / "m.ninfer").write_bytes(b"x")
    (other / "folder").mkdir()
    lib = _lib(models, {})
    lib.remove_unused(str(other / "m.ninfer"))
    lib.remove_unused(str(other / "folder"))
    assert not (other / "m.ninfer").exists()
    assert (other / "folder").exists()


def test_remove_unused_without_file_does_nothing(tmp_path):
    _lib(tmp_path, {}).remove_unused(None)
    _lib(tmp_path, {}).remove_unused(str(tmp_path / "gone.gguf"))
