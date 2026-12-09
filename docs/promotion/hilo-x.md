# Hilo para X / Twitter (español)

**Tweet 1 (gancho):**
Le dije a mi IA que auditara mis proyectos 🧐

Primer intento: intentó leer una carpeta fuera de su espacio de trabajo → DENEGADO. No insistió, no se saltó la permiso, paró.

Esa es la clase de agente que quiero en mi laptop.

🧵 Cómo construí Nova:

**Tweet 2:**
Nova = arnés de agentes local-first (MIT, open source):

→ Corre con GGUF en tu laptop O con APIs gratis (Groq/Gemini)
→ Permisos deny-by-default: borrar/escribir/ejecutar = aprobación humana SIEMPRE
→ Presupuestos duros de pasos, tokens y tiempo

**Tweet 3:**
Lo que me orgullea: NUNCA inventa éxito.

Si el modelo falla, el harness declara `error`, `incomplete` o `unverified_claim` y termina. Cero alucinaciones disfrazadas de "tarea completada".

**Tweet 4:**
Features serias:
• Checkpoints con `--rewind` y `--diff` (deshaces código + conversación)
• Memoria persistente entre sesiones
• Subagentes que devuelven evidencia (archivos leídos) + confianza
• Cliente MCP · evals bloqueantes en CI

**Tweet 5:**
Demo real de hoy: auditoría de solo lectura de5 proyectos → tabla en132s con Groq (gratis) →0 archivos modificados.

El modelo ayuda. El arnés es el que responde por él.

**Tweet 6 (cierre):**
Open source: https://github.com/starlyn2010/NOVA-AI

Si te interesa la IA local con permisos de verdad, una estrellita ayudaría muchísimo ⭐

#opensource #AI #LocalLLM #buildinpublic
