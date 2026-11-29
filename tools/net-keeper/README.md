# net-keeper

Keeps a board on a good Wi-Fi connection (see the top of `net-keeper` for what it does and why). It uses NetworkManager,
and is installed by hand:

```bash
# from tools/net-keeper; `board` is the Pi as you reach it with ssh
ssh board 'mkdir -p net-keeper'
scp net-keeper net-keeper.service net-keeper.timer install.sh board:net-keeper/
ssh board 'cd net-keeper && sudo sh install.sh'        # add the name of the connection you prefer, if you have one
ssh board 'journalctl -u net-keeper'                   # what it did
ssh board 'sudo net-keeper --dry-run'                  # what it would do
```
Remove: `sudo systemctl disable --now net-keeper.timer; sudo rm /usr/local/sbin/net-keeper /etc/systemd/system/net-keeper.* /etc/net-keeper.conf`.
