#!/usr/bin/env bash
# CI: install the debug APK on the emulator and screenshot the design demos.
set -u
APK=app/build/outputs/apk/debug/app-debug.apk
PKG=com.oniel.music
mkdir -p shots
adb install -r "$APK"
for d in games song cover answered panic; do
  adb shell am force-stop $PKG
  adb shell am start -n $PKG/.MainActivity --es demo $d
  sleep 6
  adb exec-out screencap -p > shots/$d.png
  echo "shot $d: $(stat -c %s shots/$d.png) bytes"
done
adb logcat -d -b crash | tail -n 80
exit 0
