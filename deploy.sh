#!/bin/bash
set -e
cd "$(dirname "$0")"
docker rm -f zonein 2>/dev/null || true
docker build -t zonein .
docker run -d \
  --name zonein \
  --restart unless-stopped \
  --env-file .env \
  -v "$(pwd)/data:/app/data" \
  zonein
docker logs -f zonein
