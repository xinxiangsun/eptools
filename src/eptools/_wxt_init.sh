#!/bin/bash

export HEADAS=/mnt/soft/epwxtdas/x86_64-pc-linux-gnu-libc2.17
. "${HEADAS}/headas-init.sh"
export CALDB=/mnt/wxt_fm_caldb/caldb
export CALDBCONFIG=/mnt/wxt_fm_caldb/caldb/software/tools/caldb.config
export CALDBALIAS=/mnt/wxt_fm_caldb/caldb/software/tools/alias_config.fits
export XSELECT_MDB="${HEADAS}/bin/xselect.mdb"
