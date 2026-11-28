"""Copy to each Feather. Fill the GPIO numbers for that board, then set ROLE."""

ROLE = None  # "left" or "primary" (right arm)

# The three ToF sensors point forward. Each dict describes one physical board.
LEFT = {
    "SDA": None, "SCL": None,
    "XSHUT_LEFT": None,                          # optional on a single-sensor bus
    "SPI_SCK": None, "SPI_MOSI": None, "SPI_MISO": None, "ADXL_CS": None,
    "ADXL_INT1": None,                           # only needed for motion wake
    "BTN_RANGE": None, "BTN_QUIET": None,        # active-low, connect to GND
    "BAT_ADC": None,                             # optional divided battery input
}
PRIMARY = {
    "SDA": None, "SCL": None,
    "XSHUT_RIGHT": None, "XSHUT_CENTER": None,   # both required for dual ToF
    "SPI_SCK": None, "SPI_MOSI": None, "SPI_MISO": None, "ADXL_CS": None,
    "ADXL_INT1": None,
    "BTN_RANGE": None, "BTN_QUIET": None,
    "BAT_ADC": None,
}

I2C_ID = 0
SPI_ID = 1
I2C_HZ = 400_000
SAMPLE_MS = 50                      # target 20 Hz
OLED_ADDR = 0x3C
OLED_HEIGHT = 32
LEFT_OLED = False                   # each arm can have its own panel
PRIMARY_OLED = True
HAPTIC_MAX_MV = 2000                # set at or below motor's rated voltage
MOTION_FORWARD_AXIS = 0             # ADXL345: X=0, Y=1, Z=2
MOUNT_PITCH_DEG = 0                 # signed offset for sensor-to-IMU mounting
NEAR_RANGE_MM = 1500
FAR_RANGE_MM = 3000
BAT_DIVIDER = None                  # Vbattery / Vadc, from the actual circuit
WDT_MS = 8000

# Cross-arm link is optional during single-arm bench tests. Set each peer to
# the other board's station MAC, e.g. "aa:bb:cc:dd:ee:ff".
LEFT_PEER_MAC = None
PRIMARY_PEER_MAC = None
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
