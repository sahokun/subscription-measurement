#!/bin/sh
# 測定用コンテナの agy にログインする。トークンは専用の Docker ボリュームに保存される。
set -eu
exec docker run --rm -it --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" \
  -v "$(command -v agy):/usr/local/bin/agy:ro" \
  -v subscription-measurement-agy-home:/home/bench \
  subscription-measurement-agy agy login --no-browser
