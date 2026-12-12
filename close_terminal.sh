#!/bin/bash
# Sourced at the end of the start/stop/status scripts. Two helpers for the kitty window they ran in:
#   close_terminal_window   close the window after a short countdown (start/stop scripts)
#   hold_terminal_window    keep the window until you press Enter (status script)
#
# Safe by design: it does nothing unless stdout is a terminal AND the window was opened by
# kitty itself (so tmux, other terminals and runs from other tools are left alone).
#   KEEP_OPEN=1 ./start.sh     keeps the window open
#   Ctrl+C during the countdown        keeps it open too
#   Set CT_FAILED=1 before calling it  waits for Enter instead of closing (so errors stay readable)

close_terminal_window() {
    [ -n "$KEEP_OPEN" ] && return 0
    [ -t 1 ] || return 0

    local parent
    CT_SID=$(ps -o sid= -p $$ 2>/dev/null | tr -d ' ')
    [ -n "$CT_SID" ] || return 0
    parent=$(ps -o ppid= -p "$CT_SID" 2>/dev/null | tr -d ' ')
    [ "$(ps -o comm= -p "$parent" 2>/dev/null)" = "kitty" ] || return 0

    if [ -n "$CT_FAILED" ]; then
        # Something went wrong: do not hide the error behind a closing window.
        echo
        read -r -p "  Something failed (see above). Press Enter to close this window... " _
    else
        # Ctrl+C: leave the window open. If this script *is* the window's process, hand over a shell.
        trap '_ct_keep_open' INT
        echo
        local i
        for i in 3 2 1; do
            printf "\r  Closing this window in %s...  (Ctrl+C to keep it open)  " "$i"
            sleep 1
        done
        echo
        trap - INT
    fi

    if [ "$CT_SID" = "$$" ]; then
        exit 0                      # we are the window's own process: exiting closes it
    fi
    kill -HUP "$CT_SID"             # the shell that holds this window: it exits, kitty closes the window
    sleep 1
}

_ct_keep_open() {
    trap - INT
    echo
    echo "  Window kept open."
    if [ "$CT_SID" = "$$" ]; then
        exec "${SHELL:-/bin/bash}"
    fi
    exit 0
}

# For scripts whose output you want to read (status). A kitty window that was opened just for the
# script closes the instant the script ends, so wait for Enter. If a shell holds the window
# (script typed at a prompt) the window stays open anyway, so do nothing.
hold_terminal_window() {
    [ -t 1 ] || return 0
    local sid parent
    sid=$(ps -o sid= -p $$ 2>/dev/null | tr -d ' ')
    [ -n "$sid" ] || return 0
    parent=$(ps -o ppid= -p "$sid" 2>/dev/null | tr -d ' ')
    [ "$(ps -o comm= -p "$parent" 2>/dev/null)" = "kitty" ] || return 0
    # the window closes with its first process: that is this script, or a `bash -c '...'` wrapper around it
    if [ "$sid" = "$$" ] || ps -o args= -p "$sid" 2>/dev/null | grep -q -E '(^| )-c( |$)'; then
        echo
        read -r -p "  Press Enter to close this window... " _
    fi
}
