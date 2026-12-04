# Slot fallback (193): runs BEFORE ak3-core. It only acts when the normal detection that
# ak3-core does itself (getprop + /proc/cmdline) finds no slot; then it tries /proc/bootconfig
# and bootctl. If the normal detection works, nothing here changes anything.
if [ ! -d /postinstall/tmp ]; then
    _zs=$(getprop ro.boot.slot_suffix 2>/dev/null)
    [ -n "$_zs" ] || _zs=$(grep -o 'androidboot.slot_suffix=[^ ]*' /proc/cmdline 2>/dev/null | cut -d= -f2)
    [ -n "$_zs" ] || _zs=$(getprop ro.boot.slot 2>/dev/null)
    [ -n "$_zs" ] || _zs=$(grep -o 'androidboot.slot=[^ ]*' /proc/cmdline 2>/dev/null | cut -d= -f2)
    if [ -z "$_zs" ] || [ "$_zs" = "normal" ]; then
        _zf=""
        if [ -r /proc/bootconfig ]; then
            _zf=$(grep -o 'androidboot.slot_suffix = "[^"]*"' /proc/bootconfig 2>/dev/null | cut -d'"' -f2)
            if [ -z "$_zf" ]; then
                _zf=$(grep -o 'androidboot.slot = "[^"]*"' /proc/bootconfig 2>/dev/null | cut -d'"' -f2)
                [ -n "$_zf" ] && _zf="_$_zf"
            fi
        fi
        if [ -z "$_zf" ] && command -v bootctl >/dev/null 2>&1; then
            case "$(bootctl get-current-slot 2>/dev/null)" in
                0) _zf=_a ;;
                1) _zf=_b ;;
            esac
        fi
        case "$_zf" in
            _a|_b)
                if [ -e "/dev/block/by-name/boot$_zf" ] || [ -e "/dev/block/bootdevice/by-name/boot$_zf" ]; then
                    BLOCK="boot$_zf"; block="boot$_zf"
                    IS_SLOT_DEVICE=0; is_slot_device=0
                fi
                ;;
        esac
    fi
    unset _zs _zf
fi

