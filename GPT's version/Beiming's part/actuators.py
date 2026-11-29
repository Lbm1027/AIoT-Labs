"""On-board ERM haptic driver, activity sensor and SSD1306 status panel."""

from struct import unpack
import time

try:
    from time import ticks_diff, sleep_ms
except ImportError:  # CPython bus simulations use ordinary monotonic milliseconds.
    def ticks_diff(new, old):
        return new - old

    def sleep_ms(ms):
        time.sleep(ms / 1000)


# One cycle consists of alternating ON and OFF intervals, in milliseconds.
_PULSES = {
    'slow': (150, 850),
    'medium': (120, 280),
    'fast': (80, 70),
    'fault': (120, 120, 120, 120, 120, 1400),
    'dropoff': (400, 130, 180, 130, 400, 360),
}


class Haptics:
    """DRV2605L at its fixed 7-bit address, driving an ERM motor in open loop.

    Set HAPTIC_MAX_MV at or below the motor's continuous voltage rating.
    A finite ROM waveform stops in hardware if the ESP32 stops ticking.
    """

    ADDR = 0x5A
    STATUS = 0x00
    MODE = 0x01
    GO = 0x0C
    OD_CLAMP = 0x17

    def __init__(self, i2c, config):
        self.i2c = i2c
        limit_mv = config.get('HAPTIC_MAX_MV', 2000)
        if not 100 <= limit_mv <= 5200:
            raise ValueError('HAPTIC_MAX_MV must be 100..5200 and within motor rating')
        # TI equation 6, open-loop ERM full-scale average voltage = code * 21.59 mV.
        self.full_scale = int(limit_mv * 100 // 2159)
        self.clamp = None
        self._once_keys = {}
        self._pattern = 'off'
        self._episode = None
        self._phase = 0
        self._previous_ms = None
        self._started_ms = None
        status = self._read(self.STATUS)
        if status >> 5 != 7:
            raise OSError('DRV2605L device ID mismatch (status 0x%02x)' % status)
        self._write(self.MODE, 0)  # Leave standby and select internal trigger.
        sleep_ms(1)
        self.off()
        self._write(0x1A, self._read(0x1A) & 0x7F)  # Select ERM.
        self._write(0x1D, (self._read(0x1D) | 0x20) & ~0x10)  # Open loop, supply comp.
        self._set_clamp(self.full_scale)
        self._write(0x03, 1)  # ERM library A.
        self._write(0x04, 15)  # 750 ms alert, a bounded buzz (TI effect 15).
        self._write(0x05, 0)   # End sequence after this effect.

    def _read(self, reg):
        return self.i2c.readfrom_mem(self.ADDR, reg, 1)[0]

    def _write(self, reg, value):
        self.i2c.writeto_mem(self.ADDR, reg, bytes((value,)))

    def _set_clamp(self, value):
        if value != self.clamp:
            self._write(self.OD_CLAMP, value)
            self.clamp = value

    def _stop(self):
        self._write(self.GO, 0)
        self._started_ms = None

    def off(self):
        self._stop()
        self._pattern = 'off'
        self._previous_ms = None

    def standby(self):
        """Call immediately before deep sleep; construct a new driver on wake."""
        self.off()
        self._write(self.MODE, 0x40)

    def _drive(self, wanted, now):
        if not wanted:
            if self._started_ms is not None:
                self._stop()
            return
        if self._started_ms is not None:
            # Read GO near the end of the autonomous 750 ms effect. Retrigger an
            # ongoing approach on the next service tick after playback completes.
            if ticks_diff(now, self._started_ms) < 680 or self._read(self.GO) & 1:
                return
        status = self._read(self.STATUS)
        if status & 0x03:
            self.off()
            raise OSError('DRV2605L over-temperature/overcurrent (0x%02x)' % status)
        self._write(self.GO, 1)
        self._started_ms = now

    def tick(self, pattern, episode, now, quiet=False):
        """Call from normal code each service tick. No sleeps in this method.

        For 'once', pass a stable '<L/C/R>:<encounter>' key until the object
        clears. A stronger interrupting warning does not replay the same buzz.
        Quiet reduces the clamp for routine cues; urgent cues retain full strength.
        """
        if pattern not in _PULSES and pattern not in ('off', 'once', 'continuous'):
            self.off()
            raise ValueError('Unknown haptic pattern %r' % pattern)
        if pattern == 'once' and episode is None:
            self.off()
            raise ValueError('Static buzz requires an encounter key')

        changed = pattern != self._pattern or (pattern == 'once' and episode != self._episode)
        if changed:
            self._phase = 0
            if self._started_ms is not None:
                self._stop()
            if pattern == 'once':
                # One entry per direction also distinguishes interrupted hazards.
                zone = str(episode).split(':', 1)[0]
                if zone not in ('L', 'C', 'R'):
                    zone = '*'
                if self._once_keys.get(zone) == episode:
                    self._phase = 180
                self._once_keys[zone] = episode
        elif self._previous_ms is not None and pattern != 'off':
            elapsed = max(0, ticks_diff(now, self._previous_ms))
            if pattern == 'once':
                self._phase = min(180, self._phase + elapsed)
            elif pattern in _PULSES:
                self._phase = (self._phase + elapsed) % sum(_PULSES[pattern])
        self._pattern, self._episode = pattern, episode
        self._previous_ms = now

        if pattern == 'off':
            return
        routine = pattern in ('once', 'slow', 'medium', 'fast')
        self._set_clamp(self.full_scale * 4 // 5 if quiet and routine else self.full_scale)
        if pattern in _PULSES:
            phase = self._phase
            for index, duration in enumerate(_PULSES[pattern]):
                if phase < duration:
                    self._drive(index % 2 == 0, now)
                    return
                phase -= duration
        else:
            self._drive(pattern == 'continuous' or self._phase < 180, now)


class Motion:
    """ADXL345, four-wire SPI mode 3, MSB first, SCK at most 5 MHz."""

    def __init__(self, spi, cs_pin):
        self.spi, self.cs = spi, cs_pin
        self.cs.value(1)
        if self._read(0x00, 1)[0] != 0xE5:
            raise OSError('ADXL345 ID mismatch; expected 0xE5')
        self._write(0x2D, 0)      # Standby while configuring.
        self.disarm_wake()
        self._write(0x2C, 0x0A)   # 100 Hz output data rate.
        self._write(0x31, 0x0B)   # +/-16 g, full resolution, active-high INT.
        self._write(0x38, 0)      # FIFO bypass: read latest sample.
        self._write(0x2D, 0x08)   # Measurement mode.

    def _read(self, reg, count):
        cmd = reg | 0x80 | (0x40 if count > 1 else 0)
        self.cs.value(0)
        try:
            self.spi.write(bytes((cmd,)))
            return self.spi.read(count)
        finally:
            self.cs.value(1)

    def _write(self, reg, value):
        self.cs.value(0)
        try:
            self.spi.write(bytes((reg, value)))
        finally:
            self.cs.value(1)

    def read_g(self):
        raw = self._read(0x32, 6)
        # SPI has no NACK. Check the device ID for a floating/stuck MISO pattern;
        # an actual zero-g sample still passes if a live device returned it.
        if raw in (b'\x00' * 6, b'\xff' * 6) and self._read(0x00, 1)[0] != 0xE5:
            raise OSError('ADXL345 no longer answers on SPI')
        x, y, z = unpack('<hhh', raw)
        return x / 256.0, y / 256.0, z / 256.0

    def disarm_wake(self):
        self._write(0x2E, 0)     # Mask interrupts before clearing stale activity.
        self._read(0x30, 1)

    def arm_wake(self, threshold_g=0.25):
        """Latch active-high INT1 on motion. Keep ADXL345 powered during sleep."""
        if not 0.0625 <= threshold_g <= 15.9375:
            raise ValueError('ADXL345 activity threshold must fit 1..255 steps of 0.0625 g')
        self._write(0x2E, 0)
        self._write(0x24, int(threshold_g * 16 + 0.5))
        self._write(0x27, 0xF0)   # AC-coupled activity on all three axes.
        self._write(0x2F, 0)      # Route activity to INT1.
        self._read(0x30, 1)       # Clear latch BEFORE enabling the wake source.
        self._write(0x2E, 0x10)


class Panel:
    """SSD1306 128x32/64, onboard charge pump, built-in 8x8 framebuf font."""

    def __init__(self, i2c, config):
        import framebuf

        self.i2c = i2c
        self.addr = config.get('OLED_ADDR', 0x3C)
        self.height = config.get('OLED_HEIGHT', 32)
        if self.height not in (32, 64):
            raise ValueError('Expected OLED_HEIGHT of 32 or 64')
        self.pages = self.height // 8
        self.packet = bytearray(1 + 128 * self.pages)
        self.packet[0] = 0x40  # Following bytes are display RAM.
        self.frame = framebuf.FrameBuffer(memoryview(self.packet)[1:], 128,
                                         self.height, framebuf.MONO_VLSB)
        self.window = bytes((0x00, 0x21, 0, 127, 0x22, 0, self.pages - 1))
        com_pins = 0x02 if self.height == 32 else 0x12
        self._commands(0xAE, 0xD5, 0x80, 0xA8, self.height - 1, 0xD3, 0,
                       0x40, 0x8D, 0x14, 0x20, 0, 0xA1, 0xC8, 0xDA, com_pins,
                       0x81, 0x7F, 0xD9, 0xF1, 0xDB, 0x20, 0xA4, 0xA6)
        self._last_lines = None
        self.show(())
        self.on()

    def _commands(self, *data):
        self.i2c.writeto(self.addr, bytes((0,) + data))

    def off(self):
        self._commands(0xAE)

    def on(self):
        self._commands(0xAF)

    def show(self, lines):
        # 128 px / 8 px = 16 ASCII characters per line.
        lines = tuple(str(line)[:16] for line in lines[:self.pages])
        if self._last_lines == lines:
            return
        self.frame.fill(0)
        for index, line in enumerate(lines):
            self.frame.text(line, 0, index * 8, 1)
        self.i2c.writeto(self.addr, self.window)
        self.i2c.writeto(self.addr, self.packet)
        self._last_lines = lines
