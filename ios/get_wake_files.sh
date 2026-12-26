#!/bin/bash
# What "Hey THURSDAY" on the iPhone needs and git doesn't hold, into ios/Thursday/Vendor (git-ignored). Run once before
# xcodegen; a second run does nothing. 160 MB down, 250 MB kept.
# - ONNX Runtime for iOS, from Microsoft's own NuGet package, the version the Mac runs (requirements.txt). Their Swift
#   package and its download server are gone (2026-12).
# - openWakeWord's two base models (v0.5.1, CC BY-NC-SA 4.0: not for commercial use, so not in this repo).
# Every file is checked against its SHA-256 here before it's used.
set -euo pipefail
cd "$(dirname "$0")"
OUT=Thursday/Vendor
OWW=https://github.com/dscripka/openWakeWord/releases/download/v0.5.1
ORT=1.31.0
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT"

get() {  # url, file, sha256
  curl -fsSL -o "$2" "$1"
  echo "$3  $2" | shasum -a 256 -c - >/dev/null || { echo "$1: not the file it should be" >&2; exit 1; }
}

[ -f $OUT/melspectrogram.onnx ] || { get $OWW/melspectrogram.onnx "$WORK/mel" ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f; mv "$WORK/mel" $OUT/melspectrogram.onnx; }
[ -f $OUT/embedding_model.onnx ] || { get $OWW/embedding_model.onnx "$WORK/emb" 70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f; mv "$WORK/emb" $OUT/embedding_model.onnx; }
if [ ! -d $OUT/onnxruntime.xcframework ]; then
  echo "ONNX Runtime $ORT (160 MB)"
  get https://api.nuget.org/v3-flatcontainer/microsoft.ml.onnxruntime/$ORT/microsoft.ml.onnxruntime.$ORT.nupkg "$WORK/ort.zip" \
    7e35fdb4f5adb62f01e60798e2e5ed05108f5fbbe1cca03fbcc37903cf7c5e3b
  unzip -q "$WORK/ort.zip" runtimes/ios/native/onnxruntime.xcframework.zip LICENSE -d "$WORK"
  unzip -q "$WORK/runtimes/ios/native/onnxruntime.xcframework.zip" -d "$WORK/ios"
  mv "$WORK/ios/onnxruntime.xcframework" $OUT/; mv "$WORK/LICENSE" $OUT/onnxruntime-LICENSE
fi
echo "Ready: $OUT"
