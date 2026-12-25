# mcp.json — MCP-Server-Konfiguration

Zentrale Konfiguration der MCP-Server, die der llama.cpp-Server über `--mcp` lädt. Die Server laufen **im llama-Container** (`/mcp` ist dort schreibgeschützt gemountet). Server mit eigenem Unterordner haben dort eine detaillierte README:

| Server | Start | Timeout | Details |
|---|---|---|---|
| ccc | `/mcp/ccc/ccc.py` | 30 s | [ccc/README.md](ccc/README.md) |
| skills | `/mcp/skills/skills.py /mcp/skills` | 30 s | [skills/README.md](skills/README.md) |
| llms | `/mcp/llms/llms.py` | 150 s | [llms/README.md](llms/README.md) |
| virtualbox | Python-Script, SOAP via `host.docker.internal:18083` | 30 s | [virtualbox/README.md](virtualbox/README.md) |
| lightpanda | `lightpanda mcp` | 30 s | s. u. |
| playwright | `docker run mcr.microsoft.com/playwright/mcp` | Default | s. u. |

## lightpanda (kein eigener Unterordner)

Headless-Browser fürs KI-Agenten-Browsing. Das Binary ist im llama-Image vorinstalliert (`.deb`-Release von GitHub, siehe `llamAmpere/Dockerfile`), deshalb hier nur der Einstieg in `mcp.json`:

- **Command:** `lightpanda mcp` — der Server startet als eigener Prozess im llama-Container.
- **Keine Volumes/Env nötig**, kein externes Image.

## playwright (kein eigener Unterordner)

Der Server läuft **nicht im llama-Container selbst**, sondern der llama-Container startet ihn bei Bedarf als Sidecar per `docker run` — möglich, weil `/var/run/docker.sock` in den llama-Dienst gemountet ist. Wichtige Punkte in `mcp.json`:

- **Image:** `mcr.microsoft.com/playwright/mcp`.
- **Host-Pfad anpassen!** `-v /home/username/localAI/workspace:/workspace` — der linke Pfad ist der **Host-Pfad** des lokalen Klons und muss auf das eigene Verzeichnis gezeigt werden (z. B. `/home/tux/localAI/workspace:/workspace`). Sonst mountet der Container einen leeren/falschen Pfad.
- **`--network localai_default`**: das compose-Netzwerk des Projekts (Projektname klein geschrieben), damit der Browser die llama-API im Netz erreichen kann.
- **`PLAYWRIGHT_MCP_OUTPUT_DIR=/workspace`**: Screenshots/Traces landen in `./workspace` auf dem Host (rechts vom `:` ist der Container-Pfad).
- **`PLAYWRIGHT_MCP_SNAPSHOT_MODE=none`**: kein Snapshot-Modus, rein interaktiv.
- **`-i --rm --init`**: stdio-Betrieb (MCP), Container nach Beendigung aufräumen, sauberer Prozess-Terminierung.
- **Kein `timeout_ms` gesetzt** → es gilt der Default-Timeout des llama-servers.

### Einmalig vor dem ersten Start: Image pullen

Das Playwright-Image ist gross. Beim allerersten Aufruf würde es live gepullt und der MCP-Server-Start kann in einen Timeout laufen. Deshalb **einmalig manuell** auf dem Host:

```bash
docker pull mcr.microsoft.com/playwright/mcp
```

Danach startet `docker run` sofort vom lokalen Cache.
