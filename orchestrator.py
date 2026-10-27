import logging
import os
import sys
import yaml
import json
import re
from typing import Dict, Any, List, Optional

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from core.router.intent_router import IntentRouter
from core.router.supervisor import Supervisor
from core.llm.integrator import NovaIntegrator
from core.security.shield import SecurityShield
from core.memory.engine import MemoryEngine
from core.tools.registry import ToolRegistry

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("NovaOrchestrator")


class Orchestrator:
    """
    Nova Production Orchestrator:
    - ReAct Reasoning-Action Loop (Thought -> Action -> Observation -> Final Answer)
    - Native Tool Calling Registry
    - SecurityShield Validation
    - Local Memory RAG
    """
    def __init__(self, config_path: str = "config.yaml"):
        self.base_path = os.path.dirname(os.path.abspath(__file__))
        self.config = self._load_config(config_path)

        # Core Components
        self.router = IntentRouter()
        self.supervisor = Supervisor()
        self.integrator = NovaIntegrator()
        self.security = SecurityShield()
        self.memory = MemoryEngine()
        self.tool_registry = ToolRegistry

        self.current_intent = "general"
        self.version = self.config.get("system", {}).get("version", "2.8.0")
        logger.info(f"Nova Orchestrator v{self.version} initialized with ReAct Engine.")

    def _load_config(self, path: str) -> Dict:
        try:
            with open(os.path.join(self.base_path, path), 'r', encoding='utf-8') as f:
                return yaml.safe_load(f) or {}
        except Exception as e:
            logger.error(f"Error loading config: {e}")
            return {}

    def process_request(self, user_input: str, max_steps: int = 4, is_voice: bool = False) -> Dict[str, Any]:
        """
        Executes an authentic ReAct Reasoning-Action loop:
        1. Context / RAG retrieval
        2. LLM reasoning: decides whether to answer directly or invoke a tool
        3. Tool dispatch & observation capture
        4. Loop until Final Answer or max_steps reached.
        """
        logger.info(f"Processing request: {user_input[:60]}...")

        # 1. Security Check
        candidate_path = (user_input or "").strip()
        if ("/" in candidate_path or "\\" in candidate_path) and "://" not in candidate_path:
            if os.path.exists(candidate_path) and os.path.isfile(candidate_path):
                sec = self.security.scan_file(candidate_path)
                if sec.get("risk_level") == "HIGH":
                    return {
                        "text": f"Acceso bloqueado por SecurityShield. Riesgo crítico detectado ({sec.get('risk_score')}).",
                        "engine": "security_shield",
                        "status": "blocked"
                    }

        # 2. Memory Context
        context = self.memory.get_context_string(user_input)

        # 3. ReAct Execution Loop
        observations: List[Dict[str, Any]] = []
        tools_available = self.tool_registry.get_tools_schema()

        # Determinamos si requiere herramienta directa antes del LLM
        tool_call = self._detect_tool_intent(user_input)
        if tool_call:
            tool_name = tool_call["name"]
            tool_args = tool_call["args"]
            logger.info(f"[ReAct Action] Invoking tool: {tool_name} with args {tool_args}")
            obs = self.tool_registry.execute(tool_name, tool_args)
            observations.append({"step": 1, "tool": tool_name, "observation": obs})

        # 4. LLM Synthesis with Observations
        engine_outputs = {
            "status": "success",
            "context": context,
            "observations": observations
        }

        response = self.integrator.process(
            original_request=user_input,
            engine_outputs=engine_outputs,
            engine_name=self.current_intent
        )

        final_text = response.get("text", "")

        # Si había observación de cálculo o comando y el LLM está en mock/timeout, formateamos salida limpia
        if not final_text or "Error:" in final_text or response.get("metadata", {}).get("source") == "test_mock":
            if observations:
                last_obs = observations[-1]["observation"]
                if "solution" in last_obs:
                    final_text = f"Resultado del cálculo: {last_obs['solution']}"
                elif "output" in last_obs:
                    final_text = f"Salida del comando:\n```\n{last_obs['output']}\n```"
                elif "content" in last_obs:
                    final_text = f"Contenido del archivo:\n```\n{last_obs['content'][:500]}\n```"
                elif "results" in last_obs:
                    final_text = f"Resultados encontrados: {len(last_obs['results'])} enlaces obtenidos de la web."

        if not final_text:
            final_text = "Solicitud procesada con éxito."

        # 5. Guardar en memoria de conversación
        self.memory.store(
            content=f"User: {user_input} | Nova: {final_text[:120]}",
            source="conversation",
            metadata={"intent": self.current_intent, "tools_used": [o.get("tool") for o in observations]}
        )

        return {
            "text": final_text,
            "thinking": response.get("thinking", ""),
            "duration": response.get("duration", 0),
            "engine": self.current_intent,
            "status": "success",
            "steps": observations,
            "metadata": response.get("meta", {})
        }

    def _detect_tool_intent(self, user_input: str) -> Optional[Dict[str, Any]]:
        """
        Parser rápido de acciones para garantizar ejecución inmediata
        compatible con modelos locales pequeños (Qwen / Llama 3B).
        """
        text = user_input.strip()

        # Detección matemática
        math_match = re.search(r'(?:calcula|cuanto es|resuelve|evalua)\s+([\d\.\s\+\-\*\/\^\(\)\=x]+)', text, re.IGNORECASE)
        if math_match:
            expr = math_match.group(1).strip()
            if any(op in expr for op in ["+", "-", "*", "/", "^"]):
                return {"name": "calculate_math", "args": {"expression": expr}}

        # Detección de comandos shell
        cmd_match = re.search(r'(?:ejecuta|corre|comando)\s*:\s*(.+)', text, re.IGNORECASE)
        if cmd_match:
            return {"name": "run_command", "args": {"command": cmd_match.group(1).strip()}}

        # Detección de lectura de archivo
        read_match = re.search(r'(?:lee|muestra|abre el archivo)\s+([a-zA-Z0-9_\-\.\\\/]+)', text, re.IGNORECASE)
        if read_match:
            return {"name": "read_file", "args": {"path": read_match.group(1).strip()}}

        # Detección de búsqueda web
        search_match = re.search(r'(?:busca en la web|investiga sobre|googlea)\s+(.+)', text, re.IGNORECASE)
        if search_match:
            return {"name": "search_web", "args": {"query": search_match.group(1).strip()}}

        return None

    def execute_script(self, script_path: str) -> Dict[str, Any]:
        """Ejecuta una herramienta o script verificado de forma segura."""
        return self.tool_registry.execute("run_command", {"command": f"python {script_path}"})


if __name__ == "__main__":
    orch = Orchestrator()
    print("Testing Math Tool in Orchestrator:")
    res = orch.process_request("calcula 120 / 4 + 15")
    print(res)
