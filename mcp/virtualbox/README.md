# virtualbox — MCP-Server für VirtualBox

stdio-MCP-Server, der VMs über die VirtualBox-SOAP-API verwaltet (erstellen, starten, Konfigurieren, Snapshots). Nutzt ausschliesslich SOAP — kein VBoxManage.

- **Voraussetzung Host:** VirtualBox Web Service aktiv, z.B. `vboxwebsrv --port 18083 --host 127.0.0.1`
- **Zugangsdaten:** als Umgebungsvariablen, in `mcp/mcp.json` per `bash -c` gesetzt: `VBOX_URL` (Default `http://host.docker.internal:18083/`), `VBOX_USER`, `VBOX_PASSWORD`.
- **WSDL:** `virtualbox.wsdl` liegt im gleichen Ordner und wird vom Skript dort geladen — beim Verschieben beide Dateien zusammen behalten.
- **Laufzeit:** Python 3 + `mcp`, `zeep`, `requests` (im llama-Image per pip installiert).
- **Serial-Konsole:** VMs bekommen einen Unix-Socket (z.B. `/workspace/mcp/vms/<VMNAME>`), Zugriff per `socat` — Ablauf im Skill `mcp/skills/virtualbox/SKILL.md`.
- **Start:** über `mcp/mcp.json` (`/mcp/virtualbox/virtualbox.py`), Timeout 30 s.
