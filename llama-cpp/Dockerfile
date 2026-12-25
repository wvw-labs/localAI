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
