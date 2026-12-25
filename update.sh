#!/bin/bash
# Aktualisiert alle Container Images. Bricht bei Fehlern ab, statt mit
# halbfertigem Stand weiterzubauen und den Stack neu zu starten.
set -euo pipefail

# Externe Images (postgres, mysql) aktualisieren, läuft im Hintergrund
docker compose pull postgres mysql &
PULL_PID=$!

BUILD_PIDS=()

# llama.cpp Repo aktualisieren und das CUDA-Basis-Image neu bauen, falls vorhanden
if [ -d llama.cpp-custom ]; then
  git -C llama.cpp-custom pull --rebase --autostash
  # Dateigrössen-Limit für Server Tools auf 128 KB anheben (idempotent)
  sed -i 's|SERVER_TOOL_READ_FILE_MAX_SIZE = 16 \* 1024; // 16 KB|SERVER_TOOL_READ_FILE_MAX_SIZE = 128 \* 1024; // 128 KB|' llama.cpp-custom/tools/server/server-tools.cpp
  docker build -t custom-llama.cpp-cuda -t llama.cpp-cuda-custom --target full --build-arg CUDA_VERSION=13.4.2 -f llama.cpp-custom/.devops/cuda.Dockerfile llama.cpp-custom &
  BUILD_PIDS+=($!)
fi

# llamAmpere Repo aktualisieren und das CUDA-Basis-Image neu bauen, falls vorhanden
if [ -d llamAmpere-custom ]; then
  git -C llamAmpere-custom pull --rebase --autostash
  # Dateigrössen-Limit für Server Tools auf 128 KB anheben (idempotent)
  sed -i 's|SERVER_TOOL_READ_FILE_MAX_SIZE = 16 \* 1024; // 16 KB|SERVER_TOOL_READ_FILE_MAX_SIZE = 128 \* 1024; // 128 KB|' llamAmpere-custom/tools/server/server-tools.cpp
  docker build -t llamampere-custom -f llamAmpere-custom/.devops/llamampere-cuda.Dockerfile llamAmpere-custom &
  BUILD_PIDS+=($!)
fi

# Auf alle Hintergrundjobs warten; ein Fehlschlag beendet das Skript (set -e)
for pid in "$PULL_PID" "${BUILD_PIDS[@]}"; do
  if ! wait "$pid"; then
    echo "Fehler: Hintergrundjob $pid ist fehlgeschlagen — Abbruch, kein Neustart." >&2
    exit 1
  fi
done

# Eigene Images neu bauen (llama basierend auf dem frisch gebauten Basis-Image, tools komplett neu)
docker compose build llama tools
docker compose up -d