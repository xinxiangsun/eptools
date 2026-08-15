#!/bin/bash

# Shared WXTDAS environment for epserver. This is intentionally independent
# of any user's shell aliases or home-directory startup files.
export HEADAS=/mnt/soft/epwxtdas/x86_64-pc-linux-gnu-libc2.17
. "${HEADAS}/headas-init.sh"
export CALDB=/mnt/wxt_fm_caldb/caldb
export CALDBCONFIG=/mnt/wxt_fm_caldb/caldb/software/tools/caldb.config
export CALDBALIAS=/mnt/wxt_fm_caldb/caldb/software/tools/alias_config.fits
