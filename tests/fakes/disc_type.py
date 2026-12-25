# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic `index.bdmv` files."""

# The layout is in `disc_badger.disc.disc_type`. Values are restated here on
# purpose, rather than imported, so a wrong one in the module is caught.

# The `index.bdmv` of a Blu-ray and of a UHD: its header, then zeros, so the
# file runs past the header as a real one does.
BLU_RAY_INDEX = b"INDX0200" + bytes(32)
UHD_INDEX = b"INDX0300" + bytes(32)
