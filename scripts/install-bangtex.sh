#!/bin/sh
# Install a built BangTex engine alongside system TeX Live without replacing xetex.
# Usage: scripts/install-bangtex.sh <bangtex-source-dir> [prefix]
set -eu

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  echo "Usage: $0 <bangtex-source-dir> [prefix]" >&2
  exit 2
fi

SRC_DIR="$1"
PREFIX="${2:-/usr/local}"
LIB_DIR="$PREFIX/lib/bangtex"
BIN_DIR="$PREFIX/bin"

if [ -x "$SRC_DIR/build/bangtex-pgo/bangtex" ]; then
  ENGINE_BIN="$SRC_DIR/build/bangtex-pgo/bangtex"
elif [ -x "$SRC_DIR/build/bangtex" ]; then
  ENGINE_BIN="$SRC_DIR/build/bangtex"
else
  echo "error: no built bangtex binary found under $SRC_DIR/build" >&2
  exit 1
fi

FMT_SRC="$SRC_DIR/build/formats/xelatex.fmt"
if [ ! -f "$FMT_SRC" ]; then
  echo "error: missing private format $FMT_SRC" >&2
  exit 1
fi

XDVIPDFMX="$(command -v xdvipdfmx || true)"
if [ -z "$XDVIPDFMX" ]; then
  echo "error: xdvipdfmx not found on PATH" >&2
  exit 1
fi

mkdir -p "$LIB_DIR/formats" "$LIB_DIR/formats-plain" "$BIN_DIR"

# Atomically replace the binary so concurrent compiles never see a partial file.
install -m 0755 "$ENGINE_BIN" "$LIB_DIR/bangtex.new"
mv -f "$LIB_DIR/bangtex.new" "$LIB_DIR/bangtex"
ln -sf "$XDVIPDFMX" "$LIB_DIR/xdvipdfmx"

install -m 0644 "$FMT_SRC" "$LIB_DIR/formats/xelatex.fmt.new"
mv -f "$LIB_DIR/formats/xelatex.fmt.new" "$LIB_DIR/formats/xelatex.fmt"

# Materialize an uncompressed copy of the gzip format for faster startup.
if command -v gzip >/dev/null 2>&1; then
  gzip -dc "$FMT_SRC" > "$LIB_DIR/formats-plain/xelatex.fmt.new"
  chmod 0644 "$LIB_DIR/formats-plain/xelatex.fmt.new"
  mv -f "$LIB_DIR/formats-plain/xelatex.fmt.new" "$LIB_DIR/formats-plain/xelatex.fmt"
fi

cat > "$BIN_DIR/bangtex.new" <<EOF
#!/bin/sh
# BangTex launcher: configures private XeLaTeX format search path, TeX Live
# web2c lookup, and BangTex TFM cache optimizations before execing the binary.
export TEXMFCNF="\${TEXMFCNF:-/etc/texmf/web2c:/usr/share/texmf/web2c:/usr/share/texlive/texmf-dist/web2c}"
if [ -n "\${TEXFORMATS:-}" ]; then
  export TEXFORMATS="$LIB_DIR/formats-plain:$LIB_DIR/formats:\${TEXFORMATS}"
else
  export TEXFORMATS="$LIB_DIR/formats-plain:$LIB_DIR/formats:"
fi
# BangTex bundles Kpathsea 6.2.1 where openin_any=p rejects absolute paths
# resolved under /usr/share/texlive; use restricted mode when paranoid is set.
if [ "\${openin_any:-}" = "p" ]; then
  export openin_any="r"
fi
export XETEX_CACHE_FAILED_TFM="\${XETEX_CACHE_FAILED_TFM:-1}"
export BANGTEX_PROBE_INSTALLED_TFM_ONLY="\${BANGTEX_PROBE_INSTALLED_TFM_ONLY:-1}"
exec "$LIB_DIR/bangtex" "\$@"
EOF
chmod 0755 "$BIN_DIR/bangtex.new"
mv -f "$BIN_DIR/bangtex.new" "$BIN_DIR/bangtex"

"$BIN_DIR/bangtex" --version | head -n 2
