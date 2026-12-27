#!/usr/bin/env python3
"""TEST TOOL: a fake FNIRSI 2C23T running OpenScope, on a pseudo-terminal.

Written for Bench Journal's tests. The line formats are the ones Open2C23T Studio's client parses (MIT, see
THIRD_PARTY_NOTICES.md). The reply rules below follow the OpenScope firmware and were learned from reading its
source (GPL): they are facts about the device's behaviour, and none of the firmware's code is here.
  - MODE:<screen> answers $MODE,<X> only when the screen actually changes;
    MODE:<DMM function> switches to DMM and the function; MODE:SETTINGS is accepted silently.
  - GEN:? answers $GEN and $GENMOD; GEN:RUN/STOP/FREQ/WAVE/AMP answer $GEN; GEN:DUTY:<n> answers $GEN + $DUTY;
    GEN:DUTY:? answers $DUTY; GEN:SWEEP / GEN:FM answer $GENMOD (with range checks);
    the output only runs outside DMM mode (gen_running = enabled && mode != DMM).
  - $DMMSTATE carries the REL reference only while REL is on; DMM:HOLD / DMM:REL take an explicit 1 or 0.
  - SCOPE:* commands with argument checks; $SCOPESTATE replies where the device sends them. Timebase and V/div
    change in steps only (SCOPE:TB:+/-, SCOPE:CH<n>:+/-), as the client does it.

Usage (standalone):  python3 -I o2c23t_emu.py [transcript.log]
  The first stdout line is the pty slave path (/dev/ttysNNN). Every received line is appended to the
  transcript. The emulator never opens anything but its own pty.

Importable:  proc, path = start(transcript_path)  ...  stop(proc)
"""
import math
import os
import select
import subprocess
import sys
import time

# The emulator's own ladders of settings, which SCOPE:TB:+/- and SCOPE:CH<n>:+/- step through (1-2-5 steps).
# The driver knows nothing about them: it only reads the labels in $SCOPE.
TBS = ['50N', '100N', '200N', '500N', '1U', '2U', '5U', '10U', '20U', '50U', '100U', '200U', '500U',
       '1M', '2M', '5M', '10M', '20M', '50M', '100M', '200M', '500M', '1S', '2S', '5S', '10S']
VDIVS = ['20M', '50M', '100M', '200M', '500M', '1V', '2V', '5V', '10V']
VDIV_MV = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000]
# function -> (unit, base value)
FUNCS = {'DCV': ('V', 3.3), 'ACV': ('V', 0.707), 'RES': ('OHM', 0.42), 'DIODE': ('V', 0.612), 'CAP': ('UF', 4.7),
         'CONT': ('OHM', 0.3), 'TEMP': ('DEGC', 23.4), 'TEMPF': ('DEGF', 74.1), 'DCA': ('A', 0.152),
         'ACA': ('A', 0.051), 'DCMA': ('MA', 12.7), 'ACMA': ('MA', 3.2)}
FUNC_ALIASES = {'MA': 'DCMA'}
SCREENS = ('DMM', 'SCOPE', 'GEN', 'SETTINGS')


def start(transcript, timeout=5.0):
    """Launch the emulator in its own process; returns (Popen, pty_path)."""
    proc = subprocess.Popen([sys.executable, '-I', os.path.abspath(__file__), str(transcript)],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    r, _, _ = select.select([proc.stdout], [], [], timeout)
    line = proc.stdout.readline().decode().strip() if r else ''
    if not line.startswith('/dev/ttys'):
        proc.kill()
        proc.wait()
        raise RuntimeError(f'emulator did not print a pty path (got {line!r})')
    return proc, line


def stop(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class Emulator:
    def __init__(self, master, log_path):
        self.master = master
        self.log_path = log_path
        # gen: [enabled, freq, wave, amp tenths]; genmod: sweep mode, ms, start, stop, fm mode, fm wave, fm hz
        self.s = {'mode': 'DMM', 'overlay': False, 'gen': [0, 1000, 0, 33], 'duty': 50,
                  'genmod': [0, 1000, 100, 10000, 0, 0, 1], 'keys': [], 'hold': 0, 'rel': 0, 'ref': 0.0,
                  'func': 'DCV', 'last': 3.3,
                  'tb': 13, 'vdiv': [5, 4], 'coup': [1, 1], 'en': [1, 0], 'trig': [0, 1, 0, 128], 'run': 1}
        self.t0 = time.time()
        self.phase = 0.0

    # ---- output
    def send(self, line):
        try:
            _, w, _ = select.select([], [self.master], [], 0)
            if w:
                os.write(self.master, (line + '\r\n').encode())
        except OSError:
            pass

    def gen_running(self):
        return 1 if self.s['gen'][0] and self.s['mode'] != 'DMM' else 0

    def send_gen(self):
        g = self.s['gen']
        self.send('$GEN,%d,%d,%d,%d' % (self.gen_running(), g[1], g[2], g[3]))

    def send_genmod(self):
        self.send('$GENMOD,' + ','.join(str(x) for x in self.s['genmod']))

    def scope_state(self):
        s = self.s
        self.send('$SCOPESTATE,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d' % (
            s['tb'], s['vdiv'][0], s['vdiv'][1], s['coup'][0], s['coup'][1], s['en'][0], s['en'][1],
            s['trig'][0], s['trig'][1], s['trig'][2], s['trig'][3], s['run']))

    @staticmethod
    def ints(arg, n):
        parts = arg.split(',')
        if len(parts) != n or not all(p.isdigit() for p in parts):
            return None
        return [int(p) for p in parts]

    def set_screen(self, m):
        i = SCREENS.index(m)
        s = self.s
        if i == 3:
            s['overlay'] = True
            return
        if s['mode'] != m or s['overlay']:
            s['mode'] = m
            s['overlay'] = False
            self.send(f'$MODE,{m}')

    # ---- input
    def handle(self, cmd):
        with open(self.log_path, 'a') as f:
            f.write(f'{time.strftime("%H:%M:%S")} RX {cmd}\n')
        c = cmd.strip()
        s = self.s
        if c.startswith('GEN:'):
            return self.handle_gen(c)
        if c == 'VER?':
            self.send('$VER,2026.12.10-emu,HW4.0')
        elif c == 'UPD?':
            self.send('$UPD,0,0,0,0')
        elif c.startswith('MODE:'):
            m = c[5:]
            if m in SCREENS:
                self.set_screen(m)
            elif m in FUNCS or m in FUNC_ALIASES or m in ('AUTO', 'LIVE'):
                self.set_screen('DMM')
                f = FUNC_ALIASES.get(m, m)
                if f in FUNCS:
                    s['func'] = f
                s['hold'] = s['rel'] = 0
        elif c == 'DMM:?':
            self.send(f'$DMMSTATE,{s["hold"]},{s["rel"]},' + (f'{s["ref"]:.4f}' if s['rel'] else ''))
        elif c.startswith('DMM:HOLD:') or c.startswith('DMM:REL:'):
            k = 'hold' if c.startswith('DMM:HOLD:') else 'rel'
            a = c.split(':', 2)[2]
            v = {'1': 1, '0': 0}.get(a)   # explicit only, as the client sends it
            if v is not None:
                s[k] = v
                if k == 'rel':
                    s['ref'] = s['last'] if v else 0.0
        elif c.startswith('SCOPE:'):
            self.handle_scope(c[6:])
        elif c.startswith('KEY:'):
            s['keys'].append(c[4:])
        elif c == 'SHOT':
            self.send('$SHOT,ERR,NOFS')  # the emulator has no USB drive

    def handle_gen(self, c):
        s = self.s
        g = s['gen']
        a = c[4:]
        if a == 'RUN':
            g[0] = 1
        elif a == 'STOP':
            g[0] = 0
        elif a == '?':
            self.send_gen()
            self.send_genmod()
            return
        elif a == 'MOD:?':
            self.send_genmod()
            return
        elif a.startswith('SWEEP:'):
            v = self.ints(a[6:], 4)
            if v and v[0] < 3 and 1 <= v[1] <= 9999 and 1 <= v[2] <= 2000000 and 1 <= v[3] <= 2000000:
                s['genmod'][0:4] = v
                self.send_genmod()
            return
        elif a.startswith('FM:'):
            v = self.ints(a[3:], 3)
            if v and v[0] < 2 and v[1] < 3 and 1 <= v[2] <= 10:
                s['genmod'][4:7] = v
                self.send_genmod()
            return
        elif a.startswith('FREQ:'):
            if not a[5:].isdigit():
                return
            g[1] = int(a[5:])
        elif a.startswith('WAVE:'):
            if not a[5:].isdigit() or int(a[5:]) >= 256:
                return
            if int(a[5:]) < 16:
                g[2] = int(a[5:])
        elif a.startswith('AMP:'):
            if not a[4:].isdigit() or int(a[4:]) >= 256:
                return
            g[3] = int(a[4:])
        elif a.startswith('DUTY:'):
            v = a[5:]
            if v == '?':
                self.send(f'$DUTY,{s["duty"]}')
            elif v.isdigit() and int(v) <= 255:
                s['duty'] = int(v)
                self.send_gen()
                self.send(f'$DUTY,{s["duty"]}')
            return
        else:
            return
        self.send_gen()

    def handle_scope(self, a):
        s = self.s
        if a == 'STATE?':
            self.scope_state()
        elif a == 'HOLD':
            s['run'] = 0
            self.scope_state()
        elif a == 'RUN':
            s['run'] = 1
        elif a == 'STOP':
            s['run'] = 0
        elif a == 'AUTO':
            s['tb'], s['vdiv'][0], s['trig'][3] = 13, 5, 128
        elif a == 'FREQ?':
            self.send('$FREQ,1.000kHz,' + ('1.000kHz' if s['en'][1] else '----'))
        elif a.startswith('TB:'):
            x = a[3:]
            if x == '+':
                s['tb'] = min(len(TBS) - 1, s['tb'] + 1)
            elif x == '-':
                s['tb'] = max(0, s['tb'] - 1)
        elif a[:4] in ('CH1:', 'CH2:') and a[4:] in ('+', '-'):
            k = int(a[2]) - 1
            s['vdiv'][k] = max(0, min(len(VDIVS) - 1, s['vdiv'][k] + (1 if a[4] == '+' else -1)))
        elif a.startswith('COUP:'):
            v = self.ints(a[5:], 2)
            if v and v[0] in (1, 2) and v[1] in (0, 1):
                s['coup'][v[0] - 1] = v[1]
        elif a.startswith('CH:'):
            v = self.ints(a[3:], 2)
            if v and v[0] in (1, 2) and v[1] in (0, 1):
                s['en'][v[0] - 1] = v[1]
        elif a.startswith('TRIG:'):
            v = self.ints(a[5:], 4)
            if v and v[0] <= 3 and v[1] in (1, 2) and v[2] in (0, 1) and v[3] <= 255:
                s['trig'] = v

    # ---- streaming (about 5 Hz, as the device does)
    def stream(self):
        s = self.s
        t = time.time() - self.t0
        if s['mode'] == 'DMM' and not s['overlay']:
            unit, base = FUNCS[s['func']]
            if not s['hold']:
                s['last'] = base * (1 + 0.003 * math.sin(t))
            val = s['last'] - (s['ref'] if s['rel'] else 0.0)
            self.send('$DMM,%s,%.4f,%s,%s' % (s['func'], val, unit, 'HOLD' if s['hold'] else 'OK'))
        elif s['mode'] == 'SCOPE' and not s['overlay']:
            if s['run']:
                self.phase = t
            self.send('$SCOPE,%s,%s,%s,1000,2000,%d,%d,%d,%d,%d' % (
                TBS[s['tb']], VDIVS[s['vdiv'][0]], VDIVS[s['vdiv'][1]], 1000 if s['en'][1] else 0,
                1000 if s['en'][1] else 0, s['run'], s['en'][0], s['en'][1]))
            # The source stays at 1 kHz when time/div changes. Match the device's
            # 12-division span, including both endpoints of its 300-sample frame.
            tb = TBS[s['tb']]
            dt = 12 * int(tb[:-1]) * {'N': 1e-9, 'U': 1e-6, 'M': 1e-3, 'S': 1}[tb[-1]] / 299
            for ch, amp_mv, square in ((1, 1000, False), (2, 500, True)):
                if not s['en'][ch - 1]:
                    continue
                per_mv = 20000 / 754 / VDIV_MV[s['vdiv'][ch - 1]]  # counts per mV
                pts = []
                for i in range(300):
                    x = math.sin(2 * math.pi * 1000 * i * dt + self.phase)
                    if square:
                        x = 1.0 if x >= 0 else -1.0
                    pts.append(max(0, min(255, int(128 + amp_mv * x * per_mv))))
                self.send('$WAVE,%d,' % ch + ''.join('%02X' % p for p in pts))


def main():
    import pty
    import tty
    log_path = sys.argv[1] if len(sys.argv) > 1 else 'o2c23t_emu_rx.log'
    master, slave = pty.openpty()
    tty.setraw(slave)
    name = os.ttyname(slave)
    os.close(slave)  # only the driver holds the slave end (its held-port guard checks with lsof)
    print(name, flush=True)
    emu = Emulator(master, log_path)
    buf = b''
    last_stream = 0.0
    while True:
        r, _, _ = select.select([master], [], [], 0.02)
        if r:
            try:
                data = os.read(master, 4096)
            except OSError:  # EIO while no one has the slave open
                data = b''
                time.sleep(0.05)
            buf += data
            while b'\n' in buf or b'\r' in buf:
                i = min(x for x in (buf.find(b'\n'), buf.find(b'\r')) if x >= 0)
                line, buf = buf[:i], buf[i + 1:]
                line = line.decode(errors='replace').strip()
                if line:
                    emu.handle(line)
        now = time.time()
        if now - last_stream >= 0.2:
            last_stream = now
            emu.stream()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
