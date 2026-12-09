# Show HN (copiar título y cuerpo por separado)

**Título (para el campo Title):**
Show HN: Nova – local-first AI agent harness with deny-by-default permissions

**Cuerpo (para el campo URL o el primer comentario, según lo que permita):**

Nova is an open-source (MIT) agent harness for running AI agents on your own machine — local GGUF models or free API tiers (Groq/Gemini).

The premise: a model will eventually fail, so the harness must be trustworthy on its own.

- Permissions are deterministic: exec/write/network/agent/mcp require human approval; reads outside the workspace are denied, and the agent stops instead of arguing with the denial
- Failures are typed (`error`, `incomplete`, `unverified_claim`) — the harness never reports a fabricated success
- Hard budgets (steps/tokens/wall-clock), checkpoints with --rewind/--diff, persistent memory, evidence-returning subagents, MCP client, offline evals blocking in CI

Honest limitation: with a small local model the raw capability is limited; the value is harness parity — safety and reporting don't degrade with the model.

Repo: https://github.com/starlyn2010/NOVA-AI

I'm the author — happy to answer anything, especially about the permission model or the eval setup.

---

## Notas para publicar en HN
- Publicar con la cuenta real (starlyn2010); HN odia el anonimato en Show HN
- Si sube la historia: **responder comentarios en las primeras2 horas** (HN prioriza autores activos)
- No re-postear si flopea (regla de HN: no spam; un solo intento por semana como máximo)
