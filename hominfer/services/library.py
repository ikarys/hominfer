"""The models folder: what's in it (downloads, Hugging Face cache, files put by hand), what uses
what, deletion."""
import json
import os
import shutil
import time
from pathlib import Path

from ..domain.compat import quant_of
from ..errors import LaunchError
from ..i18n import tr
from ..infra import huggingface as hf
from ..infra.files import size_of
from .downloads import LEGACY_META, META

WEIGHTS = (".gguf", ".safetensors", ".ninfer", ".bin", ".pt", ".pth", ".onnx")
HF_CACHE = "hf"  # engines fetching their own weights keep them in <models dir>/hf


def _date(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


class Library:
    def __init__(self, models_dir, registry, downloads):
        """models_dir: () -> the models folder (a setting)."""
        self.models_dir, self.registry, self.downloads = models_dir, registry, downloads

    @property
    def dir(self):
        return self.models_dir()

    def has(self, rel):
        return (self.dir / rel).exists()

    def _uses(self):
        """[(model name, resolved paths of its file and its engine's own weights)], resolved once per listing."""
        out = []
        for m in self.registry.models.values():
            uses = [m["config"]["file"]] if m["config"].get("file") else []
            uses += [self.dir / u for u in self.registry.engines[m["engine_id"]].get("uses", [])]
            out.append((m["name"], [str(Path(f).resolve()) for f in uses]))
        return out

    def used_by(self, p, uses=None):
        """Names of the models whose file (or engine's own weights) is p or inside p."""
        p = str(p.resolve())
        return sorted({name for name, fs in uses or self._uses() if any(f == p or f.startswith(p + "/") for f in fs)})

    def items(self):
        out, uses = [], self._uses()
        for p in sorted(self.dir.iterdir()):
            if p.name.startswith("."):
                continue
            if p.name == HF_CACHE:
                out += [self._cached_repo(d, uses) for d in sorted(p.glob("models--*"))]
            else:
                out.append(self._entry(p, uses))
        return out

    def _cached_repo(self, d, uses):
        """A Hugging Face cache repo: snapshots are links to blobs (sometimes shared)."""
        ref = d / "refs" / "main"
        snaps = [f for f in d.glob("snapshots/*/**/*") if f.is_file()]
        return {"path": str(d.relative_to(self.dir)), "repo": d.name[8:].replace("--", "/"), "task": None,
                "source": "hf_cache", "sha": ref.read_text()[:7] if ref.exists() else None,
                "size": sum(f.stat().st_size for f in {f.resolve() for f in snaps}),
                "date": _date(d.stat().st_mtime), "used_by": self.used_by(d, uses),
                "files": [{"name": "/".join(f.relative_to(d / "snapshots").parts[1:]), "quant": quant_of(f.name),
                           "size": f.stat().st_size} for f in snaps if f.name.endswith(WEIGHTS)]}

    def _entry(self, p, uses):
        """A folder downloaded from the page (with its META) or a file / folder put by hand."""
        meta_f = p / META if (p / META).exists() else p / LEGACY_META
        meta = json.loads(meta_f.read_text()) if meta_f.exists() else None
        files = [p] if p.is_file() else [f for f in sorted(p.rglob("*"))
                                          if f.is_file() and f.name.endswith(WEIGHTS) and ".cache" not in f.parts]

        def downloaded(f):
            return meta and meta["files"].get(str(f.relative_to(p)), {}).get("downloaded", "")[:10]
        return {"path": p.name, "repo": meta and meta["repo"], "source": "hf" if meta else "local",
                "task": meta and meta.get("task"), "sha": meta and meta["sha"][:7],
                "hf_date": meta and (meta.get("modified") or "")[:10],
                "size": size_of(p), "date": _date(p.stat().st_mtime), "used_by": self.used_by(p, uses),
                "files": [{"name": str(f.relative_to(p)) if f != p else f.name, "quant": quant_of(f.name),
                           "size": f.stat().st_size, "path": str(f.relative_to(self.dir)),
                           "downloaded": downloaded(f), "used_by": self.used_by(f, uses)} for f in files]}

    def path(self, rel):
        """A path under the models folder coming from the page: refuse anything outside it."""
        root, cache = self.dir.resolve(), (self.dir / HF_CACHE).resolve()
        p = (self.dir / rel).resolve()
        if (p == root or not p.is_relative_to(root) or not p.exists()
                or (p.is_relative_to(cache) and not (p.parent == cache and p.name.startswith("models--")))):
            raise LaunchError(tr("lib.bad_path"))
        return p

    def delete(self, rel):
        p = self.path(rel)
        if users := self.used_by(p):
            raise LaunchError(tr("lib.used_by", models=", ".join(users)))
        if self.downloads.busy(p):
            raise LaunchError(tr("lib.downloading"))
        if p.parent == (self.dir / HF_CACHE).resolve():  # hf also cleans the shared blobs
            hf.cache_remove(p.name[8:].replace("--", "/"), p.parent)
        else:
            shutil.rmtree(p) if p.is_dir() else p.unlink()

    def remove_unused(self, file):
        """The file of a model just removed from models.json, unless another model still uses it.
        Inside the models folder the whole entry the library lists goes (download folder, Hugging Face
        cache repo); outside it only a plain file goes, never a folder that may hold anything."""
        if not file or not Path(file).exists():
            return
        f, root = Path(os.path.abspath(file)), Path(os.path.abspath(self.dir))
        if f.is_relative_to(root) and f != root:
            parts = f.relative_to(root).parts
            top = root / parts[0]
            if parts[0] == HF_CACHE and len(parts) > 1:
                top = top / parts[1]
            if not self.used_by(top):
                self.delete(str(top.relative_to(root)))
        elif f.is_file() and not self.used_by(f):
            f.unlink()

    def free(self):
        return shutil.disk_usage(self.dir).free
