#!/usr/bin/env bash
# Установка прототипа «Маркетинг в чате» на чистый сервер Ubuntu 22.04/24.04 в России.
# Запуск одной командой в консоли сервера (от root):
#   curl -fsSL https://raw.githubusercontent.com/mldanatoliy777-ctrl/marketing-v-chate/main/install-server.sh | bash
# Повторный запуск безопасен: обновит код и перезапустит, настройки сохранятся.
set -euo pipefail

REPO="https://github.com/mldanatoliy777-ctrl/marketing-v-chate.git"
DIR="/opt/marketing-v-chate"
say() { printf '\n\033[1;36m%s\033[0m\n' "$*"; }
ok()  { printf '\033[1;32m%s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31mОШИБКА: %s\033[0m\n' "$*"; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Запустите от root (в консоли Timeweb вы и так root)."

# ---------- 1. Docker ----------
say "1/6 Ставлю Docker и git…"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl git python3 >/dev/null
if ! command -v docker >/dev/null 2>&1; then
  apt-get install -y -qq docker.io >/dev/null
fi
if ! docker compose version >/dev/null 2>&1; then
  apt-get install -y -qq docker-compose-v2 >/dev/null 2>&1 || apt-get install -y -qq docker-compose-plugin >/dev/null
fi
docker compose version >/dev/null 2>&1 || die "Не получилось поставить docker compose."

# Docker Hub закрыт для России — качаем образы через зеркала
mkdir -p /etc/docker
if ! grep -q dockerhub.timeweb.cloud /etc/docker/daemon.json 2>/dev/null; then
  cat > /etc/docker/daemon.json <<'JSON'
{ "registry-mirrors": ["https://dockerhub.timeweb.cloud", "https://mirror.gcr.io"] }
JSON
fi
systemctl enable docker >/dev/null 2>&1 || true
systemctl restart docker
ok "Docker готов."

# ---------- 2. Код ----------
say "2/6 Скачиваю прототип…"
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull -q --ff-only; else git clone -q "$REPO" "$DIR"; fi
cd "$DIR"
chmod +x set-webhook.sh

# ---------- 3. Настройки ----------
say "3/6 Настройки…"
[ -f .env ] || cp .env.example .env
chmod 600 .env
getv() { grep -E "^$1=" .env | head -1 | cut -d= -f2- || true; }
setv() {
  python3 - "$1" "$2" <<'PY'
import sys
k, v = sys.argv[1], sys.argv[2]
lines = open('.env', encoding='utf-8').read().splitlines()
if any(l.startswith(k + '=') for l in lines):
    lines = [f"{k}={v}" if l.startswith(k + '=') else l for l in lines]
else:
    lines.append(f"{k}={v}")
open('.env', 'w', encoding='utf-8').write("\n".join(lines) + "\n")
PY
}
rand() { tr -dc 'A-Za-z0-9' < /dev/urandom | head -c "$1" || true; }

[ -n "$(getv POSTGRES_PASSWORD)" ]  || setv POSTGRES_PASSWORD "$(rand 24)"
[ -n "$(getv MAX_WEBHOOK_SECRET)" ] || setv MAX_WEBHOOK_SECRET "$(rand 32)"

if [ -z "$(getv DOMAIN)" ]; then
  IP=$(curl -4 -fsS -m 10 https://api.ipify.org 2>/dev/null || true)
  [ -n "$IP" ] || IP=$(ip -4 route get 1.1.1.1 2>/dev/null | grep -oP 'src \K[0-9.]+' || true)
  [ -n "$IP" ] || die "Не смог определить IP сервера."
  setv DOMAIN "$(echo "$IP" | tr . -).sslip.io"
fi
ok "Адрес сервера: https://$(getv DOMAIN)"

ask() {
  local k="$1" q="$2" v=""
  while [ -z "$(getv "$k")" ]; do
    printf '\n%s\n> ' "$q"
    read -r v < /dev/tty || die "Не могу прочитать ввод. Запустите команду в консоли сервера."
    v=$(printf '%s' "$v" | tr -d '\r' | sed 's/^ *//; s/ *$//')
    [ -n "$v" ] && setv "$k" "$v"
  done
}
ask MAX_BOT_TOKEN     "Вставьте токен бота MAX (business.max.ru → Чат-боты → ваш бот):"
ask GIGACHAT_AUTH_KEY "Вставьте ключ авторизации GigaChat (developers.sber.ru):"

# Проверка токена MAX. У API MAX сертификат Минцифры, поэтому -k.
MAX_API="$(getv MAX_API_BASE)"; MAX_API="${MAX_API:-https://platform-api2.max.ru}"
ME=$(curl -ks -m 15 -H "Authorization: $(getv MAX_BOT_TOKEN)" "$MAX_API/me" || true)
if echo "$ME" | grep -q '"user_id"'; then
  ok "Токен MAX верный: $(echo "$ME" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(d.get("first_name") or d.get("name") or d.get("username"))' 2>/dev/null)"
else
  printf '\033[1;33mMAX не подтвердил токен (ответ: %s). Проверьте токен; продолжаю.\033[0m\n' "${ME:0:200}"
fi

# Порты 80 и 443 нужны для сертификата и вебхука
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
fi

# ---------- 4. Запуск ----------
say "4/6 Скачиваю образы и запускаю базу, n8n и https (первый раз — несколько минут)…"
docker compose pull -q || die "Не удалось скачать образы Docker. Пришлите скриншот."
docker compose up -d
wait_n8n() {
  for _ in $(seq 1 90); do curl -fs -m 3 http://127.0.0.1:5678/healthz >/dev/null 2>&1 && return 0; sleep 2; done
  return 1
}
wait_n8n || die "n8n не запустился. Посмотрите: docker compose logs n8n"
ok "Всё запущено."

# ---------- 5. Сценарий ----------
say "5/6 Загружаю сценарий в n8n…"
PGPASS="$(getv POSTGRES_PASSWORD)"
cat > n8n/creds.json <<JSON
[{"id":"mvcPostgres01","name":"MVC Postgres","type":"postgres",
  "data":{"host":"postgres","port":5432,"database":"mvc","user":"mvc","password":"${PGPASS}","ssl":"disable"}}]
JSON
docker compose exec -T n8n n8n import:credentials --input=/files/creds.json >/dev/null 2>&1 || { rm -f n8n/creds.json; die "Не удалось загрузить подключение к базе."; }
rm -f n8n/creds.json
docker compose exec -T n8n n8n import:workflow --input=/files/workflow.json >/dev/null 2>&1 || die "Не удалось загрузить сценарий."
docker compose exec -T n8n n8n update:workflow --id=mvcPrototype01 --active=true >/dev/null 2>&1
docker compose restart n8n >/dev/null
wait_n8n || die "n8n не поднялся после перезапуска. Посмотрите: docker compose logs n8n"
ok "Сценарий включён."

# ---------- 6. Вебхук ----------
say "6/6 Подключаю бота MAX…"
./set-webhook.sh

cat <<TXT

$(printf '\033[1;32mГОТОВО.\033[0m')
Что дальше:
  1. Откройте своего бота в MAX и нажмите «Начать» — вы станете его владельцем.
  2. Добавьте бота администратором в канал салона — бот сам запомнит канал.
  3. Пришлите боту фото букета с подписью.

Полезные команды (сначала: cd $DIR):
  docker compose ps            — что запущено
  docker compose logs -f n8n   — журнал n8n
  ./set-webhook.sh             — переподключить бота
  bash install-server.sh       — обновить прототип из GitHub
TXT
