#!/bin/bash
set -e

exec /opt/venv/bin/python -m position_guard.onchain watch \
  --address 0xCE6d09bAA855f686bf3311f1BE7878c5DDcfD1A2 \
  --notify 0x47101e135E11ad215DfA97D8499d892DF7500761@ethereum=319822187 \
  --notify 0x885Cb11A968288e658679507d71d56236ff60E54=1818053469 \
  --chain polygon \
  --interval 120 \
  --telegram \
  --no-copy
