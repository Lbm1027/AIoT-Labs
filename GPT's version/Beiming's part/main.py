import part_a
from board_config import ROLE

if ROLE == "primary":
    try:
        import wristband_secrets
        from integrated_device import run_primary
    except ImportError as exc:
        print("Starting local warnings:", exc)
        part_a.start()
    else:
        run_primary(wristband_secrets)
else:
    part_a.start()
