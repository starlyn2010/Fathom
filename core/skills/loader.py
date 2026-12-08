import os
import yaml
import re

MAX_SKILL_CHARS = 6000
MAX_DESCRIPTION_CHARS = 160


def resolve_skills_dir(base_path: str) -> str:
    """Prefer the .agents/skills convention, keeping the legacy skills/ folder."""
    preferred = os.path.join(base_path, ".agents", "skills")
    return preferred if os.path.isdir(preferred) else os.path.join(base_path, "skills")

class Skill:
    def __init__(self, name: str, path: str, metadata: dict, instructions: str):
        self.name = name
        self.path = path
        self.metadata = metadata if isinstance(metadata, dict) else {}
        self.instructions = (instructions or "").strip()[:MAX_SKILL_CHARS]

    @property
    def description(self) -> str:
        text = self.metadata.get("description") or self.metadata.get("summary") or ""
        return " ".join(str(text).split())[:MAX_DESCRIPTION_CHARS]

    def __repr__(self):
        return f"<Skill {self.name} - {self.description}>"

class SkillLoader:
    """
    Cargador modular de Habilidades (Skills) para Nova.
    Sigue el estándar de carpetas con archivos SKILL.md.
    """
    def __init__(self, skills_dir: str = None):
        if skills_dir is None:
            # Por defecto 'skills/' del proyecto
            self.skills_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "skills")
        else:
            self.skills_dir = skills_dir
        
        self.skills = {}
        self.load_all()

    def load_all(self):
        self.skills = {}
        if not os.path.isdir(self.skills_dir):
            return

        try:
            folders = sorted(os.listdir(self.skills_dir))
        except OSError:
            return
        for folder in folders[:100]:
            if folder.startswith("."):
                continue
            folder_path = os.path.join(self.skills_dir, folder)
            if os.path.isdir(folder_path) and not os.path.islink(folder_path):
                skill_md_path = os.path.join(folder_path, "SKILL.md")
                if os.path.isfile(skill_md_path):
                    skill = self._parse_skill(folder, skill_md_path)
                    if skill:
                        self.skills[folder] = skill

    def _parse_skill(self, name: str, file_path: str) -> Skill:
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()

            # Extraer YAML Frontmatter (si existe)
            metadata = {}
            instructions = content
            
            match = re.search(r"^---(.*?)---", content, re.DOTALL)
            if match:
                try:
                    metadata = yaml.safe_load(match.group(1))
                    instructions = content[match.end():].strip()
                except Exception:
                    pass

            return Skill(name, os.path.dirname(file_path), metadata, instructions)
        except Exception as e:
            print(f"Error cargando skill {name}: {e}")
            return None

    def get_skill_instructions(self, skill_name: str) -> str:
        skill = self.skills.get(str(skill_name or "").strip())
        if not skill:
            return ""
        return f"### Skill: {skill.name}\n{skill.description}\n\n{skill.instructions}"[
            :MAX_SKILL_CHARS
        ]

    def list_skills(self):
        return sorted(self.skills)

    def catalog(self):
        """Name + description only: progressive disclosure keeps the prompt small."""
        return [
            {"name": name, "description": self.skills[name].description}
            for name in self.list_skills()
        ]
