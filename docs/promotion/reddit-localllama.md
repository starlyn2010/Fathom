# Post para r/LocalLLaMA (Reddit)

**Título:**
I built Nova: a local-first AI agent harness with deny-by-default permissions (open source, MIT)

---

Hey r/LocalLLaMA,

I've been building **Nova**, an agent harness (not another chat wrapper) designed around one idea: *the harness should be trustworthy even when the model isn't*.

**What it does:**
- ReAct loop (read → act → observe → correct) over local GGUF via `llama_cpp`, or Ollama, or cloud APIs (Groq/Gemini) when you want a stronger brain
- **Deny-by-default permissions**: `exec`, `write`, `network`, `agent` and `mcp` tools require human approval; reads outside the workspace are denied automatically, and the agent does not retry or argue — it stops and says `denied`
- **It never fakes success**: when the model fails, the harness reports `error` / `incomplete` / `unverified_claim` instead of inventing a completed task
- Hard budgets (steps / tokens / wall-clock), typed error feedback, checkpoints with `--rewind` and `--diff`, persistent memory, subagents that return evidence (files actually read) + confidence, MCP client, offline evals blocking in CI

**Why local:** the whole point is running agents on your own machine with your own model. I've audited it on a 15.9 GB laptop: with a tiny local model it's limited (honest: it does NOT beat frontier models on raw capability), but the harness layer holds up — permissions, budgets and reporting behave the same regardless of the model.

Windows today (`setup_nova.bat`), MIT license, zero telemetry, `.env` keys never touch the repo.

Repo: https://github.com/starlyn2010/NOVA-AI

I'd genuinely love brutal feedback — especially from people running bigger local setups: what would make you actually use this daily?

*(Full disclosure: I'm the author.)*
