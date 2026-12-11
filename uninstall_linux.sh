#!/bin/bash
# -----------------------------------------------------------------------------
# Nizi POS Connector — Linux Uninstaller
# Stops the application, removes binaries from /opt, cleans desktop launchers,
# autostart configurations, and purges user configuration/API keys.
# -----------------------------------------------------------------------------

set -e

# Under sudo, $HOME is root's; per-user state belongs to the invoking user.
TARGET_USER="${SUDO_USER:-$USER}"
TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"
TARGET_HOME="${TARGET_HOME:-$HOME}"

echo "============================================="
echo " Uninstalling Nizi POS Connector (Linux)"
echo "============================================="

# 1. Terminate running instances
echo "Stopping running instances..."
pkill -f "NiziPOSConnector" 2>/dev/null || true

# 2. Remove the package registration, then any remaining binaries and symlinks
if command -v dpkg >/dev/null 2>&1 && dpkg -s NiziPOSConnector >/dev/null 2>&1; then
    echo "Removing Debian package..."
    dpkg -r NiziPOSConnector || true
elif command -v rpm >/dev/null 2>&1 && rpm -q NiziPOSConnector >/dev/null 2>&1; then
    echo "Removing RPM package..."
    rpm -e NiziPOSConnector || true
elif command -v pacman >/dev/null 2>&1 && pacman -Q NiziPOSConnector >/dev/null 2>&1; then
    echo "Removing pacman package..."
    pacman -R --noconfirm NiziPOSConnector || true
fi

INSTALL_PREFIX="/opt/NiziPOSConnector"
if [ -d "$INSTALL_PREFIX" ]; then
    echo "Removing $INSTALL_PREFIX..."
    rm -rf "$INSTALL_PREFIX"
fi

if [ -f "/usr/bin/NiziPOSConnector" ]; then
    echo "Removing /usr/bin/NiziPOSConnector..."
    rm -f "/usr/bin/NiziPOSConnector"
fi

# 3. Remove Desktop and Autostart entries
rm -f /usr/share/applications/NiziPOSConnector.desktop
rm -f /etc/xdg/autostart/NiziPOSConnector.desktop
rm -f "$TARGET_HOME/.config/autostart/NiziPOSConnector.desktop" 2>/dev/null || true
rm -f "$TARGET_HOME/.local/share/applications/NiziPOSConnector.desktop" 2>/dev/null || true
rm -f /usr/share/icons/hicolor/256x256/apps/NiziPOSConnector.png

# Update desktop databases if tools available
if command -v update-desktop-database &>/dev/null; then
    update-desktop-database /usr/share/applications 2>/dev/null || true
fi
if command -v gtk-update-icon-cache &>/dev/null; then
    gtk-update-icon-cache -f /usr/share/icons/hicolor 2>/dev/null || true
fi

# 4. Remove user configuration, settings, and protected API key
# On Linux, platformdirs user_config_dir is: ~/.config/Nizi POS Connector
USER_CONFIG_DIR="$TARGET_HOME/.config/Nizi POS Connector"
if [ -d "$USER_CONFIG_DIR" ]; then
    echo "Removing user configuration and saved API key ($USER_CONFIG_DIR)..."
    rm -rf "$USER_CONFIG_DIR"
fi

echo "============================================="
echo "✅ Uninstallation complete! All files and keys removed."
echo "============================================="
