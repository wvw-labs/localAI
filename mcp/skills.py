import sys
sys.dont_write_bytecode = True
import os, re
from pathlib import Path
from mcp.server.mcpserver import MCPServer

SKILLS_DIR = Path(
    sys.argv[1] if len(sys.argv) > 1 else os.environ.get("SKILLS_DIR", "./skills")
).resolve()

# Initialisiere den MCPServer (MCP v2.x)
mcp = MCPServer("skills")

def find_skills() -> dict[str, Path]:
    """name -> file. Only skills/<name>/SKILL.md counts; loose .md files
    (like REFERENCE.md or FORMS.md inside a skill) are ignored."""
    skills = {}
    if not SKILLS_DIR.exists():
        return skills
    for p in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        skills[p.parent.name] = p
    return skills

def describe(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    front, body = (m.group(1), text[m.end():]) if m else ("", text)
    d = re.search(r"^description:\s*(.+)$", front, re.M)
    if d:
        return d.group(1).strip().strip("\"'")
    for line in body.splitlines():
        line = line.strip("# ").strip()
        if line:
            return line[:200]
    return ""

def index_text(max_desc: int = 100) -> str:
    lines = [f"- {n}: {describe(p)[:max_desc]}" for n, p in find_skills().items()]
    return "\n".join(lines) or "(none)"

@mcp.tool(
    name="list",
    description="Listet alle aktuell verfügbaren Skills und deren Kurzbeschreibungen auf. Nutze dieses Tool zuerst, um zu sehen, welche Fähigkeiten existieren."
)
def list_skills() -> str:
    return index_text()

@mcp.tool(
    name="read",
    description="Return the full markdown of a skill. Read the relevant skill from list_skills before starting a task."
)
def read_skill(name: str) -> str:
    skills = find_skills()
    if name not in skills:
        available = index_text()
        return f"Unknown skill '{name}'. Available skills:\n{available}"
    return skills[name].read_text(encoding="utf-8")

if __name__ == "__main__":
    mcp.run()
