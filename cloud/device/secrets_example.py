# Copy this file to secrets.py on the board (and on your laptop for the tools) and fill it in.
# secrets.py is git-ignored. Never commit real values.
WIFI_SSID = "Columbia University"
WIFI_PASSWORD = ""                       # open network at Columbia; fill in for home Wi-Fi
SERVER_URL = "http://YOUR_VM_IP:5000"    # the Flask server (plain http, see http_transport.py)
API_KEY = ""                    # must equal the server's API_KEY
COMMAND_TOKEN = "change-me-too"          # shared secret for the on-device command server
DEVICE_ID = "right-arm"                  # letters, digits, - and _ only
