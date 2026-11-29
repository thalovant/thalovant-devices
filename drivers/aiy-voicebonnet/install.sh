#!/bin/sh
# Install the Google AIY Voice Bonnet (AIY Voice Kit v2) support on a Raspberry Pi OS kernel that does not ship it.
# Run as root; safe to run again. DKMS rebuilds the modules for every kernel update after this.
#
# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: GPL-2.0-only
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
VER=1.0
SRC=/usr/src/aiy-voicebonnet-$VER
[ "$(id -u)" = 0 ] || { echo "run as root (sudo $0)"; exit 1; }

apt-get install -y dkms build-essential device-tree-compiler alsa-utils >/dev/null
apt-get install -y linux-headers-rpi-v8 >/dev/null 2>&1 || true   # the headers of the running kernel, kept current

# the three modules the Pi kernel lacks: the RT5645 codec, the card's machine driver, the KTD2026 LED driver
rm -rf "$SRC"; mkdir -p "$SRC"
cp "$HERE"/rt5645.c "$HERE"/rt5645.h "$HERE"/rl6231.h "$HERE"/leds-ktd202x.c "$HERE"/snd-aiy-voicebonnet.c "$HERE"/Kbuild "$HERE"/dkms.conf "$SRC"/
dkms remove "aiy-voicebonnet/$VER" --all >/dev/null 2>&1 || true
dkms add -m aiy-voicebonnet -v "$VER" >/dev/null
dkms build -m aiy-voicebonnet -v "$VER"
dkms install -m aiy-voicebonnet -v "$VER" --force

# the LED's colour channels (the Bonnet's own EEPROM overlay declares the chip without them)
OVL=/boot/firmware/overlays; [ -d "$OVL" ] || OVL=/boot/overlays
dtc -@ -I dts -O dtb -o "$OVL/aiy-voicebonnet-leds.dtbo" "$HERE/aiy-voicebonnet-leds.dts"
install -m 0755 "$HERE/aiy-bonnet-leds" /usr/local/sbin/aiy-bonnet-leds
install -m 0755 "$HERE/aiy-bonnet-audio" /usr/local/sbin/aiy-bonnet-audio
cat > /etc/systemd/system/aiy-bonnet-leds.service <<UNIT
[Unit]
Description=AIY Voice Bonnet LED channels
After=systemd-modules-load.service local-fs.target
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/aiy-bonnet-leds
[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/systemd/system/aiy-bonnet-audio.service <<UNIT
[Unit]
Description=AIY Voice Bonnet audio routing
After=sound.target systemd-modules-load.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStartPre=/bin/sh -c 'for i in 1 2 3 4 5 6 7 8 9 10; do [ -e /proc/asound/card0 ] && exit 0; sleep 1; done; exit 0'
ExecStart=/usr/local/sbin/aiy-bonnet-audio
[Install]
WantedBy=multi-user.target
UNIT
# ALSA's own sample-rate converter is linear interpolation, and badly aliased. The good ones are in libasound2-plugins, which
# drags in 50 packages (an ffmpeg stack) for two small files: take only those. Their libraries are in Raspberry Pi OS already.
PLUGDIR=$(dirname "$(find /usr/lib -name 'libasound_module_pcm_hw.so' -o -name 'libasound.so.2' 2>/dev/null | head -1)")/alsa-lib
[ -d "$PLUGDIR" ] || PLUGDIR=/usr/lib/$(dpkg-architecture -qDEB_HOST_MULTIARCH 2>/dev/null || echo aarch64-linux-gnu)/alsa-lib
if [ ! -e "$PLUGDIR/libasound_module_rate_speexrate_medium.so" ]; then
  TMP=$(mktemp -d); (cd "$TMP" && apt-get download libasound2-plugins >/dev/null && dpkg -x libasound2-plugins_*.deb x)
  for f in "$TMP"/x/usr/lib/*/alsa-lib/libasound_module_rate_speexrate*.so "$TMP"/x/usr/lib/*/alsa-lib/libasound_module_rate_samplerate*.so; do
    install -m 0644 "$f" "$PLUGDIR/"
  done
  install -m 0644 "$TMP"/x/usr/share/alsa/alsa.conf.d/10-speexrate.conf "$TMP"/x/usr/share/alsa/alsa.conf.d/10-samplerate.conf /usr/share/alsa/alsa.conf.d/
  rm -rf "$TMP"
  apt-get install -y libspeexdsp1 libsamplerate0 >/dev/null
fi
install -D -m 0644 "$HERE/asound-aiy-voicebonnet.conf" /etc/alsa/conf.d/60-aiy-voicebonnet.conf
printf 'snd-soc-rt5645\nsnd-aiy-voicebonnet\nleds-ktd202x\ni2c-dev\n' > /etc/modules-load.d/aiy-voicebonnet.conf
systemctl daemon-reload
systemctl enable aiy-bonnet-leds.service aiy-bonnet-audio.service >/dev/null 2>&1

# the card's device-tree node (from the Bonnet's EEPROM) waits for the I/O microcontroller's GPIO, which has no driver here
CMDLINE=/boot/firmware/cmdline.txt; [ -f "$CMDLINE" ] || CMDLINE=/boot/cmdline.txt
if ! grep -q fw_devlink "$CMDLINE"; then
  cp "$CMDLINE" "$CMDLINE.bak-aiy"
  sed -i 's/$/ fw_devlink=permissive/' "$CMDLINE"
  echo "added fw_devlink=permissive to $CMDLINE: reboot to apply"
fi
modprobe snd-soc-rt5645 snd-aiy-voicebonnet 2>/dev/null || true
echo "done: $(dkms status | grep aiy-voicebonnet | head -1)"
