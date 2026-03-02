# Example tickets dataset

### T-001

- title: Ajustar errores tipográficos en README y validar enlaces
- complexity_expected: SIMPLE
- baseline_model: litellm_proxy/gpt-5-mini
- success_criteria:
  - typo corregido
  - sin romper formato markdown
  - enlaces principales validos

### T-002

- title: Agregar target make para reiniciar un solo servicio
- complexity_expected: SIMPLE
- baseline_model: litellm_proxy/gpt-5-mini
- verify_cmds:
  - python3 -c "import subprocess,sys; out=subprocess.check_output(['make','help'], text=True); sys.exit(0 if ('restart-litellm' in out and 'restart-openhands' in out) else 1)"
- success_criteria:
  - target funcional
  - `make help` actualizado
  - no rompe targets existentes

### T-003

- title: Añadir script de healthcheck extendido para LiteLLM
- complexity_expected: MEDIUM
- baseline_model: litellm_proxy/gpt-5-mini
- verify_cmds:
  - test -f scripts/healthcheck_litellm.sh
- success_criteria:
  - valida endpoint y auth
  - salida clara de errores
  - no dependencias extra

### T-004

- title: Documentar troubleshooting para OpenHands + LiteLLM
- complexity_expected: MEDIUM
- baseline_model: litellm_proxy/gpt-5-mini
- success_criteria:
  - guia paso a paso
  - cubre errores de conexion y auth
  - comandos de verificacion incluidos

### T-005

- title: Mejorar heuristica de routing para consultas multi-turno
- complexity_expected: COMPLEX
- baseline_model: litellm_proxy/gpt-5-mini
- success_criteria:
  - ajuste en callback con justificacion
  - pruebas manuales reproducibles
  - no regresion en casos simples

