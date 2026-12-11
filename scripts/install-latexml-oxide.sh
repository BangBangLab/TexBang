#!/bin/sh
# Install latexml_oxide (the HTML / ar5iv converter used by TexBang web previews).
# Usage: scripts/install-latexml-oxide.sh [prefix] [local-tarball]
set -eu

VERSION="${LATEXML_OXIDE_VERSION:-0.8.0}"
PREFIX="${1:-/usr/local}"
LOCAL_TARBALL="${2:-}"
BIN_DIR="$PREFIX/bin"

ARCH="$(uname -m)"
case "$ARCH" in
  x86_64|amd64)
    TARGET="x86_64-unknown-linux-gnu"
    if [ "$VERSION" = "0.8.0" ]; then
      EXPECTED_SHA256="2f806c737c063c744fb0c5c3a8e33200dd873c72dc7f998da56e86d8b0f718a2"
    else
      EXPECTED_SHA256=""
    fi
    ;;
  aarch64|arm64)
    TARGET="aarch64-unknown-linux-gnu"
    EXPECTED_SHA256=""
    ;;
  *)
    echo "error: unsupported architecture: $ARCH" >&2
    exit 1
    ;;
esac

ASSET="latexml-oxide-${VERSION}-${TARGET}.tar.gz"
URL="https://github.com/dginev/latexml-oxide/releases/download/${VERSION}/${ASSET}"
SHA_URL="${URL}.sha256"

TMP_DIR="$(mktemp -d)"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT INT TERM

TARBALL="$TMP_DIR/$ASSET"
if [ -n "$LOCAL_TARBALL" ]; then
  if [ ! -f "$LOCAL_TARBALL" ]; then
    echo "error: tarball not found: $LOCAL_TARBALL" >&2
    exit 1
  fi
  cp "$LOCAL_TARBALL" "$TARBALL"
else
  if ! command -v curl >/dev/null 2>&1; then
    echo "error: curl is required to download latexml-oxide" >&2
    exit 1
  fi
  curl -fsSL --retry 3 -o "$TARBALL" "$URL"
  if [ -z "$EXPECTED_SHA256" ] || [ "$VERSION" != "0.8.0" ]; then
    curl -fsSL --retry 3 -o "$TMP_DIR/sha256" "$SHA_URL"
    EXPECTED_SHA256="$(awk '{print $1; exit}' "$TMP_DIR/sha256")"
  fi
fi

if [ -n "$EXPECTED_SHA256" ]; then
  ACTUAL_SHA256="$(sha256sum "$TARBALL" | awk '{print $1}')"
  if [ "$ACTUAL_SHA256" != "$EXPECTED_SHA256" ]; then
    echo "error: sha256 mismatch for $ASSET (expected $EXPECTED_SHA256, got $ACTUAL_SHA256)" >&2
    exit 1
  fi
fi

tar -xzf "$TARBALL" -C "$TMP_DIR"
BIN_SRC="$(find "$TMP_DIR" -maxdepth 3 -type f -name latexml_oxide | head -n 1)"
if [ -z "$BIN_SRC" ] || [ ! -f "$BIN_SRC" ]; then
  echo "error: latexml_oxide binary not found in archive" >&2
  exit 1
fi

mkdir -p "$BIN_DIR"
install -m 0755 "$BIN_SRC" "$BIN_DIR/latexml_oxide.new"
mv -f "$BIN_DIR/latexml_oxide.new" "$BIN_DIR/latexml_oxide"

"$BIN_DIR/latexml_oxide" --version
