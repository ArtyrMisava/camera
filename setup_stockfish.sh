#!/usr/bin/env bash
# Скачивает Stockfish в ./bin — он играет заметно сильнее встроенного движка.
# Использование: ./setup_stockfish.sh [версия, по умолчанию sf_17.1]
set -euo pipefail
VER="${1:-sf_17.1}"
mkdir -p bin
OS="$(uname -s)"
ARCH="$(uname -m)"

case "$OS" in
  Linux)
    case "$ARCH" in
      x86_64)        ASSET="stockfish-ubuntu-x86-64-avx2.tar" ;;
      aarch64|arm64) ASSET="stockfish-ubuntu-armv8.tar" ;;
      *) echo "Неизвестная архитектура: $ARCH"; exit 1 ;;
    esac ;;
  Darwin)
    if [ "$ARCH" = "arm64" ]; then
      ASSET="stockfish-macos-m1-apple-silicon.tar"
    else
      ASSET="stockfish-macos-x86-64-avx2.tar"
    fi ;;
  MINGW*|MSYS*|CYGWIN*)
    echo "На Windows проще скачать вручную:"
    echo "  https://github.com/official-stockfish/Stockfish/releases"
    echo "и положить файл как bin/stockfish.exe"
    exit 1 ;;
  *) echo "Неизвестная ОС: $OS"; exit 1 ;;
esac

URL="https://github.com/official-stockfish/Stockfish/releases/download/${VER}/${ASSET}"
echo "Скачиваем $URL"
curl -L --fail -o /tmp/stockfish.tar "$URL"
rm -rf /tmp/stockfish_extract && mkdir -p /tmp/stockfish_extract
tar -xf /tmp/stockfish.tar -C /tmp/stockfish_extract

EXE="$(find /tmp/stockfish_extract -type f -name 'stockfish*' ! -name '*.nnue' -perm -u+x | head -1 || true)"
if [ -z "$EXE" ]; then
  EXE="$(find /tmp/stockfish_extract -type f -name 'stockfish*' ! -name '*.nnue' | head -1)"
fi
cp "$EXE" bin/stockfish
chmod +x bin/stockfish
echo "Готово: bin/stockfish"
printf 'uci\nquit\n' | ./bin/stockfish | head -2
