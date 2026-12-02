#!/usr/bin/env bash
# Build the burn-books image: Frappe (develop) + CYBERELLUM/frappe-books, via frappe_docker's custom Containerfile.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
FD_REF="${FD_REF:-27a8dcc}"   # pinned frappe_docker commit
WORK=/opt/burn-books/src/frappe_docker
# BuildKit secrets need the buildx plugin; install it if the host lacks it.
if ! docker buildx version >/dev/null 2>&1; then
  BX=v0.19.3; ARCH="$(dpkg --print-architecture)"
  mkdir -p /usr/local/lib/docker/cli-plugins
  curl -fsSL "https://github.com/docker/buildx/releases/download/$BX/buildx-$BX.linux-$ARCH" -o /usr/local/lib/docker/cli-plugins/docker-buildx
  chmod +x /usr/local/lib/docker/cli-plugins/docker-buildx
fi
if ! docker compose version >/dev/null 2>&1; then
  CV=v2.32.4; mkdir -p /usr/local/lib/docker/cli-plugins
  curl -fsSL "https://github.com/docker/compose/releases/download/$CV/docker-compose-linux-$(uname -m)" -o /usr/local/lib/docker/cli-plugins/docker-compose
  chmod +x /usr/local/lib/docker/cli-plugins/docker-compose
fi
[ -d "$WORK/.git" ] || git clone https://github.com/frappe/frappe_docker "$WORK"
git -C "$WORK" fetch -q origin && git -C "$WORK" checkout -q "$FD_REF"
BOOKS_SHA="$(git ls-remote https://github.com/CYBERELLUM/frappe-books refs/heads/develop | cut -c1-12)"
cd "$WORK"
DOCKER_BUILDKIT=1 docker build \
  --secret id=apps_json,src="$HERE/apps.json" \
  --build-arg FRAPPE_PATH=https://github.com/frappe/frappe \
  --build-arg FRAPPE_BRANCH=develop \
  --build-arg PYTHON_VERSION=3.14 \
  --build-arg NODE_VERSION=24 \
  --build-arg INSTALL_CHROMIUM=false \
  --build-arg CACHE_BUST="$BOOKS_SHA" \
  -t "burn-books:$BOOKS_SHA" -t burn-books:latest \
  -f images/custom/Containerfile .
echo "built burn-books:$BOOKS_SHA"
