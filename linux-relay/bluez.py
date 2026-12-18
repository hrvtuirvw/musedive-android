# Copyright 2026 notef
# Copyright 2026 hrvtuirvw
# SPDX-License-Identifier: Apache-2.0
"""BlueZ D-Bus GATT server. Only packet transport; never handles SDK credentials."""
import collections
import threading
import time

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

from protocol import MAX_QUEUE, ProtocolError

SERVICE = "7fdd3d1c-38ea-46cf-8b46-314ecf5f240c"
RX = "4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01"
TX = "d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c"
ROOT = "/gg/neighbor/musedive/linuxrelay"
PROPERTIES = "org.freedesktop.DBus.Properties"
GATT_SERVICE = "org.bluez.GattService1"
GATT_CHAR = "org.bluez.GattCharacteristic1"
ADVERTISEMENT = "org.bluez.LEAdvertisement1"


def denied(reason="not authorized"):
    raise dbus.exceptions.DBusException(reason, name="org.bluez.Error.NotAuthorized")


class PropertiesObject(dbus.service.Object):
    interface = None

    def props(self):
        raise NotImplementedError

    @dbus.service.method(PROPERTIES, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        return self.props() if interface == self.interface else {}

    @dbus.service.method(PROPERTIES, in_signature="ss", out_signature="v")
    def Get(self, interface, name):
        values = self.GetAll(interface)
        if name not in values:
            raise dbus.exceptions.DBusException("unknown property", name="org.freedesktop.DBus.Error.InvalidArgs")
        return values[name]


class Service(PropertiesObject):
    interface = GATT_SERVICE

    def props(self):
        return {"UUID": dbus.String(SERVICE), "Primary": dbus.Boolean(True),
                "Characteristics": dbus.Array([dbus.ObjectPath(ROOT + "/service/rx"), dbus.ObjectPath(ROOT + "/service/tx")], signature="o")}


class Characteristic(PropertiesObject):
    interface = GATT_CHAR

    def __init__(self, bus, path, relay, is_tx):
        super().__init__(bus, path)
        self.relay = relay
        self.is_tx = is_tx
        self.notifying = False
        self.value = b""

    def props(self):
        return {"UUID": dbus.String(TX if self.is_tx else RX),
                "Service": dbus.ObjectPath(ROOT + "/service"),
                "Flags": dbus.Array(["read", "notify"] if self.is_tx else ["write", "write-without-response"], signature="s"),
                "Notifying": dbus.Boolean(self.notifying),
                "Value": dbus.Array(self.value, signature="y")}

    @dbus.service.signal(PROPERTIES, signature="sa{sv}as")
    def PropertiesChanged(self, interface, changed, invalidated):
        pass

    @dbus.service.method(GATT_CHAR, in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, options):
        if not self.is_tx or not self.relay.is_owner(options.get("device")):
            denied()
        offset = int(options.get("offset", 0))
        if offset > len(self.value):
            raise dbus.exceptions.DBusException("invalid offset", name="org.bluez.Error.InvalidOffset")
        return dbus.Array(self.value[offset:], signature="y")

    @dbus.service.method(GATT_CHAR, in_signature="aya{sv}", out_signature="")
    def WriteValue(self, value, options):
        if self.is_tx:
            denied()
        device = options.get("device")
        data = bytes(value)
        offset = int(options.get("offset", 0))
        if not device or not data or offset != 0 or len(data) > 8192:
            raise dbus.exceptions.DBusException("invalid write", name="org.bluez.Error.InvalidValueLength")
        self.relay.claim(device)
        # BlueZ's D-Bus GATT server does not surface CoreBluetooth's per-central
        # maximumUpdateValueLength. An ATT default payload of 20 is safe.
        self.relay.pipe.send_ble(data, 20)
        self.relay.trace_packet("rx_forwarded", data)

    @dbus.service.method(GATT_CHAR, in_signature="", out_signature="")
    def StartNotify(self):
        if not self.is_tx or not self.relay.owner:
            self.relay.trace("tx_subscribe_denied")
            denied("no claimed central")
        self.notifying = True
        self.PropertiesChanged(GATT_CHAR, {"Notifying": dbus.Boolean(True)}, [])
        self.relay.trace("tx_subscribed")
        self.relay.drain()

    @dbus.service.method(GATT_CHAR, in_signature="", out_signature="")
    def StopNotify(self):
        if not self.is_tx:
            denied()
        self.notifying = False
        self.PropertiesChanged(GATT_CHAR, {"Notifying": dbus.Boolean(False)}, [])
        self.relay.trace("tx_unsubscribed")
        if self.relay.result is None and self.relay.owner:
            self.relay.finish(False, "Muse unsubscribed before pairing completed")

    def publish(self, packet):
        self.value = packet
        self.PropertiesChanged(GATT_CHAR, {"Value": dbus.Array(packet, signature="y")}, [])


class Advertisement(PropertiesObject):
    interface = ADVERTISEMENT

    def __init__(self, bus, path, relay):
        super().__init__(bus, path)
        self.relay = relay

    def props(self):
        return {"Type": dbus.String("peripheral"),
                "ServiceUUIDs": dbus.Array([SERVICE], signature="s"),
                "LocalName": dbus.String("MG-mac")}

    @dbus.service.method(ADVERTISEMENT, in_signature="", out_signature="")
    def Release(self):
        if not self.relay.stopping_advertising:
            self.relay.finish(False, "BlueZ removed the advertisement")


class GattApplication(dbus.service.Object):
    def __init__(self, bus, relay):
        super().__init__(bus, ROOT)
        self.service = Service(bus, ROOT + "/service")
        self.rx = Characteristic(bus, ROOT + "/service/rx", relay, False)
        self.tx = Characteristic(bus, ROOT + "/service/tx", relay, True)

    @dbus.service.method("org.freedesktop.DBus.ObjectManager", in_signature="", out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        return {obj._object_path: {obj.interface: obj.props()} for obj in (self.service, self.rx, self.tx)}


class Relay:
    def __init__(self, pipe, adapter="hci0", *, trace_stages=False):
        self._trace_left = 256 if trace_stages else 0
        self._trace_start = time.monotonic()
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        self.bus = dbus.SystemBus()
        self.path = "/org/bluez/" + adapter
        obj = self.bus.get_object("org.bluez", self.path)
        self.gatt = dbus.Interface(obj, "org.bluez.GattManager1")
        self.advertiser = dbus.Interface(obj, "org.bluez.LEAdvertisingManager1")
        if not bool(dbus.Interface(obj, PROPERTIES).Get("org.bluez.Adapter1", "Powered")):
            raise ProtocolError("Bluetooth adapter is powered off")
        self.pipe = pipe
        self.owner = None
        self.queue = collections.deque()
        self.pending = threading.BoundedSemaphore(MAX_QUEUE)
        self.result = None
        self.error = None
        self.registered_gatt = False
        self.registered_adv = False
        self.stopping_advertising = False
        self.app = GattApplication(self.bus, self)
        self.adv = Advertisement(self.bus, ROOT + "/advertisement", self)
        self.loop = GLib.MainLoop()
        self.bus.add_signal_receiver(self._changed, dbus_interface=PROPERTIES,
                                     signal_name="PropertiesChanged", path_keyword="path")
        self.bus.add_signal_receiver(self._added, dbus_interface="org.freedesktop.DBus.ObjectManager",
                                     signal_name="InterfacesAdded", path="/", bus_name="org.bluez")

    def is_owner(self, device):
        return self.owner is not None and str(device) == self.owner

    def trace(self, stage, **counts):
        if not getattr(self, "_trace_left", 0):
            return
        self._trace_left -= 1
        fields = "".join(f" {key}={value}" for key, value in counts.items())
        try:
            print(f"[relay +{time.monotonic() - self._trace_start:.3f}s] {stage}{fields}", flush=True)
        except OSError:
            self._trace_left = 0  # Trace output must not interrupt pairing.

    def trace_packet(self, stage, packet):
        if not getattr(self, "_trace_left", 0):
            return
        if len(packet) >= 3 and packet[0] == 254:
            self.trace(stage, bytes=len(packet), chunk_index=packet[1], chunk_total=packet[2])
        else:
            self.trace(stage, bytes=len(packet))

    def claim(self, device):
        device = str(device)
        if not device.startswith(self.path + "/dev_"):
            denied("unexpected adapter")
        if self.owner is not None and self.owner != device:
            denied("another central owns this session")
        if self.owner is None:
            self.owner = device
            self.trace("ble_connected_or_claimed")
            self.stop_advertising()

    def _added(self, path, interfaces):
        if "org.bluez.Device1" in interfaces and bool(interfaces["org.bluez.Device1"].get("Connected")):
            self._connected(path)

    def _changed(self, interface, changed, invalidated, path=None):
        if interface != "org.bluez.Device1" or "Connected" not in changed or not path:
            return
        if bool(changed["Connected"]):
            self._connected(path)
        elif self.is_owner(path):
            self.trace("ble_disconnected")
            self.finish(self.result == 0, "Muse disconnected before completion" if self.result is None else None)

    def _connected(self, path):
        if not str(path).startswith(self.path + "/dev_"):
            return
        if self.owner is None:
            self.claim(path)
        elif not self.is_owner(path):
            # Device1 signals do not identify the GATT consumer. Never forcibly
            # disconnect an unrelated Bluetooth peripheral: fail closed instead.
            self.finish(False, "another device connected during pairing")

    def stop_advertising(self):
        if not self.registered_adv:
            return
        self.stopping_advertising = True
        self.registered_adv = False
        self.advertiser.UnregisterAdvertisement(self.adv._object_path, reply_handler=lambda: None,
                                               error_handler=lambda err: self.finish(False, "cannot stop advertisement"))

    def _ready(self):
        self.registered_adv = True
        self.pipe.send_ready()
        self.trace("advertising_ready")
        print("Advertising MG-mac. Open Muse on Android; keep ADB connected.", flush=True)
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        try:
            while True:
                size, data = self.pipe.next_frame()
                if size not in (0, 65535) and not self.pending.acquire(blocking=False):
                    GLib.idle_add(self.finish, False, "notification queue full")
                    return
                GLib.idle_add(self.receive, size, data)
                if size in (0, 65535):
                    return
        except (OSError, ProtocolError) as exc:
            if isinstance(exc, ProtocolError):
                reason = str(exc)
            else:
                reason = "Android setup socket closed: " + type(exc).__name__
            GLib.idle_add(self.finish, False, reason)

    def receive(self, size, data):
        if size in (0, 65535):
            self.result = size
            self.trace("android_saved" if size == 0 else "android_rejected")
            GLib.timeout_add_seconds(2, self.finish, size == 0, None if size == 0 else "Android rejected pairing")
        else:
            self.trace_packet("android_response", data)
            if len(self.queue) >= MAX_QUEUE:
                self.finish(False, "notification queue full")
                return False
            self.queue.append(data)
            self.drain()
        return False

    def drain(self):
        if self.owner and self.app.tx.notifying:
            while self.queue:
                packet = self.queue.popleft()
                self.app.tx.publish(packet)
                self.trace_packet("tx_value_emitted", packet)
                self.pending.release()

    def finish(self, success, error=None):
        self.error = error
        self.result = 0 if success else 65535
        self.loop.quit()
        return False

    def run(self):
        try:
            def gatt_ready():
                self.registered_gatt = True
                self.advertiser.RegisterAdvertisement(self.adv._object_path, {},
                                                      reply_handler=self._ready,
                                                      error_handler=lambda err: self.finish(False, "BLE advertising failed: " + str(err)))
            self.gatt.RegisterApplication(ROOT, {}, reply_handler=gatt_ready,
                                          error_handler=lambda err: self.finish(False, "GATT registration failed: " + str(err)))
            GLib.timeout_add_seconds(300, self.finish, False, "five-minute relay timeout")
            self.loop.run()
            if self.error:
                raise ProtocolError(self.error)
            return self.result == 0
        finally:
            if self.registered_adv:
                self.stop_advertising()
            if self.registered_gatt:
                self.gatt.UnregisterApplication(ROOT, reply_handler=lambda: None,
                                                error_handler=lambda err: None)
