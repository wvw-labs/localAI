# skills — MCP-Server für Skills

stdio-MCP-Server, der die Markdown-Skills in diesem Ordner als Werkzeuge verfügbar macht.

- **Tools:** `list` (alle Skills mit Kurzbeschreibung) und `read(name)` (volles Markdown eines Skills).
- **Skill-Format:** nur Unterordner mit `SKILL.md` werden gelesen: `skills/<name>/SKILL.md`. Lose `.md`-Dateien (z.B. REFERENCE.md) ignoriert der Server.
- **Zusätzliche Skills:** mit `./install-skills.sh -d mcp/skills` aus dem Anthropic-Repo nach hier installieren (siehe README im Projektroot, Kapitel „Hilfsskripte").
- **Laufzeit:** Python 3 + `mcp`-Paket (im llama-Image per pip installiert).
- **Start:** über `mcp/mcp.json` (`/mcp/skills/skills.py /mcp/skills`), Timeout 30 s.
- **Konfiguration:** Skills-Verzeichnis als erstes Kommandozeilen-Argument (in `mcp.json` gesetzt), alternativ Env `SKILLS_DIR`.