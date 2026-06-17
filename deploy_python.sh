#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_DIR="$SCRIPT_DIR/.venv"
SRC_DIR="$SCRIPT_DIR/src"
DATA_DIR="$SCRIPT_DIR/data"
SERVICE_NAME="zonein"

# ── Helpers ───────────────────────────────────────────────────────────────────

info() { echo ""; echo ">>> $1"; }
ok()   { echo "    ✓ $1"; }
warn() { echo "    ! $1"; }
die()  { echo ""; echo "ERROR: $1"; exit 1; }

echo "================================================"
echo "  ZoneIn — Python deploy (Raspberry Pi)"
echo "================================================"

# ── Preflight: .env ───────────────────────────────────────────────────────────

info "Checking .env..."
[ -f "$SCRIPT_DIR/.env" ] || die ".env not found. Run: cp .env.example .env  then fill in your values."
grep -q "your_telegram_bot_token_here"   "$SCRIPT_DIR/.env" && die "BOT_TOKEN is still a placeholder in .env."
grep -q "your_fernet_encryption_key_here" "$SCRIPT_DIR/.env" && die "ENCRYPTION_KEY is still a placeholder. Generate one with:
    python3 -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
ok ".env looks good"

# ── Find Python 3.10+ ─────────────────────────────────────────────────────────

info "Looking for Python 3.10+..."
PYTHON=""
for cmd in python3.12 python3.11 python3.10 python3; do
    if command -v "$cmd" &>/dev/null; then
        PY_MINOR=$("$cmd" -c "import sys; print(sys.version_info.minor)" 2>/dev/null || echo 0)
        PY_MAJOR=$("$cmd" -c "import sys; print(sys.version_info.major)" 2>/dev/null || echo 0)
        if [ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -ge 10 ]; then
            PYTHON="$cmd"
            break
        fi
    fi
done

if [ -z "$PYTHON" ]; then
    warn "Python 3.10+ not found. Trying to install python3.11 via apt..."
    sudo apt-get update -qq
    sudo apt-get install -y python3.11 python3.11-venv python3.11-dev \
        || die "Could not install Python 3.11. Please install it manually:
    sudo apt-get install python3.11 python3.11-venv"
    PYTHON="python3.11"
fi

ok "Using $("$PYTHON" --version)"

# ── System dependencies ───────────────────────────────────────────────────────
#
# - libffi-dev / libssl-dev: required to compile the 'cryptography' package
# - gcc: C compiler, needed for some pip packages
# - cargo / rustc: Rust compiler — required by 'cryptography' on ARM if no
#   pre-built wheel is available (common on Pi 3 armhf). This is a large
#   install (~500 MB) and may take several minutes. Safe to skip if
#   cryptography installs without it.

info "Installing system dependencies..."
sudo apt-get update -qq
sudo apt-get install -y \
    python3-dev \
    python3-venv \
    python3-pip \
    libffi-dev \
    libssl-dev \
    gcc \
    || warn "Some apt packages failed — will try pip install anyway."

# Try to install Rust (needed to build 'cryptography' from source on ARM).
# Skip gracefully if unavailable.
if ! command -v cargo &>/dev/null; then
    warn "Rust/cargo not found. Attempting to install (needed if 'cryptography' has no wheel for your platform)..."
    sudo apt-get install -y cargo rustc 2>/dev/null \
        && ok "Rust installed" \
        || warn "Could not install Rust via apt. If 'cryptography' fails below, run:
         curl https://sh.rustup.rs -sSf | sh -s -- -y && source \$HOME/.cargo/env"
else
    ok "Rust/cargo already installed"
fi

# ── Virtual environment ───────────────────────────────────────────────────────

info "Setting up virtual environment..."
if [ ! -d "$VENV_DIR" ]; then
    "$PYTHON" -m venv "$VENV_DIR"
    ok "Created $VENV_DIR"
else
    ok "Using existing $VENV_DIR"
fi

# ── Upgrade pip ───────────────────────────────────────────────────────────────

info "Upgrading pip..."
"$VENV_DIR/bin/pip" install --upgrade pip --quiet
ok "pip up to date"

# ── Install requirements ──────────────────────────────────────────────────────
#
# 'cryptography' is the tricky one on Raspberry Pi 3.
# First attempt: normal install (uses a pre-built wheel if available).
# Fallback: install the system cryptography lib and let pip use it.

info "Installing Python requirements (may take several minutes on Pi 3)..."
if ! "$VENV_DIR/bin/pip" install -r "$SRC_DIR/requirements.txt"; then
    warn "pip install failed. Trying fallback: system cryptography + remaining packages..."
    sudo apt-get install -y python3-cryptography 2>/dev/null || true
    "$VENV_DIR/bin/pip" install \
        pyTelegramBotAPI \
        python-dotenv \
        APScheduler \
        SQLAlchemy \
        || die "Requirements install failed. Check the errors above."
    # Make the system cryptography visible inside the venv
    SITE_PKG=$("$PYTHON" -c "import sysconfig; print(sysconfig.get_path('purelib'))")
    VENV_SITE=$("$VENV_DIR/bin/python" -c "import sysconfig; print(sysconfig.get_path('purelib'))")
    ln -sf "$SITE_PKG/cryptography" "$VENV_SITE/cryptography" 2>/dev/null \
        || warn "Could not symlink system cryptography — you may need to recreate the venv with --system-site-packages."
fi
ok "Requirements installed"

# ── Data directory ────────────────────────────────────────────────────────────

mkdir -p "$DATA_DIR"
ok "Data directory ready at $DATA_DIR"

# ── Systemd service (optional) ────────────────────────────────────────────────

echo ""
read -rp "Install as a systemd service so it starts on boot? [y/N] " INSTALL_SERVICE
if [[ "$INSTALL_SERVICE" =~ ^[Yy]$ ]]; then
    SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

    sudo tee "$SERVICE_FILE" > /dev/null <<EOF
[Unit]
Description=ZoneIn Telegram Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${USER}
WorkingDirectory=${SCRIPT_DIR}
ExecStart=${VENV_DIR}/bin/python ${SRC_DIR}/main.py
EnvironmentFile=${SCRIPT_DIR}/.env
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=15

[Install]
WantedBy=multi-user.target
EOF

    sudo systemctl daemon-reload
    sudo systemctl enable "$SERVICE_NAME"
    sudo systemctl restart "$SERVICE_NAME"

    echo ""
    ok "Service installed and started"
    echo ""
    echo "    sudo systemctl status $SERVICE_NAME      # status"
    echo "    sudo journalctl -u $SERVICE_NAME -f      # live logs"
    echo "    sudo systemctl stop $SERVICE_NAME        # stop"
    echo "    sudo systemctl start $SERVICE_NAME       # start"
    echo "    sudo systemctl restart $SERVICE_NAME     # restart after code changes"
else
    echo ""
    info "Starting bot in foreground (Ctrl+C to stop)..."
    cd "$SCRIPT_DIR"
    PYTHONUNBUFFERED=1 "$VENV_DIR/bin/python" "$SRC_DIR/main.py"
fi
