#!/bin/sh
# Example on_finish_command: append the outcome of every scheduled run to a log file.
# RUN_DIR is the run directory, RUN_STATUS one of: sent, done, no-link, record-failed, process-failed.
echo "$(date -Is) $RUN_STATUS $RUN_DIR" >> "${MEET_MINUTES_LOG:-meet-minutes.log}"
