# Guion: vídeo demo de30 segundos (para Shorts / TikTok / X)

**Formato:** vertical9:16 si es para Shorts/TikTok, o16:9 para X/YouTube. OBS grabando la pantalla,1080p60, cortes rápidos, subtítulos grandes siempre visibles (la mayoría mira sin sonido).

| Tiempo | Pantalla | Voz / texto en pantalla |
|---|---|---|
| 0–3 s | Negro → pregunta en grande | **"¿Le darías permiso a una IA para tocar tus archivos?"** |
| 3–8 s | Nova GUI pidiendo aprobación (el prompt real `¿Autorizar? [s/N]`) | "Esta pide permiso para TODO: escribir, ejecutar, red..." |
| 8–12 s | Se deniega → mensaje `denied` + el agente PARA | "Y si se lo niegas... no insiste. Se detiene." |
| 12–19 s | Auditoría en vivo: pasos `read_file → success` y aparece la tabla | "Auditó5 proyectos en2 minutos.0 archivos tocados." |
| 19–24 s | Terminal: `python nova.py --rewind` → diff de cambios | "Cada paso es reversible: rewind con diff." |
| 24–27 s | Logo/banner de Nova + `MIT · open source` | "Corre gratis con APIs o100% offline en tu laptop." |
| 27–30 s | Repo de GitHub + estrella animada | **"Nova. Link en la bio. Una estrella ayuda 🔥"** |

## Notas de grabación
- Grabar la **demo real** de la auditoría de hoy (ya la tenemos: pasos `read_file → success`, tabla final) — nada de mockups
- Dejar UN frame del prompt de aprobación bien visible (es el gancho visual)
- Música: algo neutro bajo, o nada (la voz manda)
- Subtítulo el `denied` en rojo — es el momento viral del vídeo
