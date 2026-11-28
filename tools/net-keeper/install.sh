#!/bin/sh
# install.sh [PREFERRED_CONNECTION]  (run on the board, as root, from this folder)
#
# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
set -eu
install -m 755 net-keeper /usr/local/sbin/net-keeper
install -m 644 net-keeper.service net-keeper.timer /etc/systemd/system/
[ $# -gt 0 ] && printf '# the Wi-Fi connection to come back to when it is in the air\npreferred=%s\n' "$1" > /etc/net-keeper.conf
systemctl daemon-reload
systemctl enable -q --now net-keeper.timer
/usr/local/sbin/net-keeper --dry-run
