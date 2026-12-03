"""Application configuration: defaults <- YAML file <- environment variables.

The configuration file is searched at, in order of precedence:
  1. path in the ``CODERAVEN_CONFIG`` environment variable
  2. ``./coderaven.yaml`` (current working directory)
No credentials are ever auto-acquired; API keys are only read from the
environment variable names the user explicitly configures.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"          # localhost by default; see docs/SECURITY.md before exposing
    port: int = 8420
    log_level: str = "INFO"


@dataclass
class DatabaseConfig:
    path: str = "data/coderaven.db"


@dataclass
class AIProviderConfig:
    """One inference endpoint. ``type`` in {ollama, llamacpp, lmstudio, openai_compatible}."""

    name: str = "local"
    type: str = "ollama"
    base_url: str = "http://127.0.0.1:11434"
    api_key_env: str | None = None   # env var name holding a key; never a literal key
    default_model: str = ""
    context_length: int = 8192          # model context window (tokens)
    temperature: float = 0.2
    timeout: float = 600.0              # per-request timeout (seconds)
    max_tokens_per_call: int = 2048     # generation budget
    daily_token_budget: int = 0         # 0 = unlimited
    enabled: bool = False               # disabled until the user configures a real endpoint
    proxy: str | None = None            # CR-043: explicit proxy URL; env proxies are NEVER inherited
    classification_model: str | None = None  # CR-106: optional SAME-PROVIDER model for classification/ack tasks; routing never changes provider
    specialist_models: dict = field(default_factory=dict)  # role/task -> same-provider model id; routing never changes provider
    # P3.1: how long Ollama keeps the model resident after a call ("5m", "0"
    # to unload immediately). 1.1.5 hardcoded 0, forcing a disk reload of the
    # weights between every sequential specialist in one job. RAM policy is
    # still the operator's choice — set "0" to restore unload-after-call.
    keep_alive: str | None = "5m"


@dataclass
class AuditConfig:
    max_concurrent_jobs: int = 2
    max_concurrent_agents: int = 2      # 1 => strictly sequential inference
    enable_verification: bool = True
    verify_min_severity: str = "medium"  # findings at/above this get independent verification
    max_file_chars_in_context: int = 12000
    max_related_files: int = 6
    context_token_reserve: float = 0.5   # fraction of context left for the answer
    agent_output_max_tokens: int = 2048
    default_mode: str = "quick_review"
    trusted_lan_endpoints: list[str] = field(default_factory=list)
    verification_budget: int | None = None  # cap on findings verified per audit; None = unlimited. Deferred findings stay suspected_defect and visible (Phase 4.2)
    # 1.1.1 production-integration controls (CR-105/106/108)
    response_mode: str = "batch"         # batch | compact (CR-105: narrow small-model schemas)
    review_profile: str = "auto"         # auto | quick_review | focused_investigation | intelligent_audit | exhaustive_audit
    retrieval_context: bool = False      # CR-108: relevance-ranked retrieval context in reviewer batches
    retrieval_token_budget: int = 2500   # token budget for per-batch retrieval preamble
    adaptive_routing: bool = True        # CR-106: same-provider classification routing (explicitly configured models only)
    investigation_budget: int = 6        # bounded read-only follow-up requests per reviewer run
    graph_context: bool = False          # CR-117: graph-assisted retrieval channel (independent of lexical retrieval)
    verification_mode: str = "focused"   # focused (investigation pack + critique) | flat (plain prompt)
    merge_strategy: str = "layered"      # layered conservative merge | legacy (exact-key only)
    # 1.1.6 inference-reliability controls (P0.3/P0.4/P1.6/Phase 3). None of
    # these shrink the configured context length, timeout or generation
    # budget — they size the per-batch PROMPT so prefill + generation fit
    # inside the per-request timeout at a disclosed (or measured) pace.
    batch_time_margin_sec: float = 90.0      # wall-clock headroom per request
    assumed_gen_tok_s: float = 8.0           # conservative generation pace until measured
    assumed_prefill_tok_s: float = 60.0      # conservative prefill pace
    failed_inference_budget_sec: float = 1800.0  # max cumulative failed-inference wall time per role before the remaining batches are left PENDING (0 = unlimited)


@dataclass
class IndexingConfig:
    exclusions: list[str] = field(default_factory=lambda: [
        ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
        "dist", "build", "target", ".idea", ".vscode", "*.pyc", "*.min.js",
        "*.lock", "vendor", ".tox", ".mypy_cache", ".pytest_cache", "*.egg-info",
    ])
    max_file_size: int = 2_000_000       # bytes; larger files are excluded from indexing
    max_files: int = 20000
    incremental: bool = True


@dataclass
class TestingConfig:
    """Repository test execution is opt-in and isolated by default."""
    allow_network: bool = False
    sandbox: str = "auto"                # auto | bwrap | unshare | host | off
    allow_weak_sandbox: bool = False     # permit network-only unshare tier (weak)
    memory_limit_mb: int = 2048
    cpu_seconds: int = 600
    timeout: int = 900
    max_output_bytes: int = 2_000_000


@dataclass
class GitHubConfig:
    token_env: str | None = None      # env var name; never stored in DB
    api_base: str = "https://api.github.com"
    require_explicit_write_consent: bool = True


@dataclass
class ReportsConfig:
    output_dir: str = "data/reports"


@dataclass
class Config:
    server: ServerConfig = field(default_factory=ServerConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    data_dir: str = "data"
    repos_dir: str = "data/repos"
    work_dir: str = "data/work"          # isolated working copies for patches/tests
    providers: list[AIProviderConfig] = field(default_factory=lambda: [AIProviderConfig()])
    audit: AuditConfig = field(default_factory=AuditConfig)
    indexing: IndexingConfig = field(default_factory=IndexingConfig)
    testing: TestingConfig = field(default_factory=TestingConfig)
    github: GitHubConfig = field(default_factory=GitHubConfig)
    reports: ReportsConfig = field(default_factory=ReportsConfig)

    # ------------------------------------------------------------------ paths
    def resolve(self, base: Path) -> Config:
        """Make all relative paths absolute relative to ``base`` (app root)."""
        self.base_dir = str(base)
        self.database.path = str(self._abs(base, self.database.path))
        self.data_dir = str(self._abs(base, self.data_dir))
        self.repos_dir = str(self._abs(base, self.repos_dir))
        self.work_dir = str(self._abs(base, self.work_dir))
        self.reports.output_dir = str(self._abs(base, self.reports.output_dir))
        return self

    @staticmethod
    def _abs(base: Path, p: str) -> Path:
        pp = Path(p)
        return pp if pp.is_absolute() else base / pp

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.repos_dir, self.work_dir,
                  self.reports.output_dir, str(Path(self.database.path).parent)):
            Path(d).mkdir(parents=True, exist_ok=True)


_ENV_PREFIX = "CODERAVEN_"


def _apply_env(cfg: Config) -> None:
    """Apply CODERAVEN_SECTION__KEY=value overrides (double underscore = nesting)."""
    mapping = {
        "SERVER__HOST": ("server", "host", str),
        "SERVER__PORT": ("server", "port", int),
        "SERVER__LOG_LEVEL": ("server", "log_level", str),
        "DATABASE__PATH": ("database", "path", str),
        "DATA_DIR": (None, "data_dir", str),
        "REPOS_DIR": (None, "repos_dir", str),
        "WORK_DIR": (None, "work_dir", str),
        "AUDIT__MAX_CONCURRENT_JOBS": ("audit", "max_concurrent_jobs", int),
        "AUDIT__MAX_CONCURRENT_AGENTS": ("audit", "max_concurrent_agents", int),
        "AUDIT__ENABLE_VERIFICATION": ("audit", "enable_verification", lambda v: v.lower() in ("1", "true", "yes")),
        "TESTING__ALLOW_NETWORK": ("testing", "allow_network", lambda v: v.lower() in ("1", "true", "yes")),
        "TESTING__SANDBOX": ("testing", "sandbox", str),
    }
    for env_key, (section, key, cast) in mapping.items():
        raw = os.environ.get(_ENV_PREFIX + env_key)
        if raw is None:
            continue
        try:
            value = cast(raw)
        except (ValueError, TypeError):
            continue
        if section is None:
            setattr(cfg, key, value)
        else:
            setattr(getattr(cfg, section), key, value)


def load_config(config_path: str | None = None, base_dir: str | None = None) -> Config:
    cfg = Config()
    candidates: list[Path] = []
    if config_path:
        candidates.append(Path(config_path))
    elif os.environ.get(_ENV_PREFIX + "CONFIG"):
        candidates.append(Path(os.environ[_ENV_PREFIX + "CONFIG"]))
    candidates.append(Path.cwd() / "coderaven.yaml")
    for cand in candidates:
        if cand.is_file():
            with open(cand, "r", encoding="utf-8") as fh:
                data = yaml.safe_load(fh) or {}
            if not isinstance(data, dict):
                continue
            _merge_dataclass(cfg, data)
            break
    _apply_env(cfg)
    base = Path(base_dir) if base_dir else Path(__file__).resolve().parent.parent
    return cfg.resolve(base)


def _merge_dataclass(obj: Any, data: dict) -> None:
    for key, value in data.items():
        if not hasattr(obj, key):
            continue
        current = getattr(obj, key)
        if isinstance(value, dict) and hasattr(current, "__dataclass_fields__"):
            _merge_dataclass(current, value)
        elif isinstance(current, list) and key == "providers":
            providers: list[AIProviderConfig] = []
            for item in value:
                if isinstance(item, dict):
                    known = {f: item[f] for f in AIProviderConfig.__dataclass_fields__ if f in item}
                    providers.append(AIProviderConfig(**known))
                elif isinstance(item, str):
                    providers.append(AIProviderConfig(name=item))
            setattr(obj, key, providers)
        else:
            setattr(obj, key, value)


def sample_yaml() -> str:
    """Sample configuration without credentials (documented in config.sample.yaml)."""
    return """\
# Kayock CodeRaven sample configuration (no credentials included).
server:
  host: "127.0.0.1"        # keep localhost unless you understand docs/SECURITY.md
  port: 8420
  log_level: "INFO"

database:
  path: "data/coderaven.db"

data_dir: "data"
repos_dir: "data/repos"
work_dir: "data/work"

providers:
  - name: "ollama-local"
    type: "ollama"                 # ollama | llamacpp | lmstudio | openai_compatible
    base_url: "http://127.0.0.1:11434"
    api_key_env: null              # NAME of env var holding a key, never the key itself
    default_model: "qwen2.5-coder:7b"
    context_length: 32768
    temperature: 0.2
    timeout: 600
    max_tokens_per_call: 2048

audit:
  max_concurrent_jobs: 2
  max_concurrent_agents: 2         # 1 => strictly sequential inference
  enable_verification: true
  verify_min_severity: "medium"

indexing:
  incremental: true

testing:
  allow_network: false             # repo tests run offline by default
  sandbox: "auto"

github:
  token_env: null                  # e.g. GITHUB_TOKEN; token is read from env only
  require_explicit_write_consent: true

reports:
  output_dir: "data/reports"
"""
