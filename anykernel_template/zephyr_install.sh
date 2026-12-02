
# 'zephyr' info command: drop the script into ksud's PATH dir (/data/adb/ksu/bin) so `su -c zephyr` works.
# Never aborts the flash: if the script or /data is not reachable it is simply skipped.
# AnyKernel3 extracts the zip to $AKHOME (this core has no $home variable).
ZEPHYR_SRC=""
for zdir in "$AKHOME" "$home" "."; do
    [ -n "$zdir" ] && [ -f "$zdir/zephyr" ] && { ZEPHYR_SRC="$zdir/zephyr"; break; }
done
if [ -z "$ZEPHYR_SRC" ]; then
    ui_print "  -> Perintah 'zephyr' dilewat (file zephyr tidak ada di zip)"
elif [ ! -d /data/adb/ksu ]; then
    ui_print "  -> Perintah 'zephyr' dilewat (/data/adb/ksu tidak ada)"
else
    mkdir -p /data/adb/ksu/bin 2>/dev/null
    if cp -f "$ZEPHYR_SRC" /data/adb/ksu/bin/zephyr 2>/dev/null && chmod 755 /data/adb/ksu/bin/zephyr 2>/dev/null; then
        ui_print "  -> Perintah 'zephyr' terpasang, ketik: su -c zephyr"
    else
        ui_print "  -> Perintah 'zephyr' gagal dipasang (dilewat)"
    fi
fi
ui_print " "
