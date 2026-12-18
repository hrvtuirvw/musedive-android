# Copyright 2026 notef
# Copyright 2026 hrvtuirvw
# SPDX-License-Identifier: Apache-2.0
import json
import io
from contextlib import redirect_stdout
import os
import socket
import struct
import sys
import threading
import collections
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from protocol import AndroidPipe, MAGIC, PROBE, ProtocolError, MAX_PACKET
import bluez
import start


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.host, self.android = socket.socketpair()
        self.android.sendall(MAGIC[:2] + MAGIC[2:])
        self.pipe = AndroidPipe(self.host)

    def tearDown(self):
        self.host.close()
        self.android.close()

    def test_exact_handshake_and_wire(self):
        self.pipe.send_ready()
        self.assertEqual(self.android.recv(2), b'\0\0')
        self.pipe.send_ble(b'abc', 20)
        self.assertEqual(self.android.recv(7), b'\0\x03\0\x14abc')
        self.android.sendall(b'\0\x02A')
        self.android.sendall(b'B')
        self.assertEqual(self.pipe.next_frame(), (2, b'AB'))
        self.android.sendall(b'\xff\xff')
        self.assertEqual(self.pipe.next_frame(), (65535, b''))

    def test_reject_oversized_or_truncated(self):
        self.android.sendall(struct.pack('>H', MAX_PACKET + 1))
        with self.assertRaisesRegex(ProtocolError, 'oversized'):
            self.pipe.next_frame()
        self.android.close()
        with self.assertRaises(ProtocolError):
            self.pipe.next_frame()
        self.android = socket.socket(socket.AF_UNIX)

    def test_probe_multichunk_and_no_token(self):
        info = json.dumps({'type':'device_info','device':'test'}, separators=(',',':')).encode()
        def remote():
            self.assertEqual(self.android.recv(2), b'\0\0')
            self.assertEqual(self.android.recv(4 + len(PROBE)), struct.pack('>HH',len(PROBE),20) + PROBE)
            fragments = [info[i:i+17] for i in range(0,len(info),17)]
            for i, part in enumerate(fragments):
                frame = bytes((254,i,len(fragments))) + part
                self.android.sendall(struct.pack('>H',len(frame)) + frame)
        worker = threading.Thread(target=remote);worker.start()
        self.assertEqual(self.pipe.probe()['type'],'device_info');worker.join(timeout=2)
        self.assertFalse(worker.is_alive())

    def test_probe_rejects_token(self):
        text = b'{"type":"device_info","sdk_token":"x"}'
        fragments = [text[i:i+17] for i in range(0,len(text),17)]
        for i, fragment in enumerate(fragments):
            frame = bytes((254,i,len(fragments))) + fragment
            self.android.sendall(struct.pack('>H',len(frame)) + frame)
        with patch.object(self.pipe, 'send_ready'), patch.object(self.pipe, 'send_ble'):
            with self.assertRaisesRegex(ProtocolError, 'invalid device info'):self.pipe.probe()

    def test_probe_rejects_out_of_order_chunks(self):
        self.android.sendall(b'\0\x04\xfe\x01\x02x')
        with patch.object(self.pipe, 'send_ready'), patch.object(self.pipe, 'send_ble'):
            with self.assertRaisesRegex(ProtocolError, 'chunk'):self.pipe.probe()

    def test_reject_invalid_write_bounds(self):
        for data, limit in ((b'', 20), (b'x' * 8193,20), (b'x',19), (b'x',161)):
            with self.assertRaises(ProtocolError):self.pipe.send_ble(data,limit)

    def test_wait_through_forward_before_android_listens(self):
        early, early_peer = socket.socketpair()
        ready, ready_peer = socket.socketpair()
        with early, early_peer, ready, ready_peer:
            early_peer.close()
            ready_peer.sendall(MAGIC)
            with patch('protocol.socket.create_connection', side_effect=[early, ready]) as connect, patch('protocol.time.sleep'):
                pipe = AndroidPipe.connect(12345, deadline=1)
            self.assertIs(pipe.sock, ready)
            self.assertEqual(connect.call_count, 2)
            self.assertEqual(early.fileno(), -1)
            self.assertEqual(ready.gettimeout(), 180)

    def test_partial_handshake_is_not_retried(self):
        host, peer = socket.socketpair()
        with host, peer:
            peer.sendall(MAGIC[:2])
            peer.close()
            with patch('protocol.socket.create_connection', return_value=host) as connect:
                with self.assertRaisesRegex(ProtocolError, 'closed the setup socket'):
                    AndroidPipe.connect(12345, deadline=1)
            connect.assert_called_once()
            self.assertEqual(host.fileno(), -1)

    def test_bad_handshake(self):
        other, peer = socket.socketpair()
        try:
            peer.sendall(b'WRNG')
            with self.assertRaisesRegex(ProtocolError,'handshake'):AndroidPipe(other)
        finally:
            other.close();peer.close()


class BluezPolicyTest(unittest.TestCase):
    def test_advertisement_and_gatt_descriptor(self):
        adv=bluez.Advertisement.__new__(bluez.Advertisement)
        self.assertEqual(str(adv.props()['LocalName']),'MG-mac')
        svc=bluez.Service.__new__(bluez.Service)
        self.assertEqual(str(svc.props()['UUID']),bluez.SERVICE)

    def test_properties_and_owner_write_filter(self):
        class Fake:
            owner = None
            pipe = None
            def trace_packet(self, stage, packet): pass
            def claim(self, device):
                if self.owner and self.owner != str(device):bluez.denied()
                self.owner = str(device)
            def is_owner(self, device):return self.owner == str(device)
        f = Fake(); f.pipe = type('Pipe', (), {'send_ble':lambda self, data, limit: None})()
        rx = bluez.Characteristic.__new__(bluez.Characteristic)
        rx.relay=f;rx.is_tx=False
        rx.WriteValue([1,2],{'device':'/org/bluez/hci0/dev_A', 'offset':0})
        self.assertEqual(f.owner,'/org/bluez/hci0/dev_A')
        with self.assertRaises(Exception):rx.WriteValue([1],{'device':'/org/bluez/hci0/dev_B'})
        tx = bluez.Characteristic.__new__(bluez.Characteristic)
        tx.relay=f;tx.is_tx=True;tx.value=b'ab'
        self.assertEqual(bytes(tx.ReadValue({'device':f.owner,'offset':1})),b'b')
        with self.assertRaises(Exception):tx.ReadValue({'device':'/org/bluez/hci0/dev_B'})

    def test_notify_requires_known_owner(self):
        r=type('Relay',(),{'owner':None, 'trace':lambda self, stage: None})()
        tx=bluez.Characteristic.__new__(bluez.Characteristic)
        tx.relay=r;tx.is_tx=True
        with self.assertRaises(Exception):tx.StartNotify()

    def test_trace_keeps_dbus_notify_method_and_logs_only_metadata(self):
        r = bluez.Relay.__new__(bluez.Relay)
        r.owner = '/org/bluez/hci0/dev_PRIVATE'
        r._trace_start = bluez.time.monotonic()
        r._trace_left = 3
        r.drain = lambda: None
        tx = bluez.Characteristic.__new__(bluez.Characteristic)
        tx.relay = r
        tx.is_tx = True
        tx.PropertiesChanged = lambda *args: None
        dispatch, _ = bluez.dbus.service._method_lookup(tx, 'StartNotify', bluez.GATT_CHAR)
        out = io.StringIO()
        with redirect_stdout(out):
            dispatch(tx)
            r.trace_packet('rx_forwarded', bytes((254, 0, 3)) + b'PRIVATE_PAYLOAD')
            r.trace_packet('android_response', b'PRIVATE_PAYLOAD')
            r.trace('over_budget')
        self.assertTrue(tx.notifying)
        self.assertIn('tx_subscribed', out.getvalue())
        self.assertIn('chunk_index=0 chunk_total=3', out.getvalue())
        self.assertIn('android_response bytes=', out.getvalue())
        self.assertNotIn('PRIVATE', out.getvalue())
        self.assertNotIn('over_budget', out.getvalue())

    def test_queue_drains_only_when_owned_and_subscribed(self):
        r=bluez.Relay.__new__(bluez.Relay)
        r.owner=None
        r.queue=collections.deque([b'first',b'second'])
        r.pending=threading.BoundedSemaphore(512)
        r.pending.acquire();r.pending.acquire()
        seen=[]
        r.app=type('App',(),{'tx':type('Tx',(),{'notifying':True,'publish':lambda self,p:seen.append(p)})()})()
        r.drain();self.assertEqual(seen,[])
        r.owner='/org/bluez/hci0/dev_A';r.drain()
        self.assertEqual(seen,[b'first',b'second'])
        self.assertFalse(r.queue)

    def test_second_connection_fails_without_disconnect(self):
        r=bluez.Relay.__new__(bluez.Relay)
        r.path='/org/bluez/hci0';r.owner='/org/bluez/hci0/dev_A';r.error=None
        r.finish=lambda success, reason: setattr(r,'error',reason)
        r._connected('/org/bluez/hci0/dev_B')
        self.assertIn('another device',r.error)


class LauncherTest(unittest.TestCase):
    def test_forward_cleanup_on_probe_success(self):
        calls=[]
        class FakePipe:
            def probe(self):calls.append('probe')
            def close(self):calls.append('close')
        def fake_adb(serial,*args):
            calls.append((serial,*args))
            return {'get-state':'device', 'forward':'45678'}[args[0]] if args[:2] != ('forward','--remove') else ''
        for serial in ('emulator-5556', '192.0.2.1:41327', 'adb-example._adb-tls-connect._tcp'):
            with self.subTest(serial=serial):
                calls.clear()
                with patch.object(start,'adb',fake_adb),patch.object(start.AndroidPipe,'connect',return_value=FakePipe()):
                    self.assertEqual(start.main(['--serial',serial,'--probe']),0)
                self.assertEqual(calls[-1],(serial,'forward','--remove','tcp:45678'))
                self.assertIn('close',calls)

    def test_reject_bad_serial_before_adb(self):
        with patch.object(start,'adb',side_effect=AssertionError('adb called')):
            with self.assertRaises(SystemExit):start.main(['--serial','x;bad','--probe'])


if __name__ == '__main__':unittest.main()
