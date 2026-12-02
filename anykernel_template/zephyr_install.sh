
# 'zephyr' info command: drop the script into ksud's PATH dir (/data/adb/ksu/bin) so `su -c zephyr` works.
# Never aborts the flash: if /data is not reachable (e.g. recovery without decrypt) it is simply skipped.
if [ -f "$home/zephyr" ] && [ -d /data/adb/ksu ]; then
    mkdir -p /data/adb/ksu/bin 2>/dev/null
    if cp -f "$home/zephyr" /data/adb/ksu/bin/zephyr 2>/dev/null && chmod 755 /data/adb/ksu/bin/zephyr 2>/dev/null; then
        ui_print "  -> Perintah 'zephyr' terpasang, ketik: su -c zephyr"
    else
        ui_print "  -> Perintah 'zephyr' gagal dipasang (dilewat)"
    fi
else
    ui_print "  -> Perintah 'zephyr' dilewat (/data/adb/ksu tidak ada)"
fi
ui_print " "
