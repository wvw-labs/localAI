# llms — MCP-Server für autonome Agent-Aufgaben

stdio-MCP-Server, der Hintergrund-Worker startet: ein Worker-Prozess führt das Modell mit seinen Tools bis zur endgültigen Antwort, Zustand pro Aufgabe als JSON.

- **Tools:** `ask_qwen` (synchron, max. 120 s — deshalb in `mcp.json` Timeout 150000 ms) und `start_task`/Status-Abfragen (asynchron, laufen detached weiter).
- **Ziel-Server:** eigene llama.cpp-API. Default `http://llama:8080` (Env `LLAMA_BASE_URL`); die zweite Instanz setzt in `compose.yaml` `LLAMA_BASE_URL=http://llama2:8080`.
- **Tool-Ausführung:** läuft über den `/tools`-Endpunkt des llama-servers (dort landet alles im `tools`-Container).
- **Aufgaben-Status:** `JOBS_DIR` (Default `/tmp/llms_jobs`), überlebt MCP-Server-Neustarts.
- **Wichtig:** eigene Tools (`llms_*`) sind für Sub-Agenten ausgeschlossen (Recursion-Schutz, Env `TASK_EXCLUDE_PREFIXES`).
- **Laufzeit:** Python 3 + `mcp`-Paket (im llama-Image per pip installiert), sonst nur Standardbibliothek.
- **Start:** über `mcp/mcp.json` (`/mcp/llms/llms.py`).