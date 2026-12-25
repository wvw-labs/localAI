#!/bin/bash
set -e

# Apache im Hintergrund starten
httpd -k start

# Das eigentliche CMD (bash) im Vordergrund ausführen
exec "$@"
