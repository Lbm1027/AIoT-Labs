"""Copy to each Feather. Fill the GPIO numbers for that board, then set ROLE."""

ROLE = None  # SET BEFORE EACH UPLOAD: "left" for the left board, "primary" for the right board

# The three ToF sensors point forward. Each dict describes one physical board.
LEFT = {
    "SDA": 22, "SCL": 14,                        # Feather labels SDA / SCL
    "XSHUT_LEFT": None,                          # single sensor on this board: not wired
    "SPI_SCK": None, "SPI_MOSI": None, "SPI_MISO": None, "ADXL_CS": None,   # no accelerometer on the left arm
    "ADXL_INT1": None,
    "BTN_RANGE": None, "BTN_QUIET": None,        # no buttons built (change range/quiet from the dashboard)
    "BAT_ADC": 35,                               # Feather's built-in battery monitor (reads Vbat / 2)
}
PRIMARY = {
    "SDA": 22, "SCL": 14,                        # Feather labels SDA / SCL
    "XSHUT_RIGHT": 32, "XSHUT_CENTER": 33,       # Feather labels 32 and 33
    "SPI_SCK": 5, "SPI_MOSI": 19, "SPI_MISO": 21,   # Feather labels SCK, MO, MI
    "ADXL_CS": 4,                                # Feather label A5 (GPIO4)
    "ADXL_INT1": 27,                             # Feather label 27 (RTC pin, for motion wake)
    "BTN_RANGE": None, "BTN_QUIET": None,        # no buttons built
    "BAT_ADC": 35,                               # Feather's built-in battery monitor (reads Vbat / 2)
}

I2C_ID = 0
SPI_ID = 1
I2C_HZ = 100_000
SAMPLE_MS = 50                      # target 20 Hz
OLED_ADDR = 0x3C                    # oled not built
OLED_HEIGHT = 32                    # oled not built
LEFT_OLED = False                   # oled not built
PRIMARY_OLED = False                # oled not built
HAPTIC_MAX_MV = 2000                # set at or below motor's rated voltage
MOTION_FORWARD_AXIS = 0             # ADXL345: X=0, Y=1, Z=2
MOUNT_PITCH_DEG = 0                 # signed offset for sensor-to-IMU mounting
NEAR_RANGE_MM = 1500
FAR_RANGE_MM = 1500
BAT_DIVIDER = 2                     # Feather's on-board divider: Vbattery / Vadc = 2
WDT_MS = 8000

# Cross-arm link is optional during single-arm bench tests. Set each peer to
# the other board's station MAC, e.g. "aa:bb:cc:dd:ee:ff".
LEFT_PEER_MAC = "8c:94:df:34:e9:08"
PRIMARY_PEER_MAC = "8c:94:df:2e:e3:0c"
ESPNOW_CHANNEL = 1                  # both arms and primary's Wi-Fi AP must match

# Enable individually after testing the ADXL INT1 wire on the corresponding
# board. A board without its own accelerometer cannot use motion wake.
LEFT_MOTION_SLEEP = False
PRIMARY_MOTION_SLEEP = False
IDLE_SLEEP_MS = 120_000


def engine_options():
    if MOTION_FORWARD_AXIS not in (0, 1, 2):
        raise ValueError("MOTION_FORWARD_AXIS must be 0, 1 or 2")
    return {"motion_axis": MOTION_FORWARD_AXIS, "mount_pitch_deg": MOUNT_PITCH_DEG}
