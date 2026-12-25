"""The application: every service, wired together (the composition root builds it)."""
from dataclasses import dataclass

from . import config
from .infra import gpu
from .infra.power import KeepAwake
from .infra.wingpu import WindowsGpu
from .services.catalog import Catalog
from .services.downloads import Downloads
from .services.engine_metrics import EngineMetrics
from .services.events import EventLog
from .services.hub import HubAdvisor
from .services.leases import Leases
from .services.library import Library
from .services.live import LiveSeries
from .services.swap import Swapper
from .services.model_editor import ModelEditor
from .services.registry import Registry
from .services.settings import Settings
from .services.stats import StatsHistory
from .services.supervisor import Supervisor
from .services.updates import Updates


@dataclass
class App:
    settings: Settings
    registry: Registry
    updates: Updates
    supervisor: Supervisor
    editor: ModelEditor
    downloads: Downloads
    library: Library
    catalog: Catalog
    hub: HubAdvisor
    events: EventLog
    swapper: Swapper
    leases: Leases
    live: LiveSeries


def build():
    # first: sets the language of every message; the models folder can't move during a download
    settings = Settings(config.SETTINGS_FILE, models_busy=lambda: downloads.any_running())
    models_dir = settings.models_dir
    registry = Registry(config.ENGINES_FILE, config.MODELS_FILE, listen_port=config.LISTEN_PORT)
    events = EventLog()
    updates = Updates(registry, config.LOG_DIR, events)
    win_gpu = WindowsGpu()
    win_gpu.start()
    engine_metrics = EngineMetrics(registry)
    supervisor = Supervisor(registry, updates, gpu=gpu.query, keep_awake=KeepAwake(), log_dir=config.LOG_DIR,
                            models_dir=models_dir, default_baseline_mib=config.DEFAULT_BASELINE_MIB,
                            gpu_mem=gpu.process_mib, engine_metrics=engine_metrics,
                            win_gpu=win_gpu.processes, events=events,
                            stats=StatsHistory(config.STATS_FILE))
    downloads = Downloads(models_dir, config.LOG_DIR)
    library = Library(models_dir, registry, downloads)
    catalog = Catalog(config.CATALOG_DIR, registry, config.LOG_DIR, models_dir)
    hub = HubAdvisor(registry, catalog, library, gpu=supervisor.gpu_cached, baseline_mib=supervisor.baseline_mib)
    swapper = Swapper(registry, supervisor, timeout_s=config.SWAP_TIMEOUT_S)
    return App(settings, registry, updates, supervisor, ModelEditor(registry, supervisor, library), downloads, library,
               catalog, hub, events, swapper,
               Leases(registry, supervisor, swapper, requests=engine_metrics.running),
               LiveSeries(registry, lambda: supervisor.snapshot.get("models", {})))
