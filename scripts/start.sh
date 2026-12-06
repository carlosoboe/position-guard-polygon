
#!/bin/bash
set -e

exec /opt/venv/bin/python -m position_guard.onchain watch \
  --address "$POSITION_GUARD_ADDRESS" \
  --chain polygon \
  --interval 120 \
  --telegram \
  --no-copy
