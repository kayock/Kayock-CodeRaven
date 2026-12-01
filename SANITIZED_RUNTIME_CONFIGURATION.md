# SANITIZED_RUNTIME_CONFIGURATION.md

Publication-safe description of the 1.1.5 Station/Portable layout.  
**Does not** contain API keys (none were used). Real LAN addresses and `coderaven.yaml` stay on the operator machine (`coderaven.yaml` is gitignored).

## Topology

```
[Operator browser]
        |
        v
[Station]  CodeRaven 1.1.5  127.0.0.1:8420
           optional LAN reverse-proxy (systemd user unit, Host/Origin checks)
        |
        |  HTTP, trusted LAN only
        v
[Portable] Ollama  :11434   keep_alive 0, models Q4_K_M on disk
           llama.cpp llama-server :11435
             --alias als-bryce-q4km -c 32768 --timeout 600
             --sleep-idle-seconds 120 --no-jinja -ngl 0
```

Station Ollama is **disabled** in config (`ollama-station.enabled: false`) so it cannot be a silent fallback.

## Provider block (placeholders)

```yaml
providers:
  - name: ollama-portable
    type: ollama
    base_url: http://<PORTABLE_HOST>:11434
    default_model: cr-qwen-coder-7b
    classification_model: cr-qwen-coder-3b
    specialist_models:
      general: cr-qwen-coder-7b
      python_review: cr-code-review-critic-7b
      security: cr-qwen-coder-7b
      vulnerability: kayock-whiterabbitneo-7b
      logic: cr-debug-v3-3b
      debug: cr-debug-v3-3b
      cross_file: cr-qwen-coder-14b
      adversarial: cr-code-review-critic-7b
      false_positive: cr-qwen-coder-14b
      patch: cr-qwen-coder-7b
      complex_reasoning: cr-qwen-coder-14b
    context_length: 32768
    timeout: 600
    max_tokens_per_call: 4096
    enabled: true
  - name: llamacpp-portable
    type: llamacpp
    base_url: http://<PORTABLE_HOST>:11435
    default_model: als-bryce-q4km
    context_length: 32768
    timeout: 600
    max_tokens_per_call: 4096
    enabled: true
```

## Audit block (recommended vs what ran)

What ran on Station at handoff:

```yaml
audit:
  max_concurrent_jobs: 1
  max_concurrent_agents: 1
  enable_verification: true
  verify_min_severity: medium
  verification_budget: 8
  trusted_lan_endpoints: ["<PORTABLE_HOST>"]
  response_mode: compact
  review_profile: intelligent_audit   # SEE P1.1 — recommend auto
  retrieval_context: true
  graph_context: true
  verification_mode: focused
  merge_strategy: layered
```

**Recommend for 1.1.6:** `review_profile: auto` so Full Repository stays exhaustive.

## Models (already on Portable; do not re-download)

Ollama names observed via `/api/tags`: `cr-qwen-coder-7b`, `cr-qwen-coder-14b`, `cr-qwen-coder-3b`, `cr-code-review-critic-7b`, `cr-debug-v3-3b`, `kayock-whiterabbitneo-7b`, `als-bryce-q4km` (Ollama tag exists but **load fails** on 0.32.15), plus unrelated lab models not used by CodeRaven.

Bryce **must** be served by llama.cpp, not Ollama: GGUF tensor `ssm_beta_alpha.weight` vs Ollama qwen35 `ssm_beta.weight`.

## Bindings

- App: `127.0.0.1:8420`
- DB: `data/coderaven.db` (gitignored)
- GitHub token: `github.token_env: null` (no token in this install)

## Hardware (recorded at handoff, idle)

- Station: Linux, ~22 GiB RAM, 4 cores (CodeRaven process only).
- Portable: ~45 GiB RAM, Quadro P2000 4 GiB. llama.cpp idle RSS ~3.0 GiB; Ollama serve ~31 MiB with no model loaded; GPU 8 MiB / 0%.
