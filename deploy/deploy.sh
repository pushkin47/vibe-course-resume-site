#!/usr/bin/env bash
# Выкладка новой версии на сервере. Запуск из папки проекта: ./deploy/deploy.sh
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  echo "Нет файла .env. Скопируйте .env.example в .env и заполните." >&2
  exit 1
fi

echo "1/4 Забираю новую версию из Git"
git pull --ff-only

echo "2/4 Собираю и перезапускаю контейнеры"
docker compose --env-file .env -f deploy/compose.yaml up -d --build

echo "3/4 Состояние контейнеров"
docker compose --env-file .env -f deploy/compose.yaml ps

echo "4/4 Проверяю сайт"
DOMAIN=$(grep -E '^DOMAIN=' .env | cut -d= -f2)
sleep 3
curl -fsS -o /dev/null -w "Главная: %{http_code}\n" "https://$DOMAIN/"
curl -fsS "https://$DOMAIN/api/health" && echo
echo "Готово"
