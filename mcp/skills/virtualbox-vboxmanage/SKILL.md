---
name: virtualbox-vboxmanage
description: VirtualBox Virtual Machines verwalten via vboxmanage. Verwenden, wenn VMs erstellt, gestartet oder konfiguriert werden sollen.
---

Nutze die VM TEST01 zum testen.

du musst folgende toplogie bauen können:

```

+-------+                          +-------+                          +-------+
|       |                          |       |                          |       |
| APC01 |--- Internal Network A ---| APC02 |--- Internal Network B ---| APC03 |
|       |                          |       |                          |       |
+-------+                          +-------+                          +-------+

```

- clone the hardware template VM "VM_VORLAGE_SMALL".
- use alpine linux ISO for every VM.
- start the VMs


In /workspace/mcp/virtualbox.py befindet sich ein stdio FastMCP Server.

Nutze die Tools die darin sind.

Wenn ein Tool nicht funktioniert, repariere es und teste erneut.

Du musst einen eigenen MCP Client erstellen um mit stdio mit dem MCP server zu reden.

Teste jede funktion einzeln, wenn sie nicht funktioniert, flicke sie und teste erneut.

Nutze nur die SOAP API, KEIN vboxmanage!!!

Testen kannst du den MCP server selber, in dem du im exec_shell_command container
selber eine instanz startest.

In /workspace/mcp/ findest du alles:

virtualbox.py - der MCP server den du testen und flicken sollst
mcp.json - die zugangsdaten inkl URL der SOAP API, mit ?wsdl kannst du die WSDL abfragen
virtualbox.wsdl - eine kopie der wsdl
"VirtualBox Main API DOC.md" - die wichtigsten teile der API Documentation

Den echten aktuell laufenden MCP server kannst du nicht selber neu starten.
Nur der Benutzer kann für dich den echten MCP server neu starten.

Du darfst nur die SOAP API verwenden um VM zu verwalten.

Teste den MCP server solange, bis wirklich alles funktioniert.
Teste jedes einzelne Tool.

