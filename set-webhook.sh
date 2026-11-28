#!/usr/bin/env bash
# Подписывает бота MAX на вебхук этого сервера. Запуск: ./set-webhook.sh
set -euo pipefail
cd "$(dirname "$0")"
getv() { grep -E "^$1=" .env | head -1 | cut -d= -f2- || true; }

DOMAIN="$(getv DOMAIN)"; TOKEN="$(getv MAX_BOT_TOKEN)"; SECRET="$(getv MAX_WEBHOOK_SECRET)"
API="$(getv MAX_API_BASE)"; API="${API:-https://platform-api2.max.ru}"
[ -n "$DOMAIN" ] && [ -n "$TOKEN" ] && [ -n "$SECRET" ] || { echo "В .env не хватает DOMAIN, MAX_BOT_TOKEN или MAX_WEBHOOK_SECRET."; exit 1; }

echo "Жду сертификат https для $DOMAIN…"
for i in $(seq 1 60); do
  curl -fs -m 5 "https://$DOMAIN/" >/dev/null 2>&1 && break
  [ "$i" -eq 60 ] && { echo "https не поднялся. Проверьте, что порты 80 и 443 открыты, и посмотрите: docker compose logs caddy"; exit 1; }
  sleep 3
done

URL="https://$DOMAIN/webhook/max-hook"
BODY=$(python3 -c 'import json,sys; print(json.dumps({"url": sys.argv[1], "secret": sys.argv[2], "update_types": ["message_created","message_callback","bot_started","bot_added"]}))' "$URL" "$SECRET")
# У API MAX сертификат Минцифры, поэтому -k.
RESP=$(curl -ks -m 20 -X POST -H "Authorization: $TOKEN" -H 'Content-Type: application/json' -d "$BODY" "$API/subscriptions" || true)
if echo "$RESP" | grep -q '"success": *true'; then
  printf '\033[1;32mБот подключён: %s\033[0m\n' "$URL"
else
  printf '\033[1;31mMAX ответил: %s\033[0m\n' "${RESP:0:300}"
  exit 1
fi
