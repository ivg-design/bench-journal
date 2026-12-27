#!/usr/bin/env python3
"""TEST TOOL: a fake FNIRSI DPS-150 power supply on a pseudo-terminal.

Written clean-room from docs/PROTOCOLS.md (DPS-150 section): the device side of the binary protocol.
  - frames  F0/F1 CMD REG LEN DATA CHK, CHK = (REG + LEN + sum(DATA)) & 0xFF; bad checksums are dropped
  - session C1 1/0: with no session open the device answers nothing and ignores SETs (as the real one);
    the front panel (panel_* helpers) is locked while a session is open
  - GET answers every register incl. the 139-byte dump (FF) and the model / hw / fw strings
  - SET (B1) applies setpoints, presets, thresholds, brightness, volume, metering, output
  - a resistive load on the output: CV until the current limit, then CC; P = V·I
  - while a session is open: C0, C3, C4, E2, E3 every 500 ms (plus D9/DA while metering and on),
    DB/DC/DD whenever they change
  - OVP / OCP / OPP trip on the measured output and switch it off
  - test flags: ignore_sets (True or a set of registers), mute (answer nothing)

Usage (standalone):  python3 -I dps150_emu.py [transcript.log] [--load OHMS]
  The first stdout line is the pty slave path (/dev/ttysNNN). Every frame received (RX) and sent (TX)
  is appended to the transcript, as hex.

Importable:  path, emu = start_emulator(transcript=None, load_ohms=10.0)  ...  emu.stop()
  (runs in a thread of the calling process; `emu` exposes the state and the test helpers)
"""
import os
import select
import struct
import sys
import threading
import time

HDR_HOST, HDR_DEV = 0xF1, 0xF0
GET, SET, BAUD, SESSION = 0xA1, 0xB1, 0xB0, 0xC1
PUSH_EVERY = 0.5
TICK = 0.05
PROT_LIMITS = (32.0, 5.5, 160.0, 100.0, 30.0)   # upper limits of OVP, OCP, OPP, OTP, LVP (dump 119..138)


def chk(reg, data):
    return (reg + len(data) + sum(data)) & 0xFF


def frame(reg, data, hdr=HDR_DEV, cmd=GET):
    data = bytes(data)
    return bytes([hdr, cmd, reg, len(data)]) + data + bytes([chk(reg, data)])


def f32(x):
    return struct.pack('<f', float(x))


class Emulator:
    def __init__(self, master, transcript=None, load_ohms=10.0):
        self.master = master
        self.transcript = transcript
        self.lock = threading.RLock()
        self.buf = bytearray()
        self.running = True
        self.bad_frames = 0
        # device state
        self.vin = 24.0
        self.vset = 5.0
        self.iset = 1.0
        self.vout = self.iout = self.pout = 0.0
        self.temp = 25.0
        self.presets = [[3.3, 0.5], [5.0, 1.0], [9.0, 1.0], [12.0, 1.0], [15.0, 0.5], [19.0, 0.5]]
        self.prot = {'ovp': 31.0, 'ocp': 5.2, 'opp': 155.0, 'otp': 80.0, 'lvp': 4.5}
        self.brightness = 10
        self.volume = 0
        self.metering = False
        self.ah = self.wh = 0.0
        self.output = False
        self.protection = 0
        self.mode = 1                 # 1 CV, 0 CC
        self.imax = 5.1
        self.load = float(load_ohms)
        self.model, self.hw, self.fw = 'DPS-150', 'V1.0', 'V1.2 (pty-emu)'
        # session / test bookkeeping
        self.session_open = False
        self.sessions_opened = 0
        self.sessions_closed = 0
        self.ignore_sets = False      # True, or a set of registers whose SETs are ignored
        self.mute = False             # answer nothing at all
        self.rx_frames = []           # (cmd, reg, data) in order
        self._last_push = 0.0
        self._last_tick = time.monotonic()
        self._reported = (None, None, None)   # (output, protection, mode) last pushed

    @property
    def vmax(self):
        return max(0.0, self.vin - 0.2)

    # ---- transcript / tx
    def log(self, direction, data):
        if not self.transcript:
            return
        with open(self.transcript, 'a') as f:
            f.write(f'{time.time():.3f} {direction} {data.hex(" ").upper()}\n')

    def send(self, reg, data):
        if self.mute:
            return
        fr = frame(reg, data)
        self.log('TX', fr)
        try:
            os.write(self.master, fr)
        except OSError:
            pass

    # ---- state
    def dump(self):
        b = bytearray(139)
        struct.pack_into('<7f', b, 0, self.vin, self.vset, self.iset, self.vout, self.iout, self.pout, self.temp)
        for n, (v, i) in enumerate(self.presets):
            struct.pack_into('<2f', b, 28 + 8 * n, v, i)
        struct.pack_into('<5f', b, 76, *(self.prot[k] for k in ('ovp', 'ocp', 'opp', 'otp', 'lvp')))
        b[96], b[97], b[98] = self.brightness, self.volume, 1 if self.metering else 0
        struct.pack_into('<2f', b, 99, self.ah, self.wh)
        b[107], b[108], b[109], b[110] = 1 if self.output else 0, self.protection, self.mode, 1
        struct.pack_into('<2f', b, 111, self.vmax, self.imax)
        struct.pack_into('<5f', b, 119, *PROT_LIMITS)
        return bytes(b)

    def reg_value(self, reg):
        if reg == 0xC0:
            return f32(self.vin)
        if reg == 0xC1:
            return f32(self.vset)
        if reg == 0xC2:
            return f32(self.iset)
        if reg == 0xC3:
            return f32(self.vout) + f32(self.iout) + f32(self.pout)
        if reg == 0xC4:
            return f32(self.temp)
        if 0xC5 <= reg <= 0xD0:
            k = reg - 0xC5
            return f32(self.presets[k // 2][k % 2])
        if 0xD1 <= reg <= 0xD5:
            return f32(self.prot[('ovp', 'ocp', 'opp', 'otp', 'lvp')[reg - 0xD1]])
        if reg == 0xD6:
            return bytes([self.brightness])
        if reg == 0xD7:
            return bytes([self.volume])
        if reg == 0xD8:
            return bytes([1 if self.metering else 0])
        if reg == 0xD9:
            return f32(self.ah)
        if reg == 0xDA:
            return f32(self.wh)
        if reg == 0xDB:
            return bytes([1 if self.output else 0])
        if reg == 0xDC:
            return bytes([self.protection])
        if reg == 0xDD:
            return bytes([self.mode])
        if reg == 0xDE:
            return self.model.encode()
        if reg == 0xDF:
            return self.hw.encode()
        if reg == 0xE0:
            return self.fw.encode()
        if reg == 0xE2:
            return f32(self.vmax)
        if reg == 0xE3:
            return f32(self.imax)
        if reg == 0xFF:
            return self.dump()
        return None

    def apply_set(self, reg, data):
        ig = self.ignore_sets
        if ig is True or (isinstance(ig, (set, frozenset, list, tuple)) and reg in ig):
            return
        fv = struct.unpack('<f', data[:4])[0] if len(data) >= 4 else None
        u8 = data[0] if data else None
        if reg == 0xC1 and fv is not None:
            self.vset = min(max(0.0, fv), self.vmax)
        elif reg == 0xC2 and fv is not None:
            self.iset = min(max(0.0, fv), self.imax)
        elif 0xC5 <= reg <= 0xD0 and fv is not None:
            k = reg - 0xC5
            self.presets[k // 2][k % 2] = fv
        elif 0xD1 <= reg <= 0xD5 and fv is not None:
            self.prot[('ovp', 'ocp', 'opp', 'otp', 'lvp')[reg - 0xD1]] = fv
        elif reg == 0xD6 and u8 is not None:
            self.brightness = u8
        elif reg == 0xD7 and u8 is not None:
            self.volume = u8
        elif reg == 0xD8 and u8 is not None:
            self.metering = u8 == 1
        elif reg == 0xDB and u8 is not None:
            if u8 == 1:
                self.protection = 0
                self.output = True
            else:
                self.output = False
        self.simulate(0.0)
        self.push_changes()

    # ---- physics
    def simulate(self, dt):
        if self.output:
            r = max(self.load, 1e-6)
            if self.vset / r > self.iset:          # current limit reached: CC
                self.mode = 0
                self.iout = self.iset
                self.vout = self.iset * r
            else:
                self.mode = 1
                self.vout = self.vset
                self.iout = self.vset / r
            self.pout = self.vout * self.iout
            if self.metering and dt > 0:
                self.ah += self.iout * dt / 3600.0
                self.wh += self.pout * dt / 3600.0
            trip = 0
            if self.vout > self.prot['ovp']:
                trip = 1
            elif self.iout > self.prot['ocp']:
                trip = 2
            elif self.pout > self.prot['opp']:
                trip = 3
            if trip:
                self.protection = trip
                self.output = False
        if not self.output:
            self.vout = self.iout = self.pout = 0.0
            self.mode = 1

    def push_changes(self):
        if not self.session_open:
            return
        now = (self.output, self.protection, self.mode)
        old = self._reported
        if now[1] != old[1]:
            self.send(0xDC, bytes([self.protection]))
        if now[0] != old[0]:
            self.send(0xDB, bytes([1 if self.output else 0]))
        if now[2] != old[2]:
            self.send(0xDD, bytes([self.mode]))
        self._reported = now

    def tick(self):
        with self.lock:
            t = time.monotonic()
            self.simulate(t - self._last_tick)
            self._last_tick = t
            self.push_changes()
            if self.session_open and t - self._last_push >= PUSH_EVERY:
                self._last_push = t
                for reg in (0xC0, 0xC3, 0xC4, 0xE2, 0xE3):
                    self.send(reg, self.reg_value(reg))
                if self.metering and self.output:
                    self.send(0xD9, f32(self.ah))
                    self.send(0xDA, f32(self.wh))

    # ---- rx
    def feed(self, chunk):
        with self.lock:
            self.buf += chunk
            b = self.buf
            while True:
                i = b.find(bytes([HDR_HOST]))
                if i < 0:
                    b.clear()
                    return
                del b[:i]
                if len(b) < 5 or len(b) < 5 + b[3]:
                    return
                n = b[3]
                cmd, reg, data, c = b[1], b[2], bytes(b[4:4 + n]), b[4 + n]
                if chk(reg, data) != c:
                    self.bad_frames += 1
                    self.log('BAD', bytes(b[:5 + n]))
                    del b[:1]
                    continue
                self.log('RX', bytes(b[:5 + n]))
                del b[:5 + n]
                self.rx_frames.append((cmd, reg, data))
                self.handle(cmd, reg, data)

    def handle(self, cmd, reg, data):
        if cmd == SESSION:
            if data[:1] == b'\x01' and not self.session_open:
                self.session_open = True
                self.sessions_opened += 1
                self._reported = (self.output, self.protection, self.mode)
                self._last_push = time.monotonic()
            elif data[:1] == b'\x00' and self.session_open:
                self.session_open = False
                self.sessions_closed += 1
            return
        if not self.session_open:
            return                    # no session: the supply does not answer
        if cmd == BAUD:
            return
        if cmd == GET:
            v = self.reg_value(reg)
            if v is not None:
                self.send(reg, v)
        elif cmd == SET:
            self.apply_set(reg, data)

    # ---- test helpers (the front panel and the world around the supply)
    def panel_output(self, on):
        """Press the front panel's output key. Refused (False) while a session locks the panel."""
        with self.lock:
            if self.session_open:
                return False
            if on:
                self.protection = 0
            self.output = bool(on)
            self.simulate(0.0)
            return True

    def dial(self, v=None, i=None):
        """Turn the knob (setpoints change on the device itself)."""
        with self.lock:
            if v is not None:
                self.vset = float(v)
            if i is not None:
                self.iset = float(i)
            self.simulate(0.0)

    def set_load(self, ohms):
        with self.lock:
            self.load = float(ohms)

    def set_protection(self, code):
        with self.lock:
            self.protection = int(code)
            if code:
                self.output = False
            self.simulate(0.0)

    def state(self):
        with self.lock:
            return {'vset': self.vset, 'iset': self.iset, 'output': self.output, 'protection': self.protection,
                    'vout': self.vout, 'iout': self.iout, 'mode': self.mode, 'session_open': self.session_open,
                    'prot': dict(self.prot), 'presets': [list(p) for p in self.presets],
                    'brightness': self.brightness, 'volume': self.volume, 'metering': self.metering,
                    'ah': self.ah, 'wh': self.wh}

    # ---- loop
    rx_bytes = 0

    def run(self):
        while self.running:
            try:
                r, _, _ = select.select([self.master], [], [], TICK)
            except (OSError, ValueError):
                break
            if r:
                try:
                    data = os.read(self.master, 4096)
                except OSError:          # EIO while no one has the slave open
                    data = b''
                    time.sleep(TICK)
                if data:
                    self.feed(data)
                    self.rx_bytes += len(data)      # bytes taken in AND acted on (tests wait for this)
            self.tick()

    def stop(self):
        if not self.running:
            return  # the descriptor may already have been reused after an unplug test
        self.running = False
        t = getattr(self, 'thread', None)
        if t is not None and t is not threading.current_thread():
            t.join(2)
        try:
            os.close(self.master)
        except OSError:
            pass


def _open_pty():
    import pty
    import tty
    master, slave = pty.openpty()
    tty.setraw(slave)
    name = os.ttyname(slave)
    os.close(slave)   # only the driver holds the slave end (its held-port guard checks with lsof)
    return master, name


def start_emulator(transcript=None, load_ohms=10.0):
    """Start the emulator in a thread of this process; returns (pty_path, emulator)."""
    master, name = _open_pty()
    emu = Emulator(master, str(transcript) if transcript else None, load_ohms)
    emu.thread = threading.Thread(target=emu.run, name='dps150-emu', daemon=True)
    emu.thread.start()
    return name, emu


def main(argv):
    transcript, load = None, 10.0
    args = list(argv)
    while args:
        a = args.pop(0)
        if a == '--load' and args:
            load = float(args.pop(0))
        else:
            transcript = a
    master, name = _open_pty()
    print(name, flush=True)
    Emulator(master, transcript, load).run()


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        pass
