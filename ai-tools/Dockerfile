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

# === MariaDB-Client fuer MySQL-Server (mysql:latest) ===
# mariadb-connector-c liefert /usr/lib/mariadb/plugin/caching_sha2_password.so
RUN apk add --no-cache mariadb-connector-c \
    && test -f /usr/lib/mariadb/plugin/caching_sha2_password.so

# MySQL erzeugt ein self-signed Zertifikat: TLS bleibt an, nur die Pruefung ist aus
RUN mkdir -p /etc/my.cnf.d \
    && printf '[client-mariadb]\ndisable-ssl-verify-server-cert\n' \
       > /etc/my.cnf.d/zz-mysql-server.cnf

# === Apache: Port 8888, DocumentRoot /workspace, mod_rewrite, PHP 8.6 ===
RUN sed -i \
      -e 's|^Listen 80$|Listen 8888|' \
      -e 's|^DocumentRoot .*|DocumentRoot "/workspace"|' \
      -e 's|^#\(LoadModule rewrite_module .*\)|\1|' \
      /etc/apache2/httpd.conf \
    && printf '%s\n' \
      'ServerName localhost:8888' \
      'DirectoryIndex index.php index.html' \
      '<Directory "/workspace">' \
      '    Options FollowSymLinks' \
      '    AllowOverride All' \
      '    Require all granted' \
      '</Directory>' \
      > /etc/apache2/conf.d/zz-workspace.conf \
    && ln -sf /usr/bin/php86 /usr/bin/php \
    && mkdir -p /run/apache2 /var/log/apache2 /workspace \
    && chown -R dev:dev /run/apache2 /var/log/apache2 /workspace

# Build bricht ab, falls Konfiguration, mod_rewrite oder PHP fehlen
RUN httpd -t \
    && httpd -M | grep -q rewrite_module \
    && httpd -M | grep -q php \
    && php -v | grep -q 'PHP 8\.6'

EXPOSE 8888

WORKDIR /workspace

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
