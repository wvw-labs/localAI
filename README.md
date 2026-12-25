# Lokale KI in Docker mit llama.cpp/llamAmpere auf Nvidia mit CUDA oder AMD mit Vulkan

Plattform:     KDE neon / Ubuntu 24.04
letzter Test:  2026-12-25

Um möglichst viel VRAM für das LLM zur Verfügung zu haben, wird ein Bare Metal Headless Ubuntu Server empfohlen.

Ziel dieses Tutorials ist eine vollständige, lokal laufende KI-Umgebung in Docker unter KDE neon (Ubuntu 24.04) -
mit voller GPU-Beschleunigung für NVIDIA (CUDA) oder AMD (Vulkan), OpenAI-kompatibler API sowie
integriertem Agentic-Work-Support über MCP-Tools, Headless-Browser und eine abgeschottete Sandbox-Umgebung.

Am Ende steht eine selbst gebaute KI Umgebung bereit mit:

- Inferenz-Engine mit OpenAI-kompatibler API für Chat Completions, Responses & Embeddings
  - [llama.cpp](https://github.com/ggml-org/llama.cpp) CUDA/Vulkan und viele andere
  - [llamAmpere](https://github.com/JakeATX/llamAmpere) für Nvidia Ampere GPUs optimiert
- Chat Interface
  - [llama WebUI](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) eingebautes Web-Interface im `llama-server`
  - [llama TUI](https://github.com/cryptotux24/llama-tui) Terminal-Client mit `/tools`-Unterstützung, inkl. `llama-stats` Dashboard
- Tool Nutzung
  - [MCP](https://modelcontextprotocol.io/) Server im `llama-server` via /tools
    - [Lightpanda](https://github.com/lightpanda-io/browser) Headless-Browser speziell für KI
  - Tools Container für den MCP Server (abgeschottete Alpine Linux Umgebung)
    - **Dokumente & Suche:**
      - [MarkItDown](https://github.com/microsoft/markitdown) Office, PDF & Co. in Markdown umwandeln
      - [Poppler](https://poppler.freedesktop.org/) PDF-Werkzeuge wie `pdftotext` & `pdfinfo`
      - [ripgrep](https://github.com/BurntSushi/ripgrep) Schnelle Volltextsuche im `/workspace`
      - [tree](https://oldmanprogrammer.net) Verzeichnisstrukturen übersichtlich darstellen
    - **Datenverarbeitung & APIs:**
      - [jq](https://jqlang.org) & [yq](https://github.com/mikefarah/yq) JSON- und YAML-Dateien filtern & bearbeiten
      - MariaDB Client
      - PostgreSQL Client
    - **Entwicklung & Netzwerk:**
      - Python 3 & Alpine build-base Skripte ausführen & C/C++/Rust kompilieren
      - Git & OpenSSH Client
      - Bash


Die Reihenfolge ist wichtig:

 - erst wird das System aufgeräumt und vorbereitet,
 - dann kommt Docker,
 - danach Treiber,
 - CUDA
 - und das Container Toolkit, das Docker und GPU verbindet.

Zum Schluss folgen optionale Limits für die GPU und der Bau von llama.cpp/llamAmpere.

Getestete Versionen:

- Docker Engine 29.9.1
- Nvidia Treiber 615
- Cuda 13.4
- Container Toolkit 1.20

## Vorbereitung des Systems - Hardware

Hinweis: Secure Boot muss im UEFI deaktiviert sein, da sonst unsignierte Kernel-Module blockiert werden.

Im Firmware Setup (BIOS) sicherstellen, dass `Above 4G Decoding` und `Resizable BAR` aktiv ist.
Je nach Hersteller heissen die Menüs leicht unterschiedlich, die Schritte sind aber gleich:

 1. CSM (Compatibility Support Module) deaktivieren
 2. Above 4G Decoding / Encoding aktivieren
 3. Resizable BAR aktivieren (heisst bei manchen Boards Re-Size BAR Support oder Smart Access Memory)

Ein FAQ Beispiel dazu von [ASUS](https://www.asus.com/de/support/faq/1046107).

Zuerst prüfen, ob die Grafikkarte vom System überhaupt gesehen wird.
`lspci` listet alle PCI-Geräte auf, `grep -i nvidia` filtert die NVIDIA-Karte heraus.
Erscheint hier nichts, hilft auch der beste Treiber nicht.

```bash
lspci | grep -i nvidia
```

Mit der PCI-ID, der ersten Zahl auf jeder Zeile, z.B.: `05:00.0`, kann nun geprüft werden, ob die GPU `Resizable BAR` unterstützt:

```bash
sudo lspci -vv -s <ID> | grep -A 8 -i "Resizable BAR"
```

Mit der fiktiven ID also so:
```bash
sudo lspci -vv -s "05:00.0" | grep -A 8 -i "Resizable BAR"

        Capabilities: [bb0 v1] Physical Resizable BAR
                BAR 0: current size: 16MB, supported: 16MB
                BAR 1: current size: 256MB, supported: 64MB 128MB 256MB
                BAR 3: current size: 32MB, supported: 32MB

```

Bei dieser GPU war ein VBIOS Update der GPU nötig. Danach zeigte die obige Abfrage das ganze VRAM von 24GB.
BIOS Update Werkzeuge für AMD & Nvidia unter Linux finden sich bei [TechPowerUp](http://www.techpowerup.com/download/bios-flashing/).
BIOS Updates am Besten direkt beim Hersteller der entsprechenden GPU beziehen. Sollte dieser keine solchen Anbieten, kann auf deren [VBIOS Sammlung](https://www.techpowerup.com/vgabios/) ausgewichen werden.

## Vorbereitung des Systems - Software

Danach wird das System auf den neuesten Stand gebracht.
Das ist wichtig, weil Kernel und Kernel-Header zusammenpassen müssen.
Der NVIDIA-Treiber wird nämlich als Kernel-Modul gebaut.

```bash
sudo apt update && sudo apt upgrade -y
```

Auf AMD Rechnern mit Vulkan entfällt natürlich alles Nvidia spezifisches in den folgenden Abschnitten.
Vulkan sollte bereits vorhanden sein, sicherheitshalber kann dies als manuell installiert festgelegt werden:

```bash
sudo apt install mesa-vulkan-drivers libvulkan1
```

Nun kommen die Grundwerkzeuge:

Compiler und Build-Tools (`build-essential`),
Hilfsprogramme zum Verwalten von Paketquellen und Downloads (`software-properties-common`, `curl`, `wget`, `ca-certificates`, `gnupg2`)
und die Kernel-Header für den aktuell laufenden Kernel (`linux-headers-$(uname -r)`).
Ohne die Header kann der Treiber sein Kernel-Modul nicht bauen.

```bash
sudo apt install -y build-essential software-properties-common curl wget ca-certificates gnupg2 git linux-headers-$(uname -r)
```

Jetzt wird alles entfernt, was mit NVIDIA, CUDA oder cuBLAS zu tun hat.
So erhält man einen sauberen Zustand und vermeidet Versionsmischmasch aus früheren Installationen.
`--purge` löscht auch die Konfigurationsdateien, `autoremove` räumt danach verwaiste Abhängigkeiten auf.

```bash
sudo apt -y --purge remove ".*nvidia.*" ".*cuda.*" ".*cublas.*"
sudo apt -y autoremove
```

Der freie Linux-Treiber `nouveau` würde mit dem proprietären NVIDIA-Treiber um die Karte konkurrieren.
Die ersten beiden Zeilen schreiben eine Konfigurationsdatei, die `nouveau` auf die Blacklist setzt und sein Modesetting abschaltet.
`update-initramfs -u` übernimmt die Änderung ins Boot-Image, und der Reboot macht sie wirksam.

```bash
sudo bash -c "echo 'blacklist nouveau' > /etc/modprobe.d/blacklist-nouveau.conf"
sudo bash -c "echo 'options nouveau modeset=0' >> /etc/modprobe.d/blacklist-nouveau.conf"
sudo update-initramfs -u
sudo reboot
```

## Docker Engine

Dieser Abschnitt installiert die offizielle Docker Engine direkt von Docker und nicht die Variante aus den Ubuntu-Repos.

https://docs.docker.com/engine/install/ubuntu/

Zuerst werden alle inoffiziellen oder konkurrierenden Pakete entfernt (`docker.io`, `podman-docker`, altes `containerd` und `runc` und so weiter).
Sie würden mit den offiziellen Paketen kollidieren. Der Unterbefehl in `$(...)` ermittelt, welche dieser Pakete tatsächlich installiert sind.

```bash
sudo apt remove $(dpkg --get-selections docker.io docker-compose docker-compose-v2 docker-doc docker-buildx podman-docker containerd runc | cut -f1)
```

Jetzt kommt Dockers offizielle Paketquelle dazu. Der GPG-Schlüssel wird in einem eigenen Verzeichnis (`/etc/apt/keyrings`) abgelegt, damit apt die Signatur der Pakete prüfen kann.

```bash
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
```

Die Paketquelle wird im modernen deb822-Format als `docker.sources` angelegt.
Die Variablen in der Datei (Ubuntu-Codename, CPU-Architektur) werden beim Schreiben automatisch eingesetzt.
Bei Ubuntu 24.04 ist der Codename `noble`. `Signed-By` verknüpft die Quelle mit dem zuvor abgelegten Schlüssel.

```bash
sudo tee /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
```

Nun muss die neue Paketquelle eingelesen werden.

```bash
sudo apt update
```

Jetzt wird alles Nötige installiert. Das sind die Engine (`docker-ce`), die Kommandozeile (`docker-ce-cli`),
die Container-Runtime `containerd.io` sowie die Plugins für Buildx und Compose.

Beide Plugins werden später gebraucht, vor allem `docker compose`.

```bash
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

Die Dienste werden für den Autostart beim Booten aktiviert.
Danach wird Docker einmal neu gestartet und sein Status geprüft.
Hier sollte `active (running)` stehen.

```bash
sudo systemctl enable docker.service
sudo systemctl enable containerd.service

sudo systemctl restart docker

sudo systemctl status docker
```

Damit Docker ohne `sudo` benutzt werden kann, muss der Benutzer Mitglied der Gruppe `docker` sein.
Die Gruppenmitgliedschaft greift erst nach einer neuen Anmeldung (Logout/Login oder Reboot).
Beachte: Mitglieder dieser Gruppe haben faktisch Root-Rechte auf dem Rechner.

```bash
sudo usermod -aG docker $USER
```


## NVIDIA Driver 615

Hier kommt der eigentliche Grafiktreiber.
Zuerst wird das offizielle NVIDIA-CUDA-Repository eingebunden.
Das Paket `cuda-keyring` bringt den Signaturschlüssel und die Quelle gleich mit.
Danach kennt apt die aktuellen NVIDIA-Pakete.

```bash
wget https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/x86_64/cuda-keyring_1.1-1_all.deb
sudo dpkg -i cuda-keyring_1.1-1_all.deb
sudo apt update
```

Installiert werden die Open-Source-Kernelmodule von NVIDIA (`nvidia-open`), die Compute-Bibliotheken (`libnvidia-compute`), die DKMS-Variante (`nvidia-dkms-open`) und das Meta-Paket `cuda-drivers`.
DKMS baut das Kernel-Modul bei jedem Kernel-Update automatisch neu, damit der Treiber nach Updates nicht plötzlich fehlt.
Danach ist wieder ein Reboot nötig, damit das neue Modul geladen wird.

```bash
sudo apt install -y nvidia-open libnvidia-compute nvidia-dkms-open cuda-drivers

sudo reboot
```

Nach dem Neustart prüfen, ob der Treiber geladen ist. Die Ausgabe zeigt die Version des laufenden Kernel-Moduls.

```bash
sudo cat /proc/driver/nvidia/version
```

## NVIDIA CUDA 13.4

Sofern alles wie in dieser Anleitung beschrieben in Docker-Containern kompiliert wird, wird auf dem Host kein CUDA benötigt.
Dieses Kapitel kann dann übersprungen und direkt mit dem Nvidia Container Toolkit fortgefahren werden.

CUDA ist das Toolkit mit Compiler (`nvcc`) und Bibliotheken, mit dem GPU-Programme gebaut und ausgeführt werden.
Das Meta-Paket `cuda` und das Paket `cuda-toolkit` bringen alles mit, was für Entwicklung und Betrieb nötig ist.

https://developer.nvidia.com/cuda-downloads?target_os=Linux&target_arch=x86_64&Distribution=Ubuntu&target_version=24.04&target_type=deb_network

```bash
sudo apt -y install cuda cuda-toolkit
```

Damit die Shell die CUDA-Programme und -Bibliotheken findet, wird ein Skript in `/etc/profile.d/` angelegt.
Alles, was dort liegt, wird bei jeder Anmeldung automatisch geladen.
Die erste Zeile setzt `PATH` und überschreibt/erzeugt die Datei mit `>`, die zweite hängt `LD_LIBRARY_PATH` mit `>>` an.
Das `\$` sorgt dafür, dass die Variable nicht schon beim Schreiben ersetzt wird, sondern buchstäblich in der Datei steht.

```bash
sudo bash -c 'echo "export PATH=/usr/local/cuda-13.4/bin:\$PATH" > /etc/profile.d/cuda.sh'
sudo bash -c 'echo "export LD_LIBRARY_PATH=/usr/local/cuda-13.4/lib64:\$LD_LIBRARY_PATH" >> /etc/profile.d/cuda.sh'
```

Das Skript wird ausführbar gemacht und sofort in die aktuelle Shell geladen, damit die Einstellungen sofort aktiv sind.

```bash
sudo chmod +x /etc/profile.d/cuda.sh
source /etc/profile.d/cuda.sh
```

Die Version von CUDA prüfen:

```bash
nvcc --version
```

## NVIDIA Container Toolkit 1.20.1

Das Container Toolkit ist die Brücke zwischen Docker und der GPU.
Es sorgt dafür, dass Treiber und Gerätedateien des Hosts in den Container durchgereicht werden.
Im Container selbst braucht es dann nur noch CUDA-Bibliotheken, aber keinen eigenen Treiber.

https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/index.html

Auch hier wird zuerst eine Paketquelle samt Signaturschlüssel eingerichtet.

```bash
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
    sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
    sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list

sudo apt update
```

Installiert werden das Toolkit, seine Basis-Komponenten und die Bibliotheken, mit denen Container auf die GPU zugreifen.

```bash
sudo apt install -y nvidia-container-toolkit nvidia-container-toolkit-base libnvidia-container-tools libnvidia-container1
```

Version prüfen:

```bash
nvidia-ctk --version
```

Nun wird Docker mit dem Toolkit verdrahtet.
`nvidia-ctk runtime configure` trägt die NVIDIA-Runtime in die Docker-Konfiguration ein, danach muss Docker neu starten.
Die beiden `nvidia-cdi-refresh` systemd Units sorgen dafür, dass die CDI-Gerätebeschreibung (siehe unten) automatisch neu erzeugt wird, wenn sich zum Beispiel der Treiber ändert.

```bash
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
sudo systemctl enable --now nvidia-cdi-refresh.path
sudo systemctl enable --now nvidia-cdi-refresh.service
```

CDI steht für Container Device Interface, einen modernen Standard, mit dem Geräte wie GPUs deklarativ an Container übergeben werden.
Der Befehl erzeugt die Beschreibung aller GPUs unter `/var/run/cdi/nvidia.yaml`.
Anschliessend wird das Toolkit so konfiguriert, dass es im CDI-Modus arbeitet.
Dies sollte eigentlich vom Dienst `nvidia-cdi-refresh` automatisch erledigt werden. Eventuell ist es nach einem Treiberupdate dennoch mal nötig dies von Hand nachzuholen. Die Befehle dazu wären:

```bash
sudo nvidia-ctk cdi generate --output=/var/run/cdi/nvidia.yaml
sudo nvidia-ctk config --in-place --set nvidia-container-runtime.mode=cdi
```

Prüfen welche GPU CDI sieht:

```bash
nvidia-ctk cdi list
```

Prüfen ob die GPU im Container sichtbar ist:

```bash
docker run --rm --device nvidia.com/gpu=all ubuntu nvidia-smi
```

## systemd Unit für GPU-Limits

Dieser Abschnitt ist optional und ist für Nvidia GPU gedacht.
Er sorgt dafür, dass beim Booten automatisch Leistungs- und Taktgrenzen für die Karte gesetzt werden.
Das hält Stromverbrauch, Temperatur und Lautstärke im Zaum, was bei Dauerlast durch LLM-Inferenz sinnvoll ist.
Erhöht auch die Stabilität bei grosser Last, siehe auch "NVRM: Xid 79, GPU has fallen off the bus."
Eine weitere Einstellung, welche die Stabilität verbessern kann, wäre im UEFI die PCIe Version eine Stufe herunterzusetzen. Also von z.B.: Gen 5 auf Gen 4, oder Gen 4 auf Gen 3.

https://docs.nvidia.com/deploy/xid-errors/latest/introduction.html

Was die einzelnen Zeilen bedeuten:

- `After=nvidia-persistenced.service` und `Before=docker.service`: Die Limits werden gesetzt, nachdem der Treiber bereit ist, aber bevor Docker startet.
- `Type=oneshot` mit `RemainAfterExit=yes`: Die Befehle laufen einmal durch, und der Dienst gilt danach als aktiv.
- `-pm 1`: Persistence Mode an, der Treiber bleibt auch ohne laufende GPU-Programme geladen.
- `-pl 300`: Power Limit auf 300 Watt
- `-gtt 75`: max. Ziel-Temperatur der GPU von 75 °C.
- `-lgc 1600,1800`: GPU-Takt wird auf den Bereich 1600 bis 1800 MHz festgelegt.

Die konkreten Werte gelten für eine RTX 3090 und können auch hier von Modell zu Modell unterschiedlich ausfallen.

```bash
sudo tee /etc/systemd/system/nvidia-limits.service <<EOF
[Unit]
Description=Apply NVIDIA GPU power/clock limits
After=nvidia-persistenced.service
Before=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=-/usr/bin/nvidia-smi -pm 1
ExecStart=-/usr/bin/nvidia-smi -pl 300
ExecStart=-/usr/bin/nvidia-smi -gtt 75
ExecStart=-/usr/bin/nvidia-smi -lgc 1600,1800

[Install]
WantedBy=multi-user.target
EOF
```

Danach wird systemd angewiesen, die neue Unit-Datei einzulesen.
Anschliessend wird der Dienst aktiviert (Start bei jedem Boot) und gleichzeitig sofort gestartet.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now nvidia-limits.service
```

## Docker Compose

In den folgenden Abschnitten wird Schritt für Schritt eine Docker Compose Umgebung aufgebaut. Das fertige Projekt wird folgende Ordner und Dateien aufweisen:

```
.
├── .gitignore                                          # Ignores Modelle, Caches, Workspace und geklonte Engine-Repos
├── ai-tools                                            # Eigenes Container Image mit Tools für das LLM
│   ├── Dockerfile
│   └── entrypoint.sh
├── compose.yaml
├── install-skills.sh                                   # Skills aus dem Anthropic-Repo nach mcp/skills installieren (siehe Hilfsskripte)
├── llama-cpp                                           # Eigenes Container-Image mit llama.cpp und Tools/MCP-Server
│   └── Dockerfile
├── llama.cpp-custom                                    # git clone des llama.cpp Repos
├── llamAmpere                                          # Eigenes Container-Image mit llamAmpere und Tools/MCP-Server
│   └── Dockerfile
├── llamAmpere-custom                                   # git clone des llamAmpere Repos
├── mcp                                                 # Konfiguration & eigene stdio-MCP-Server via /tools-Endpunkt
│   ├── mcp.json                                        # Konfiguration der MCP-Server für den llama-server
│   ├── ccc/                                            # MCP-Server: media.ccc.de-Suche (eigene README)
│   ├── llms/                                           # MCP-Server: autonome Agent-Aufgaben (eigene README)
│   ├── skills/                                         # MCP-Server + Skills als Markdown-Dateien (eigene README)
│   └── virtualbox/                                     # MCP-Server: VirtualBox-SOAP inkl. WSDL (eigene README)
├── models                                              # Empfehlung: Eigenes Unterverzeichnis pro Modell
│   ├── Qwen4                                           # JakeATX Qwen4-35B-A3B 24GB, wie in der compose.yaml
│   │   ├── Swift-Qwen4-35B-A3B-Uncensored-Heretic-ATX-AI4.6-24GB.gguf   # Hauptmodell
│   │   ├── qwen4_ple_iq4_nl.gguf                       # PLE-Shard
│   │   ├── mmproj-Qwen4-35B-A3B-BF16.gguf              # Vision-Projektor
│   │   ├── Qwen4-35B-A3B-Dflash2-Q5_K_M.gguf           # DFlash2-Entwurfsmodell für Speculative Decoding
│   ├── qwen3x_chat_template.jinja
│   └── qwen4_chat_template.jinja
├── tmux_ai.sh                                          # Startet die tmux-Arbeitsumgebung (Chats, nvtop, llama-stats)
├── update.sh                                           # Holt Repos/Images, baut alle Container neu und startet den Stack
├── workspace                                           # Gemeinsames Arbeitsverzeichnis für das LLM (Mount in alle Container)
├── cache                                               # Prompt-Cache der Instanz 1 (wird von Docker angelegt)
└── cache2                                              # Prompt-Cache der Instanz 2 (wird von Docker angelegt)
```

Die beiden Chat-Templates im `models`-Ordner stammen von Hugging Face:

- `qwen4_chat_template.jinja` — offizielles Kompatibilitäts-Template aus dem Qwen4-Repo:
  <https://huggingface.co/Qwen/Qwen4-35B-A3B/resolve/main/tokenizer-compat/chat_template.jinja>
- `qwen3x_chat_template.jinja` — Froggerics Fixed-Chat-Templates, Release v22.5 (Stand dieses Projekts; das Repo hat inzwischen neuere Versionen unter `qwen3/`):
  <https://huggingface.co/froggeric/Qwen-Fixed-Chat-Templates/resolve/4ea21db90694/chat_template.jinja>

In der `compose.yaml` gibt es zwei Wege, einem Container die GPU zuzuweisen.

Der alte Stil nutzt den `deploy`-Block mit einer Ressourcen-Reservierung.
Dabei wird der Treiber `nvidia` angefordert, wie viele GPUs (`count`) und welche Fähigkeiten (`capabilities`).

```yaml
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities: [gpu]
```

Der neue Stil nutzt CDI und ist deutlich kürzer.
Der Eintrag `nvidia.com/gpu=all` verweist auf die vorhin erzeugte CDI-Beschreibung und reicht alle GPUs durch.
Statt `all` kann man auch einzelne GPUs ansprechen, etwa über ihren Index.

```yaml
    devices:
      - "nvidia.com/gpu=all"
```

Oder die Variante mit Index, so wird die erste GPU zugewiesen:

```yaml
    devices:
      - "nvidia.com/gpu=0"
```

Im `x-llama`-Template der `compose.yaml` gehört dazu noch dieser Block:

```yaml
  group_add:
    - video
    - 986
```

Der Container läuft als normaler Benutzer und bekommt über die Host-Gruppenmitgliedschaft Zugriff auf die GPU-Knotendateien:

- `video` — Zugriff auf die NVIDIA-Knotendaten (`/dev/nvidia*`) und auf die Direct-Rendering-Infrastruktur (`/dev/dri/*`).
- `986` — die numerische GID der Gruppe `render` auf diesem System. Die gibt Zugriff auf die Render-Knoten `/dev/dri/renderD*`, die z.B. Vulkan- und VA-API-Pfade von llama.cpp nutzen. Achtung: Die GID von `render` ist nicht fest vergeben — je nach Distribution und Installation steht sie auf 109, 986 oder anders.

Die eigene GID lässt sich mit `getent group render` ermitteln; weicht sie von 986 ab, muss die Zahl im `group_add`-Block der `compose.yaml` entsprechend angepasst werden. Funktioniert der Zugriff, zeigt `docker compose exec llama ls -l /dev/dri` die Render-Knoten im Container.

## Eigene Inferenz-Engine kompilieren als Docker Image

Nun wird entweder das original llama.cpp oder der Fork llamAmpere als Docker-Image mit CUDA-Unterstützung selbst gebaut.

Das llamAmpere Projekt ist ein für die Nvidia Ampere Generation (RTX 30xx Serie) optimiertes llama.cpp.

Für reine Vulkan Unterstützung wird das original llama.cpp empfohlen. Weitere Inferenz-Engines sind am Ende dieser Dokumentation verlinkt.

### llama.cpp

Das Git-Repo in einen eigenen Ordner klonen:

```bash
git clone https://github.com/ggml-org/llama.cpp llama.cpp-custom
cd llama.cpp-custom
```

Optional gewünschte Version auschecken, ansonsten wird direkt mit dem `master`-Branch gearbeitet.

```bash
git switch -c custom v1.1.1
```

Auf GitHub findet man auch alle verfügbaren Versionstags für [llama.cpp](https://github.com/ggml-org/llama.cpp/tree/v1.1.1).

Maximale Dateigrösse für Server Tools erhöhen, damit das LLM auch grössere Dateien lesen kann. Passt den fest einkompilierten 16-KB-Grenzwert im Quellcode vor dem Kompilieren auf 128 KB an.

```bash
sed -i 's|SERVER_TOOL_READ_FILE_MAX_SIZE = 16 \* 1024; // 16 KB|SERVER_TOOL_READ_FILE_MAX_SIZE = 128 \* 1024; // 128 KB|' tools/server/server-tools.cpp
```

Die Datei `tools/server/server-tools.cpp` kann auch in einem Editor geöffnet werden und bei `SERVER_TOOL_READ_FILE_MAX_SIZE` entsprechend die Werte angepasst werden. `sed` automatisiert dieses Suchen und Ersetzen wunderbar.

Das Image wird mit der mitgelieferten CUDA-Dockerfile gebaut und bekommt den Namen `custom-llama.cpp-cuda`.
`--target full` wählt die Build-Stufe mit allem Drum und Dran (Werkzeuge, Server und mehr).
Über `--build-arg CUDA_VERSION=13.4.2` wird bestimmt, auf welcher CUDA-Version das Image basiert.
Der Punkt am Ende ist der Build-Kontext, also das aktuelle Verzeichnis.

```bash
docker build -t custom-llama.cpp-cuda --target full --build-arg CUDA_VERSION=13.4.2 -f .devops/cuda.Dockerfile .
```

Oder für Vulkan bei AMD GPU
```bash
docker build -t custom-llama-cpp-vulkan --target full -f .devops/vulkan.Dockerfile .
```

Das Dockerfile sieht dann so aus:

```shell
# FROM ghcr.io/ggml-org/llama.cpp:server-cuda
#FROM custom-llama-cpp-vulkan
FROM custom-llama.cpp-cuda
RUN apt update \
    && apt install -y --no-install-recommends docker.io python3-pip \
    && rm -rf /var/lib/apt/lists/*
RUN curl -s --output lightpanda.deb -L "https://github.com/lightpanda-io/browser/releases/download/1.0.8/lightpanda_1.0.8_amd64.deb" \
    && apt install -y --allow-unauthenticated ./lightpanda.deb \
    && rm -rf lightpanda.deb
RUN pip install --root-user-action ignore --break-system-packages mcp httpx zeep
ENTRYPOINT [ "/app/llama-server" ]
CMD [ "--jinja" ]
```

### llamAmpere

Das Git-Repo in einen eigenen Ordner klonen:

```bash
git clone https://github.com/JakeATX/llamAmpere.git llamAmpere-custom
cd llamAmpere-custom
```

Optional gewünschte Version auschecken, ansonsten wird direkt mit dem `main`-Branch gearbeitet.

```bash
git switch -c custom v0.9.0.2
```

Auf GitHub findet man auch alle verfügbaren Versionstags für [llamAmpere](https://github.com/JakeATX/llamAmpere/tree/v0.9.0.2).

llamAmpere braucht für alle Tricks (PLE-Shards, DFlash2, sjkvarn4-KV-Cache) die speziellen Modelle von JakeATX.
Das komplette Lineup mit Downloads steht in der README des Repos: [Model Lineup & Downloads](https://github.com/JakeATX/llamAmpere#model-lineup--downloads).

Maximale Dateigrösse für Server Tools erhöhen, damit das LLM auch grössere Dateien lesen kann. Passt den fest einkompilierten 16-KB-Grenzwert im Quellcode vor dem Kompilieren auf 128 KB an.

```bash
sed -i 's|SERVER_TOOL_READ_FILE_MAX_SIZE = 16 \* 1024; // 16 KB|SERVER_TOOL_READ_FILE_MAX_SIZE = 128 \* 1024; // 128 KB|' tools/server/server-tools.cpp
```

Die Datei `tools/server/server-tools.cpp` kann auch in einem Editor geöffnet werden und bei `SERVER_TOOL_READ_FILE_MAX_SIZE` entsprechend die Werte angepasst werden. `sed` automatisiert dieses Suchen und Ersetzen wunderbar.

Das Image wird mit der mitgelieferten CUDA-Dockerfile gebaut und bekommt den Namen `llamampere-custom`. Das Image verwendet noch fix die CUDA Version 12.
Der Punkt am Ende ist der Build-Kontext, also das aktuelle Verzeichnis.

```bash
docker build -t llamampere-custom -f .devops/llamampere-cuda.Dockerfile .
```

Das Dockerfile sieht dann so aus:

```shell
FROM llamampere-custom
# Software installieren im Image, damit llama.cpp MCP Tools in einem Docker Container nutzen kann
RUN apt update \
    && apt install -y --no-install-recommends docker.io python3-pip socat \
    && rm -rf /var/lib/apt/lists/*
# Ein spezieller Browser extra für die KI, wird als MCP Tool zur verfügung gestellt
RUN curl -s --output lightpanda.deb -L "https://github.com/lightpanda-io/browser/releases/download/1.0.8/lightpanda_1.0.8_amd64.deb" \
    && apt install -y --allow-unauthenticated ./lightpanda.deb \
    && rm -rf lightpanda.deb
# Damit kann llama.cpp selber stdio MCP Server über seinen /tools API Endpoint anbieten
RUN pip install --upgrade pip && \
    pip install --root-user-action ignore --break-system-packages mcp httpx zeep pexpect
ENTRYPOINT [ "/app/llama-server" ]
# zwingend notwendige Option für Chat Template Parsing, damit Tool Calling möglich ist
CMD [ "--jinja" ]
```

### Container Images bauen

Zurück ins Projektverzeichnis, wo die `compose.yaml` liegt.

```bash
cd ..
```

Dort werden die Images für die Compose-Dienste `llama` und `tools` gebaut.

Die Dockerfiles für die Images werden aus dem compose.yaml referenziert:

llama.cpp:

```yaml
  llama:
    image: llama
    build: ./llama-cpp
```

oder für llamAmpere:

```yaml
  llama:
    image: llamampere
    build: ./llamAmpere
```

Damit die Umgebung abgeschottet ist, wird noch ein Tools Container gebaut. Dazu wird im Ordner ai-tools ein Dockerfile erstellt:

```shell
# === llama-tui / llama-stats: fully static (musl, static-PIE) binaries ===
FROM alpine:3.25 AS llama-builder

# openssl-libs-static: scripts/fetch-deps.sh copies the system libssl/libcrypto
# instead of building OpenSSL from source.
RUN apk add --no-cache \
    build-base git make perl curl \
    curl-static curl-dev \
    openssl-libs-static \
    zlib-static zstd-static c-ares-dev \
    libidn2-static libunistring-static libpsl-static \
    nghttp2-static brotli-static

WORKDIR /src
# invalidates the cache for the clone when main has new commits
ADD https://api.github.com/repos/cryptotux24/llama-tui/git/refs/heads/main /tmp/version.json
RUN git clone --depth 1 https://github.com/cryptotux24/llama-tui.git . \
    && make deps \
    && make -j"$(nproc)" release

FROM alpine:edge

RUN apk add --no-cache \
    bash build-base ca-certificates curl git jq yq \
    openssh-client poppler-utils python3 python3-dev \
    py3-pip ripgrep tree postgresql18-client \
    mariadb-client pandoc-cli apache2 libxml2

RUN apk add --no-cache \
    -X https://dl-cdn.alpinelinux.org/alpine/edge/testing \
    php86 php86-apache2 \
    php86-bcmath php86-bz2 php86-ctype php86-curl \
    php86-dom php86-exif php86-fileinfo php86-gd \
    php86-iconv php86-intl php86-mbstring \
    php86-mysqli php86-mysqlnd php86-openssl \
    php86-pdo php86-pdo_mysql php86-pdo_pgsql php86-pdo_sqlite \
    php86-pgsql php86-phar php86-posix php86-session \
    php86-simplexml php86-soap php86-sockets php86-sodium \
    php86-sqlite3 php86-tokenizer php86-xml php86-xmlreader \
    php86-xmlwriter php86-xsl php86-zip \
    php86-pecl-apcu php86-pecl-imagick

# === Rust-Build-Umgebung (SSLE: glibc-Build + Windows-GNU) ===
RUN apk add --no-cache \
    rustup wget file unzip pkgconfig clang lld \
    wayland-libs-client wayland-libs-cursor libxkbcommon libffi-dev \
    mingw-w64-binutils mingw-w64-crt mingw-w64-gcc mingw-w64-headers mingw-w64-winpthreads \
    libxml2-dev expat expat-dev gcompat

RUN apk add --no-cache \
    gcc g++ make perl curl-static curl-dev \
    openssl-dev zlib-static zstd-static c-ares-dev \
    libidn2-static libunistring-static libpsl-static \
    nghttp2-static brotli-static

RUN addgroup -g 1000 dev && adduser -u 1000 -G dev -s /bin/bash -D dev

RUN mkdir -p /run/apache2 /var/log/apache2 && \
    chown -R dev:dev /run/apache2 /var/log/apache2 /var/www/localhost/htdocs && \
    sed -i 's/Listen 80/Listen 8888/g' /etc/apache2/httpd.conf && \
    sed -i 's|#ServerName https://example.com|ServerName localhost:8888|g' /etc/apache2/httpd.conf && \
    sed -i 's|/var/www/localhost/htdocs|/workspace|g' /etc/apache2/httpd.conf

WORKDIR /workspace
RUN chown dev:dev /workspace

USER dev

ENV PATH="/home/dev/.cargo/bin:/home/dev/.local/mingw/usr/bin:/home/dev/.local/bin:$PATH" \
    RUSTUP_HOME="/home/dev/.rustup" \
    CARGO_HOME="/home/dev/.cargo" \
    PIP_USER=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1

# Rust-Toolchain fuer User dev — Alpine-Paket liefert /usr/bin/rustup-init
# (Targets: glibc-Linux + Windows-GNU)
RUN rustup-init -y --no-modify-path --default-toolchain stable \
    && rustup target add x86_64-unknown-linux-gnu x86_64-pc-windows-gnu \
    && rustup default stable

RUN pip install --no-cache-dir 'markitdown[all]' zeep mcp httpx requests

COPY --chmod=755 --from=llama-builder /src/llama-tui /bin/llama-tui
COPY --chmod=755 --from=llama-builder /src/llama-stats /bin/llama-stats
COPY --chmod=755 entrypoint.sh /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["/bin/bash"]
```

Das vollständige Docker compose.yaml:

```yaml
name: localai

# ---------- gemeinsame Vorlagen ----------
x-llama: &llama
  image: llamampere
  working_dir: /workspace
  ipc: host
  restart: unless-stopped
  init: true
  ulimits:
    memlock: -1
  group_add:
    - video
    - 986
  extra_hosts:
    - "host.docker.internal:host-gateway"
  # In der README von llama.cpp gibt es für --cache-disk-limit keine Env-Variable
  command: ["--cache-disk-limit", "0"]

x-llama-env: &llama-env
  DOCKER_HOST: unix:///var/run/docker.sock

  # jeder Container sieht nur seine eigene Karte, und die heiSSt darin immer CUDA0
  LLAMA_ARG_DEVICE: "CUDA0"
  LLAMA_ARG_SPLIT_MODE: "none"
  LLAMA_ARG_N_GPU_LAYERS: "all"
  LLAMA_ARG_CHECKPOINT_MIN_SPACING_NT: "1024"
  LLAMA_ARG_CACHE_RAM: "24576"   # pro Instanz!
  LLAMA_ARG_CTX_CHECKPOINTS: "64"
  LLAMA_ARG_KV_UNIFIED: "1"
  LLAMA_ARG_LAZY_MODE: "auto"
  LLAMA_ARG_LOAD_MODE: "none"
  LLAMA_ARG_NO_MMPROJ_OFFLOAD: "1"

  # Modelle
  LLAMA_ARG_MODEL: /models/Qwen4/Swift-Qwen4-35B-A3B-Uncensored-Heretic-ATX-AI4.6-24GB.gguf
  LLAMA_ARG_SHARD: /models/Qwen4/qwen4_ple_iq4_nl.gguf
  LLAMA_ARG_MMPROJ: /models/Qwen4/mmproj-Qwen4-35B-A3B-BF16.gguf
  LLAMA_ARG_IMAGE_MIN_TOKENS: "1024"
  LLAMA_ARG_REASONING_EFFORT: "high"

  # Kontext / KV-Cache
  LLAMA_ARG_CTX_SIZE: "512000"
  LLAMA_ARG_N_PARALLEL: "1"
  LLAMA_ARG_FLASH_ATTN: "on"
  LLAMA_ARG_CACHE_TYPE_K: sjkvarn4
  LLAMA_ARG_CACHE_TYPE_V: sjkvarn4
  LLAMA_ARG_CACHE_PROMPT: "1"
  LLAMA_ARG_CACHE_IDLE_SLOTS: "1"
  # Speculative Decoding mit DFlash2 anstatt MTP
  LLAMA_ARG_SPEC_DRAFT_MODEL: /models/Qwen4/Qwen4-35B-A3B-Dflash2-Q5_K_M.gguf
  LLAMA_ARG_SPEC_TYPE: draft-dflash
  LLAMA_ARG_SPEC_DRAFT_N_MAX: "7"

  # Chat-Template / Tools / Agent
  LLAMA_ARG_JINJA: "1"
  LLAMA_ARG_CHAT_TEMPLATE_FILE: /models/qwen4_chat_template.jinja
  LLAMA_ARG_TOOLS: all
  LLAMA_ARG_MCP_SERVERS_CONFIG: /mcp/mcp.json
  LLAMA_ARG_AGENT: "1"
  LLAMA_ARG_ALLOW_UNAUTHENTICATED_TOOLS: "1"

  # Sampling / Threads
  LLAMA_ARG_THREADS: "16"
  LLAMA_ARG_TEMPERATURE: "0.8"
  LLAMA_ARG_TOP_P: "0.95"
  LLAMA_ARG_TOP_K: "20"
  LLAMA_ARG_MIN_P: "0.0"

  # llama-stats nutzt den /metrics Endpoint
  LLAMA_ARG_ENDPOINT_METRICS: "enabled"

x-tools: &tools
  image: ai-tools
  user: "${UID:-1000}:${GID:-1000}"
  tty: true
  stdin_open: true
  restart: unless-stopped
  working_dir: /workspace
  extra_hosts:
    - "host.docker.internal:host-gateway"

services:

  # ---------- GPU 0 ----------
  llama:
    <<: *llama
    build: ./llamAmpere
    devices:
      - nvidia.com/gpu=0
    ports:
      - "0.0.0.0:8080:8080"
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ./workspace:/workspace
      - ./models:/models
      - ./mcp:/mcp:ro
      - ./cache:/cache
    environment:
      <<: *llama-env
      # Container-Name = <Projekt>-<Service>-1
      LLAMA_ARG_TOOLS_RUNTIME: docker-container:localai-tools-1

  tools:
    <<: *tools
    build: ./ai-tools/
    volumes:
      - ./workspace:/workspace

  # ---------- GPU 1 ----------
  llama2:
    <<: *llama
    pull_policy: never
    depends_on: [llama, tools2]
    devices:
      - nvidia.com/gpu=1
    ports:
      - "0.0.0.0:8081:8080"
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ./workspace:/workspace
      - ./models:/models
      - ./mcp:/mcp:ro
      - ./cache2:/cache
    environment:
      <<: *llama-env
      LLAMA_ARG_TOOLS_RUNTIME: docker-container:localai-tools2-1
      # llms-MCP-Server der zweiten Instanz auf die eigene API zeigen lassen
      LLAMA_BASE_URL: http://llama2:8080

  tools2:
    <<: *tools
    pull_policy: never
    depends_on: [tools]
    volumes:
      - ./workspace:/workspace

  # ---------- Datenbanken (von beiden genutzt) ----------
  # im Tools Container sind nur die passenden Clients drin, die Server laufen als eigene Dienste
  postgres:
    image: postgres:18-alpine
    user: "${UID:-1000}:${GID:-1000}"
    restart: unless-stopped
    volumes:
      - ./workspace:/workspace
    working_dir: /workspace
    environment:
      POSTGRES_PASSWORD: "postgres"

  mysql:
    image: mysql
    volumes:
      - ./workspace:/workspace
    working_dir: /workspace
    environment:
      MYSQL_ROOT_PASSWORD: admin
```

Nun können die angepassten Images gebaut werden:

```bash
docker compose build llama tools
```

Wenn die Images erfolgreich gebaut wurden, ist es nun Zeit für den ersten Start der Container-Umgebung:

```bash
docker compose up -d && docker compose logs -f
```

## Die Konfiguration des llama-servers

Der `llama-server` wird hier vollständig über Umgebungsvariablen konfiguriert.
Er wandelt jede Variable der Form `LLAMA_ARG_<OPTION>` in den gleichnamigen Start-Option-Flag um, zum Beispiel `LLAMA_ARG_CTX_SIZE: "512000"` zu `--ctx-size 512000`.
Das macht die Konfiguration in der `compose.yaml` lesbar und lässt sich pro Service überschreiben, ohne das Docker-Image anzufassen.

Die wichtigsten Bausteine im Einzelnen:

**GPU und Modell**

- `LLAMA_ARG_DEVICE: CUDA0` — jeder Container sieht nur seine eigene Karte und heisst darin immer `CUDA0`.
- `LLAMA_ARG_SPLIT_MODE: none` — kein Tensor-Overhead über mehrere Karten, die Karte gehört einer Instanz.
- `LLAMA_ARG_N_GPU_LAYERS: all` — alle Schichten auf die GPU.
- `LLAMA_ARG_MODEL`, `LLAMA_ARG_SHARD`, `LLAMA_ARG_MMPROJ` — Hauptmodell, zusätzlicher Shard und das Vision-Projektor-Modell (für Bild-Eingabe).

**Kontext und KV-Cache**

- `LLAMA_ARG_CTX_SIZE: "512000"` — der halbe Million-Token-Kontext wird durch Checkpointing und Kompression überhaupt erst in den VRAM gezwungen.
- `LLAMA_ARG_CACHE_RAM: "24576"` und `LLAMA_ARG_CTX_CHECKPOINTS: "64"` — Arbeits- und Checkpoint-Speicher für den langen Kontext, pro Instanz.
- `LLAMA_ARG_CACHE_TYPE_K` / `LLAMA_ARG_CACHE_TYPE_V: sjkvarn4` — extrem komprimierter KV-Cache (etwa 4 Bit pro Wert), ohne den passt kein 512k-Kontext in 24 GB VRAM.
- `LLAMA_ARG_CACHE_PROMPT: "1"` und `LLAMA_ARG_CACHE_IDLE_SLOTS: "1"` — Prompt-Cache an, ein belegter Slot wird beim Wechsel zwischengespeichert.

**Speculative Decoding**

Ein kleines Entwurfsmodell schlägt mehrere Tokens voraus, das grosse Modell prüft sie in einem Durchlauf.
Bei llamAmpere läuft das über DFlash2 statt über die im Modell mitgelieferten MTP-Köpfe:

- `LLAMA_ARG_SPEC_DRAFT_MODEL` — das kleine DFlash2-Entwurfsmodell.
- `LLAMA_ARG_SPEC_TYPE: draft-dflash` — der DFlash2-Entwerfer, nicht die normalen MTP-Köpfe.
- `LLAMA_ARG_SPEC_DRAFT_N_MAX: "7"` — höchstens sieben Tokens im Voraus.

**Chat-Template, Tools und Agent**

- `LLAMA_ARG_JINJA: "1"` und `LLAMA_ARG_CHAT_TEMPLATE_FILE` — das Chat-Template wird aus der Datei im `models`-Ordner geladen, nicht aus dem Modell selbst.
- `LLAMA_ARG_TOOLS: all` — der Server schaltet den `/tools`-Endpunkt frei.
- `LLAMA_ARG_TOOLS_RUNTIME: docker-container:localai-tools-1` — Alle Werkzeug-Aufrufe des Modells (Shell, Datei, Suche) landen nicht im llama-Container, sondern werden im `tools`-Container ausgeführt. Der Container-Name setzt sich aus dem Compose-Projekt (`localai`) und dem Service (`tools`) zusammen.
- `LLAMA_ARG_MCP_SERVERS_CONFIG` — die MCP-Server-Konfiguration, siehe den nächsten Abschnitt.
- `LLAMA_ARG_AGENT: "1"` und `LLAMA_ARG_ALLOW_UNAUTHENTICATED_TOOLS: "1"` — Agent-Modus an, Tool-Aufrufe ohne zusätzliche Authentifizierung erlauben (im abgeschotteten Docker-Netz unkritisch).

**Sampling und Threads**

`LLAMA_ARG_THREADS: "16"` begrenzt die CPU-Arbeit auf die physischen Kerne, der Rest läuft auf der GPU.
Die Sampling-Werte (`TEMPERATURE`, `TOP_P`, `TOP_K`, `MIN_P`) sind auf deterministisches Arbeiten mit Tools abgestimmt.

**Metrics**

`LLAMA_ARG_ENDPOINT_METRICS: "enabled"` schaltet den `/metrics`-Endpunkt frei, den `llama-stats` ausliest.

Eine Ausnahme gibt es: Für `--cache-disk-limit` existiert keine Env-Variable.
Deshalb steht in der `compose.yaml` die `command`-Zeile `command: ["--cache-disk-limit", "0"]`, die den Disk-Cache komplett abschaltet, damit der lange Kontext nicht auf die Platte geschrieben wird.

## Netzwerk und Sicherheit

Die `compose.yaml` bindet die Ports bewusst an alle Schnittstellen:

```yaml
    ports:
      - "0.0.0.0:8080:8080"
```

Zusätzlich steht `LLAMA_ARG_TOOLS: all` mit `LLAMA_ARG_ALLOW_UNAUTHENTICATED_TOOLS: "1"`: Der Server ist komplett offen — ohne Token, ohne Passwort.
Das ist so gewollt: So können andere Rechner im internen LAN direkt auf das Web-UI des `llama-server` zugreifen, ohne Tunnel oder Gegenconfig.
Heisst umgekehrt: Jeder im LAN kann das Modell nutzen und über `/tools` Kommandos im `tools`-Container ausführen.

Wer das nicht will, beschränkt den Bind auf den Loopback:

```yaml
    ports:
      - "127.0.0.1:8080:8080"
```

Und greift über einen SSH-Tunnel auf den Server zu:

```bash
ssh -L 8080:localhost:8080 user@server
# danach im lokalen Browser: http://localhost:8080
```

Zu beachten: `llama-tui` und `llama-stats` laufen im `tools`-Container und erreichen die Server über das Docker-Netz (`llama:8080`, `llama2:8080`) — für die ist keine öffentliche Bindung nötig.
Empfohlen ist deshalb: auf dem headless Server per SSH und tmux arbeiten (`tmux_ai.sh`) und die Ports privat halten; `0.0.0.0` nur, wenn echte LAN-Zugriffe aufs Web-UI gewünscht sind.

## Die MCP-Tools

MCP (Model Context Protocol) verbindet den `llama-server` mit externen Werkzeugen.
Jeder MCP-Server läuft als eigener Prozess, der über `stdio` (Standard Input/Output) angesprochen wird.
Der `llama-server` startet diese Prozesse selbst und leitet die Werkzeug-Aufrufe des Modells hinüber.

Konfiguriert werden sie in der Datei `mcp/mcp.json`, die über `LLAMA_ARG_MCP_SERVERS_CONFIG` eingebunden wird.
Der Projektordner `mcp/` hängt in den llama-Containern schreibgeschützt unter `/mcp` (`./mcp:/mcp:ro`) — bewusst ausserhalb von `/workspace`, damit das Modell die eigene Konfiguration und die Server-Skripte nicht verändern kann.
Jeder Eintrag beschreibt einen Server mit Startbefehl und Zeitlimit:

```json
"ccc": {
    "command": "/usr/bin/python3",
    "args": ["/mcp/ccc/ccc.py"],
    "timeout_ms": 30000
}
```

Die Zeitlimits müssen zu den Werkzeugen passen: `ask_qwen` im `llms`-Server gibt sich bis zu 120 Sekunden Zeit (`ASK_TIMEOUT`), deshalb hat der `llms`-Eintrag in `mcp.json` 150000 ms — die übrigen Server antworten schnell und bleiben bei 30000 ms.

Im Projekt sind fünf Server vorkonfiguriert:

Jeder Server liegt in einem eigenen Ordner mit dem Servernamen und hat eine kurze README mit den wichtigsten Infos:

- **ccc** (`mcp/ccc/`) — durchsucht media.ccc.de nach Tech-Vorträgen des Chaos Computer Club.
- **skills** (`mcp/skills/`) — macht die Skills aus `mcp/skills` als Werkzeug verfügbar. Jedes Skill ist ein Unterordner mit `SKILL.md`, die das Modell bei passenden Aufgaben nachschlägt. Zusätzliche Skills aus dem Anthropic-Repo installiert `install-skills.sh -d mcp/skills` (siehe Kapitel „Hilfsskripte").
- **llms** (`mcp/llms/`) — startet autonome Agent-Aufgaben abseits des laufenden Chats. Ein Worker-Prozess führt das Modell mit Tools bis zur endgültigen Antwort und legt den Zustand als JSON pro Aufgabe ab, überlebt also auch einen Neustart des MCP-Servers.
- **virtualbox** (`mcp/virtualbox/`) — spricht die VirtualBox SOAP-API an, um VMs zu verwalten. URL und Zugangsdaten werden als Umgebungsvariablen übergeben, das WSDL liegt im selben Ordner.
- **lightpanda** — der Headless-Browser, der fest im llama-Image installiert ist (`lightpanda mcp`). Er ist speziell für den KI-Einsatz gebaut und liefert Seiten als sauberes Markdown.

Die eigenen Python-Server nutzen das `mcp`-Paket, das im llama-Image per pip installiert wird.
Sie liegen im Container unter `/mcp` (read-only); auf dem Host entspricht das dem Projektordner `mcp/`.

Die reinen Werkzeug-Aufrufe des Modells (Shell-Befehle, Datei-Zugriff, Suche) laufen nicht über MCP, sondern über den `tools`-Container (`LLAMA_ARG_TOOLS_RUNTIME`).
Der bringt alle Werkzeuge mit, die im einleitenden Abschnitt aufgelistet sind: `jq`, `yq`, `ripgrep`, `pdftotext`, MarkItDown, Datenbank-Clients, Python, Git und den Build-essential-Stack.
Durch die Trennung bleibt der llama-Container schlank, und die Werkzeuge laufen in der abgeschotteten Alpine-Umgebung mit dem eigenen Benutzer.

## llama-tui & llama-stats

Dieses Projekt wird vollständig vom lokalen Modell **Qwen4-35B-A3B** entwickelt und gepflegt.

`llama-tui` ist ein Kommandozeilen-Tool, mit dem sich mehrere Prompts in eine Warteschlange einreihen lassen. Die Chat-Anwendung greift auf sämtliche Werkzeuge zu, die der `llama-server` über den Endpunkt `/tools` bereitstellt. Damit entsteht ein schlanker Agent, der über Stunden hinweg selbstständig Aufgaben abarbeitet.

`llama-stats` ist ein kompaktes CLI-Tool zur Überwachung des aktuellen Zustands und der Auslastung von `llama-server`.

Beide Anwendungen sind in den Tools-Container integriert. Für den produktiven Einsatz steht das Shell-Skript `tmux_ai.sh` bereit, welches das Terminalfenster mittels `tmux` in mehrere Bereiche (Panes) unterteilt und die Prozesse direkt startet.

Falls `nvtop` auf dem System noch nicht vorhanden ist, lässt sich das Paket wie folgt nachinstallieren:

```
sudo add-apt-repository ppa:quentiumyt/nvtop
sudo apt install nvtop
```

## Hilfsskripte

Das Projekt liefert drei Skripte mit, die alle im Projektverzeichnis (wo die `compose.yaml` liegt) ausgeführt werden.

### tmux_ai.sh — Arbeitsumgebung starten

`tmux_ai.sh` startet eine tmux-Sitzung namens `localai` mit fünf Panes, wenn die Container laufen:

- oben links: Shell im `tools`-Container + `llama-tui http://llama:8080` (Chat auf GPU 0)
- oben rechts: Shell im `tools`-Container + `llama-tui http://llama2:8080` (Chat auf GPU 1)
- unten links: `nvtop` (GPU-Auslastung)
- unten rechts: `llama-stats http://llama:8080` und `llama-stats http://llama2:8080` (Server-Metriken)

Innerhalb des Docker-Netzes heisst die zweite Instanz `llama2` und lauscht intern auf 8080; der Host-Port 8081 ist nur für den Zugriff von aussen gemappt.

`tmux` ist nicht auf KDE neon vorinstalliert und muss erst nachinstalliert werden:

```bash
sudo apt install -y tmux
```

Danach:

```bash
./tmux_ai.sh
```

### update.sh — Images aktualisieren und neu bauen

`update.sh` bringt die gesamte Umgebung auf den neuesten Stand:

1. `docker compose pull postgres mysql` im Hintergrund (die externen Images)
2. falls `llama.cpp-custom` vorhanden: `git pull`, das 128-KB-Tool-Limit per `sed` nachsetzen (idempotent) und das Basis-Image `custom-llama.cpp-cuda` neu bauen
3. falls `llamAmpere-custom` vorhanden: das gleiche für `llamampere-custom`
4. danach `docker compose build llama tools` und `docker compose up -d`

Also: einmal ausführen, um Repo-Stand, Basis-Images und eigene Images zu aktualisieren und den Stack neu zu starten.

### install-skills.sh — Skills aus dem Anthropic-Repo installieren

`install-skills.sh` klont `github.com/anthropics/skills` und kopiert ausgewählte Skills (Standard: `docx xlsx pptx pdf`) in einen Zielordner:

```bash
./install-skills.sh                    # Standard-Skills nach ~/.claude/skills
./install-skills.sh docx pdf           # nur bestimmte Skills
./install-skills.sh -d mcp/skills      # Zielordner wählen
```

Wichtig für dieses Projekt: Der MCP-Server `skills.py` liest nur `/mcp/skills` (im Container, entspricht `mcp/skills` im Projektordner). Damit die Skills dem Modell auch wirklich als Werkzeug zur Verfügung stehen, muss das Ziel auf den Projekt-Ordner zeigen:

```bash
./install-skills.sh -d mcp/skills docx xlsx pptx pdf
```

## Modelle

Die Modelle kommen als GGUF-Dateien von Hugging Face und landen einzeln in einem eigenen Unterordner unter `models/`.
Die Quantisierungs-Repos mit dem besten Verhältnis von Grösse zu Qualität sind:

- [unsloth](https://huggingface.co/unsloth) — Dynamic-Quants (UD) mit imatrix, dazu eigene MTP-Varianten für Speculative Decoding
- [mradermacher](https://huggingface.co/mradermacher) — i1-Quants (imatrix, gleiche Grösse, bessere Qualität) und viele Uncensored-/Abliterated-Zweige
- [bartowski](https://huggingface.co/bartowski) — klassische imatrix-Quants, immer mit Q4_K_M als DEFAULT empfohlen
- [ggml-org](https://huggingface.co/ggml-org) — die offiziellen Konvertierungen von llama.cpp
- [ISTA-DASLab](https://huggingface.co/ISTA-DASLab) und [Xylolabs](https://huggingface.co/Xylolabs) — GSQ-RCO-Lowbit-Quants, die nach unten hin am nächsten am Original bleiben

Geladen wird direkt mit `wget` über die Resolve-URL des Repos, hier am Beispiel des Qwen4-Modells aus der `compose.yaml` (JakeATX, 24 GB).
`-c` setzt einen abgebrochenen Download fort (bei grossen Dateien wichtig), `--tries` und `--waitretry` lassen `wget` bei Netzwerkfehlern automatisch erneut versuchen:

```bash
mkdir -p models/Qwen4

# Hauptmodell (~20.4 GB)
wget -c --tries=5 --waitretry=10 --retry-connrefused \
    -O models/Qwen4/Swift-Qwen4-35B-A3B-Uncensored-Heretic-ATX-AI4.6-24GB.gguf \
    "https://huggingface.co/jakeatx/Swift-Qwen4-35B-A3B-Uncensored-ATX-AI4.6-24GB-GGUF/resolve/main/Swift-Qwen4-35B-A3B-Uncensored-Heretic-ATX-AI4.6-24GB.gguf"

# PLE-Shard (~11.5 GB)
wget -c --tries=5 --waitretry=10 --retry-connrefused \
    -O models/Qwen4/qwen4_ple_iq4_nl.gguf \
    "https://huggingface.co/jakeatx/Qwen4-35B-A3B-ATX-Companions-GGUF/resolve/main/qwen4_ple_iq4_nl.gguf"

# Vision-Projektor (~900 MB)
wget -c --tries=5 --waitretry=10 --retry-connrefused \
    -O models/Qwen4/mmproj-Qwen4-35B-A3B-BF16.gguf \
    "https://huggingface.co/jakeatx/Qwen4-35B-A3B-ATX-Companions-GGUF/resolve/main/mmproj-Qwen4-35B-A3B-BF16.gguf"

# DFlash2-Entwurfsmodell für Speculative Decoding (~350 MB)
wget -c --tries=5 --waitretry=10 --retry-connrefused \
    -O models/Qwen4/Qwen4-35B-A3B-Dflash2-Q5_K_M.gguf \
    "https://huggingface.co/jakeatx/Qwen4-35B-A3B-ATX-Companions-GGUF/resolve/main/Qwen4-35B-A3B-Dflash2-Q5_K_M.gguf"
```

Das Muster für alle Modelle: `https://huggingface.co/<User>/<Repo>/resolve/main/<Datei.gguf>` mit `-O models/<Ordner>/<Datei.gguf>`.

### Qwen 3.6

Dichtes 27B-Modell mit Vision-Encoder oder das 35B-A3B-MoE (nur 3B aktive Parameter, dafür schnell und klein genug für mittlere Karten).

| Modell | Repo | Quant | Grösse ca. | VRAM ab |
|---|---|---|---|---|
| Qwen3.6-27B | unsloth/Qwen3.6-27B-GGUF | UD-Q4_K_M | 16.5 GB | 16 GB |
| Qwen3.6-27B | unsloth/Qwen3.6-27B-GGUF | UD-Q2_K_XL | 10.5 GB | 12 GB |
| Qwen3.6-35B-A3B | unsloth/Qwen3.6-35B-A3B-GGUF | UD-Q4_K_M | 19 GB | 24 GB |
| Qwen3.6-35B-A3B | unsloth/Qwen3.6-35B-A3B-GGUF | UD-Q2_K_XL | 11.5 GB | 12 GB |

Für Speculative Decoding gibt es dazu je Modell ein MTP-Repo (z.B. `unsloth/Qwen3.6-35B-A3B-MTP-GGUF`), analog zum DFlash2-Entwurf im Projekt.

### Qwen 3.8

Das 27B-Modell ist der Nachfolger mit demselben Gated-DeltaNet-Layout, das Flash-Next-125B-MoE läuft nur mit Engine-Support (siehe unten).

| Modell | Repo | Quant | Grösse ca. | VRAM ab |
|---|---|---|---|---|
| Qwen3.8-27B | unsloth/Qwen3.8-27B-GGUF | UD-Q4_K_M | 16.5 GB | 16 GB |
| Qwen3.8-27B | unsloth/Qwen3.8-27B-GGUF | UD-IQ3_XXS | 12 GB | 12 GB |
| Qwen3.8-27B | unsloth/Qwen3.8-27B-GGUF | UD-Q2_K_XL | 10 GB | 8 GB (mit TL-Offload) |
| Qwen3.8-Flash-Next 125B | ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF | NVFP4 | 55 GB + RAM | 12 GB + 64 GB RAM (Strata/ninfer-offload) |

### Qwen 4

Das Modell dieser Umgebung. Die mradermacher-i1-Quants sind die gleiche Grösse wie die Static-Quants, aber mit Importance-Matrix und damit bei gleichem Platz besser.

Wird die Engine llamAmpere genutzt, kommen die Modelle von JakeATX mit den dazugehörigen Shards und Entwurfsmodellen: [Model Lineup & Downloads](https://github.com/JakeATX/llamAmpere#model-lineup--downloads).

| Modell | Repo | Quant | Grösse ca. | VRAM ab |
|---|---|---|---|---|
| Qwen4-35B-A3B | mradermacher/Qwen4-35B-A3B-i1-GGUF | IQ3_XXS | 14.5 GB | 16 GB |
| Qwen4-35B-A3B | mradermacher/Qwen4-35B-A3B-i1-GGUF | Q4_K_M | 20 GB | 24 GB |
| Qwen4-35B-A3B-Uncensored | mradermacher/Qwen4-35B-A3B-Uncensored-i1-GGUF | IQ3_M | 28 GB | 24 GB + RAM-Offload |
| Qwen4-27B-A3B-Coder | mradermacher/Qwen4-27B-A3B-Coder-GGUF | IQ3_XXS | 11.5 GB | 12 GB |

### Mistral 5 (NemoChonk Nano 95B-A7B)

95B MoE mit nur 6.7B aktiven Parametern — auf der Rechnung tragen heisst: viel VRAM für die Gewichte, wenig Rechenlast. Auf einer 24-GB-Karte läuft es mit Expert-Pruning oder RAM-Offload der routing-Experten.

| Modell | Repo | Quant | Grösse ca. | VRAM ab |
|---|---|---|---|---|
| Mistral-5-Nano-95B-A7B | nokeepai/Mistral-5-Nano-95B-A7B-Unbound-GGUF | MXFP4 + Vision + MTP | 52 GB | 24 GB + RAM-Offload |
| NemoChonk-Nano-95B-A7B | anik-jha/NemoChonk-Nano-95B-A7B-Preview-32GB-GGUF | Expert-Pruned Q3 | 29.2 GB | 24 GB (fast komplett auf GPU) |
| NemoChonk-Nano-95B-A7B | OrtariaCore/NemoChonk-Nano-95B-Q3K-GPTQ-GGUF | Q3_K GPTQ | 40 GB | 24 GB + RAM-Offload |

### Inkling 2 Mini

MoE von Thinking Machines mit Loop-Core (Schichten 6–17 laufen dreimal pro Token) und Bild-Eingabe. Die Lowbit-Quants von ISTA-DASLab sind für kleine Karten die interessanteste Wahl.

| Modell | Repo | Quant | Grösse ca. | VRAM ab |
|---|---|---|---|---|
| Inkling-2-Mini | ggml-org/Inkling-2-Mini-GGUF | Q4_K_M | 18.7 GB | 24 GB |
| Inkling-2-Mini | bartowski/Inkling-2-Mini-GGUF | IQ3_XXS | 12.5 GB | 12 GB |
| Inkling-2-Mini | ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF | IQ2_S (2.75 bpw) | 10 GB | 12 GB |
| Inkling-2-Mini | Xylolabs/Inkling-2-Mini-GGUF | IQ2_XXS | 8.5 GB | 8 GB |

### Kolibri (Aleph Alpha)

78B-MoE mit 3.46B aktiven Parametern, explizit für Deutsch und Englisch gebaut, mit Reasoning-Modus und Tool-Calling. Da nur 3.5B aktiv sind, verzeiht die Karte viel: die routing-Experten dürfen auch im RAM liegen.

| Modell | Repo | Quant | Grösse ca. | VRAM ab |
|---|---|---|---|---|
| Kolibri-1 | bartowski/Kolibri-1-GGUF | IQ2_K_XS | 24 GB | 24 GB (Experten im RAM) |
| Kolibri-1 | mudler/Kolibri-1-APEX-GGUF | APEX adaptiv | 26 GB | 16 GB + RAM-Offload |
| Kolibri-1.1 | Xylolabs/Kolibri-1.1-GGUF | IQ3_XXS | 29 GB | 16 GB + RAM-Offload |

### Empfehlung nach VRAM

| VRAM | Modell |
|---|---|
| 8 GB | Inkling-2-Mini IQ2_XXS, Qwen3.8-27B Q2_K (mit Tensor-Offload) |
| 12 GB | Qwen4-27B-A3B-Coder IQ3_XXS, Inkling-2-Mini IQ3_XXS, Qwen3.6-35B-A3B UD-Q2_K_XL |
| 16 GB | Qwen4-35B-A3B IQ3_XXS, Qwen3.8-27B UD-Q4_K_M, Kolibri-1 mit RAM-Offload |
| 24 GB | Qwen4-35B-A3B Q4_K_M, Inkling-2-Mini Q4_K_M, Mistral-5-Nano pruned, Kolibri-1 IQ2_K_XS |

Die Grössen sind Richtwerte — die KV-Cache-Grösse kommt durch den langen Kontext noch oben drauf (siehe `LLAMA_ARG_CACHE_TYPE_K/V` im Konfigurations-Abschnitt).

## Weitere Inferenz-Engines

Das Projekt nutzt llamAmpere, weil es für die Ampere-Generation (RTX 30xx) optimiert ist.
Für andere Karten gibt es direkte Engines — keine Wrapper wie Ollama oder LM Studio, sondern echte Server bzw. From-Scratch-Engines, die die GGUF-Dateien aus dem Abschnitt Modelle nutzen.

### NVIDIA

- [llamAmpere](https://github.com/JakeATX/llamAmpere) — der Fork, den dieses Projekt nutzt. Optimierte llama.cpp-Zweige für Ampere (RTX 30xx), DFlash2-Speculative-Decoding, PLE-Shards. Die passenden Modelle dazu stehen im [Model Lineup & Downloads](https://github.com/JakeATX/llamAmpere#model-lineup--downloads) des Repos.
- [NInfer](https://github.com/Neroued/ninfer) — C++/CUDA-Engine von Grund auf, nur für Qwen-Architekturen, eine Karte, ein residentes Modell. Text, Bild und Video, APIs für OpenAI, Anthropic und llama.cpp. Läuft auf NVIDIA von Volta bis Blackwell ab 8 GB. Für die RTX-5000-Serie (Blackwell) ist es die native Adresse.
  - [ninfer-all](https://github.com/iamwavecut/ninfer-all) — konsolidierter Zweig von Pascal bis Blackwell, mit MTP und DFlash2.
  - [ninfer-offload](https://github.com/1872183316/ninfer-offload) — hält die 100B+-MoE-Experten im RAM: Qwen3.8-Flash-Next 125B auf einer 16-GB-RTX-4060-Ti.
  - [igorls/ninfer](https://github.com/igorls/ninfer) — Workstation-Fork mit nativer Windows-Unterstützung und Supervisor-App.
- [Strata](https://github.com/Niko1221/Strata) — bringt Qwen3.8-Flash-Next 125B auf 8-GB-Karten, One-Click-Install für Windows und Linux, OpenAI-/Anthropic-API, optional Bild-Eingabe.
  - [strata-nvfp4](https://github.com/sergqwer/strata-nvfp4) — NVFP4-Experten auf der Karte (RTX 20/30/40/50 ab 12 GB), der Rest in 64 GB RAM, CPU-Experten mit AVX-512 oder AVX2.
  - [krait](https://github.com/bobathefetts/krait) — Strata-Engine für Nemotron 3.5 Super 120B, 1.6x Decode von llama.cpp auf einer 5090.
  - [UnbiasedStrata](https://github.com/robertkarl/UnbiasedStrata) — Strata ohne Installer und Python-Schicht, ein `make build` genügt.


### AMD Radeon

- [ROCmFPX](https://github.com/ciru-ai/ROCmFPX) — llama.cpp-Fork für AMD mit den ROCmFP4-/FPX-Lowbit-Gewichtstypen, die das Original gar nicht laden kann, plus Strix-Halo-Kernels, Vulkan und HIP. Auf einer 7900 XTX dekodiert Qwen3.8-27B in ROCmFP4-FAST 33–38 % schneller als Q4_K_M im Original. AMD-Ingenieure bauen aktiv am Fork mit, Maintainer können direkt in das llama.cpp-Repo pushen.
- [llama.cpp-rdna](https://github.com/MrLordCat/llama.cpp-rdna) — für RDNA4 (RX 9000, z.B. zwei 9070 XT): ROCm/HIP und Vulkan, MTP-Speculative-Decoding, FP8-Attention, Qwen4-35B-A3B auf einer oder zwei Karten.
- [gfx906-llama-cpp](https://github.com/milpster/gfx906-llama-cpp) — Produktions-Fork für die älteren gfx906-Karten (Radeon VII, MI50, MI60) mit Pipeline-Parallelismus über gemischte ROCm+Vulkan-Rigs: Qwen3.8-27B mit 250k Kontext auf zwei Radeon VII.

