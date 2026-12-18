#!/usr/bin/env python3
# Copyright 2026 notef
# Copyright 2026 hrvtuirvw
# SPDX-License-Identifier: Apache-2.0
"""Temporary serial-scoped ADB forward, probe, or BlueZ peripheral."""
import argparse
import os
import re
import subprocess
import sys

from protocol import AndroidPipe, ProtocolError

SOCKET = "localabstract:gg.neighbor.musedive.setup.v1"
SERIAL = re.compile(r"[A-Za-z0-9._-]+(?::[0-9]{1,5})?\Z")


def adb(serial, *args):
    return subprocess.run(["adb", "-s", serial, *args], text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=True).stdout.strip()


def main(argv=None):
    parser = argparse.ArgumentParser(description="MuseDive temporary Linux pairing relay")
    parser.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL"), help="exact serial from adb devices -l (including wireless host:port)")
    parser.add_argument("--adapter", default="hci0", help="BlueZ adapter (default hci0)")
    parser.add_argument("--probe", action="store_true", help="Android device-info probe; no Bluetooth")
    parser.add_argument("--trace-stages", action="store_true", help="report BLE relay stages and frame metadata only")
    args = parser.parse_args(argv)
    if args.probe and args.trace_stages:
        parser.error("--trace-stages is for BLE pairing, not --probe")
    if not args.serial or not SERIAL.fullmatch(args.serial):
        parser.error("set --serial or ANDROID_SERIAL to an exact adb device serial")
    if not re.fullmatch(r"hci[0-9]+", args.adapter):
        parser.error("invalid BlueZ adapter")
    port = None
    pipe = None
    try:
        if adb(args.serial, "get-state") != "device":
            raise ProtocolError("phone is not an authorized ADB device")
        port_text = adb(args.serial, "forward", "tcp:0", SOCKET)
        if not port_text.isdecimal() or not 0 < int(port_text) < 65536:
            raise ProtocolError("ADB did not return a forwarded TCP port")
        port = int(port_text)
        print("Waiting for MuseDive on Android (up to five minutes)…", flush=True)
        pipe = AndroidPipe.connect(port)
        if args.probe:
            pipe.probe()
            print("Relay discovery passed (Bluetooth unused).")
        else:
            from bluez import Relay
            if not Relay(pipe, args.adapter, trace_stages=args.trace_stages).run():
                raise ProtocolError("pairing did not complete")
            print("Check MuseDive on Android for the saved pairing.")
        return 0
    except (ProtocolError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        # Never print ADB stderr or packet content: they might contain device details.
        print("Relay failed: " + type(exc).__name__ + (": " + str(exc) if isinstance(exc, ProtocolError) else ""), file=sys.stderr)
        return 1
    finally:
        if pipe is not None:
            pipe.close()
        if port is not None:
            try:
                adb(args.serial, "forward", "--remove", f"tcp:{port}")
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
                print("Warning: could not remove ADB forward; inspect adb forward --list", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
