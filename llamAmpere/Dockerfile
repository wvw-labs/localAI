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
