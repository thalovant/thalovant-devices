# net-keeper

Keeps a board on a good Wi-Fi connection (see the top of `net-keeper` for what it does and why). Installed by hand on
the test boards on 2026-11-26:

```bash
# from tools/net-keeper
scp net-keeper net-keeper.service net-keeper.timer install.sh BOARD:/tmp/net-keeper/
ssh BOARD 'cd /tmp/net-keeper && sudo sh install.sh [PREFERRED_CONNECTION]'
journalctl -u net-keeper        # what it did
sudo net-keeper --dry-run       # what it would do
```
Remove: `sudo systemctl disable --now net-keeper.timer; sudo rm /usr/local/sbin/net-keeper /etc/systemd/system/net-keeper.* /etc/net-keeper.conf`.
