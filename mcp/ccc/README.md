# ccc — MCP-Server für media.ccc.de

stdio-MCP-Server, der die Vorträge des Chaos Computer Club durchsucht.

- **Tool:** `search_talks(query)` — sucht auf media.ccc.de, liefert max. 10 Treffer der letzten 4 Jahre (Titel, Beschreibung, URL).
- **Laufzeit:** Python 3 + `mcp`-Paket (im llama-Image per pip installiert), sonst nur Python-Standardbibliothek.
- **Voraussetzung:** Internetzugang aus dem llama-Container (Such-API: `media.ccc.de/public/events/search`).
- **Start:** über `mcp/mcp.json` (`/mcp/ccc/ccc.py`), Timeout 30 s.
- **Konfiguration:** keine, keine Umgebungsvariablen.
