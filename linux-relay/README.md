# MuseDive setup relay for Linux / Linux ペアリング中継

This is an **initial-pairing-only** BlueZ GATT peripheral for MuseDive for Android. It transports BLE packets over a temporary ADB forward (USB or Wireless debugging). The SDK token, encryption, HTTP verification and saved pairing remain on Android; never paste a token in this terminal. Apache-2.0; Copyright 2026 notef and Copyright 2026 hrvtuirvw (upstream-derived protocol and new Linux implementation).

**Requirements:** Linux with BlueZ GATT server (`org.bluez.GattManager1`) and LE advertising (`org.bluez.LEAdvertisingManager1`), a powered peripheral-capable Bluetooth adapter, `python3`, `python-dbus`, `python-gobject` (PyGObject/GLib), `bluez`, `bluez-utils`, and Android SDK Platform Tools (`adb`). On CachyOS: `sudo pacman -S --needed python python-dbus python-gobject bluez bluez-utils android-tools`. No pip packages. Preserve existing Bluetooth users; the script does not power-cycle the adapter or change its discovery/pairing settings. Check `bluetoothctl show` for `Roles: peripheral` and a free advertising instance. An adapter cannot guarantee concurrent BLE advertising with other applications.

1. Connect **one** Android phone by USB or via Android Wireless debugging. If this computer was already paired for Wireless debugging, use `adb connect <ip:port>` with the endpoint on the main Wireless debugging screen, not the pairing dialog. Run `adb devices -l` and copy its *exact* `device` serial. Do not use an `offline` emulator or another phone. Pair in a private location: this setup protocol trusts the first BLE central.
2. Run `./linux-relay/start.py --serial <exact-serial>` (or set `ANDROID_SERIAL`). The script creates `adb -s <serial> forward tcp:0 localabstract:gg.neighbor.musedive.setup.v1` and removes **only that allocated port** on normal exit or Ctrl+C. Leave the terminal running.
3. On Android: MuseDive → Pair with Muse → Use Muse on this phone. Copy the SDK token from [Muse Gadgets](https://gadgets.muse.ai/settings/sdk-tokens) **into MuseDive on Android only**, then tap **Paste and start**. In Muse on the same phone, enable community devices and add **MG-mac**. If asked about Wi-Fi, choose **Use current connection**. Return to MuseDive and check that the VM name is correct. Cancel immediately if you did not initiate the connection.
4. Wait for the relay result; disconnect ADB and turn off the debugging mode you used after setup. A successful relay exit is not proof that the real pairing is usable; check MuseDive on Android. Restart both ends after cancellation or disconnect. The relay waits at most five minutes; Android must stay foreground for 150 seconds and has a three-minute socket read timeout.

## No-Bluetooth emulator probe / Bluetoothなしのエミュレータ検証

With the matching **debug** APK and Android test APK installed on `emulator-5556`, first run in a separate terminal:

```sh
adb -s emulator-5556 shell am instrument -w -e class gg.neighbor.musedive.MacRelayTest#hostDiscovery -e macRelay true gg.neighbor.musedive.test/androidx.test.runner.AndroidJUnitRunner
```

While that waits, run `./linux-relay/start.py --serial emulator-5556 --probe`. Probe sends the zero-length ready frame and `get_device_info` with limit 20, checks ordered chunks and the token-free `device_info` JSON. It does not import/use BlueZ or advertise; it does not store or print the response. `--probe` requires an actually online ADB device and compatible test APK.

## Pairing diagnostics / ペアリングの診断

Add `--trace-stages` to the normal BLE relay command to report elapsed time, stage names, packet sizes and chunk indices/counts, without packet bodies or Bluetooth device identifiers. `tx_value_emitted` means the relay emitted a value update to BlueZ, not that Muse received it. Tracing is off by default and is separate from `--probe`.

通常のBLE中継に `--trace-stages` を付けると、処理段階・経過時間・パケットの長さ・分割番号だけを表示する。本文やBluetooth端末識別子は表示しない。`tx_value_emitted` はBlueZへの値更新で、Museでの受信までは確認していない。

## BlueZ limitation / BlueZ の制約

CoreBluetooth supplies the subscriber identity and `maximumUpdateValueLength`; the BlueZ D-Bus **GATT server** `StartNotify()`/`StopNotify()` callback does not supply a device path or per-central MTU. This implementation uses the first new BlueZ Device1 connection (or first RX write) as owner, stops advertising after that, rejects other device writes/reads, and **fails pairing** if a second device connects while it runs; it never disconnects unrelated Bluetooth peripherals. It sends Android a conservative 20-byte notification limit, not a fabricated negotiated MTU. A racing pre-owner subscription cannot be attributed to a device via this API and is denied. Therefore per-central subscription rejection and full Mac relay equivalence are **not verified**: do not claim a successful pairing until a real-phone assisted test proves this BlueZ behavior. One adapter already connected to unrelated Bluetooth devices may produce additional Device1 events and abort setup; prefer an otherwise idle controller. No BLE advertising, real central, or real pairing is proven by the emulator probe alone.

## 日本語手順

必要なのは、周辺機器ロール対応の電源ONのBluetoothコントローラ、BlueZのGATT/LE広告マネージャ、`python-dbus`・`python-gobject`・`adb`。USBまたはワイヤレスデバッグでADB接続する。ペア設定済みの無線接続は、設定画面本体の接続用IP・ポートを `adb connect <IP:ポート>` に指定する。接続後、`adb devices -l` の `device` 状態のシリアルを指定して `./linux-relay/start.py --serial <シリアル>` を実行する。MuseDiveでSDKトークンを**Androidアプリにのみ**貼り付けて開始し、同じスマホのMuseでコミュニティデバイス `MG-mac` を追加する。暗号鍵やトークンをLinuxに貼らない。完了はAndroidアプリで確認し、ADBを切断して使用したデバッグモードを無効にする。広告が見えても、実ペアリング成功の証明にはならない。BlueZの購読元識別の制限は上記を参照。複数端末が接続した場合は安全側で中止し、既存Bluetooth機器を切断しない。
