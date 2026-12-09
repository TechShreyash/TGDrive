#!/usr/bin/env bash
# Read NUL-delimited changed paths and emit focused pytest targets.
while IFS= read -r -d '' path; do
    case "$path" in
        tests/browser/test_*.py)
            if [[ -f "$path" ]]; then
                printf '%s\0' "$path"
            fi ;;
        website/src/features/files/*)
            printf '%s\0' tests/browser/test_browser_{file_views,marked}.py ;;
        website/src/features/shares/*|tgdrive/web/share_links.py)
            printf '%s\0' tests/browser/test_browser_{share_links,embeds}.py ;;
        website/src/features/previews/pdf/*|tgdrive/web/pdf_progress.py)
            printf '%s\0' tests/browser/test_browser_pdf_{ranges,resume}.py ;;
        website/src/features/previews/*|tgdrive/web/video_progress.py|tgdrive/media/*)
            printf '%s\0' tests/browser/test_browser_{player_controls,player_resume,pdf_ranges}.py ;;
        website/src/features/transfers/*|tgdrive/transfers/*)
            printf '%s\0' tests/browser/test_browser_{upload_pipeline,transfer_recovery}.py ;;
        website/src/features/backup/*|tgdrive/recovery/*|tgdrive/replication/*)
            printf '%s\0' tests/browser/test_browser_channel_backup.py ;;
        website/src/features/logs/*|tgdrive/observability/*log*.py)
            printf '%s\0' tests/browser/test_browser_owner_logs.py ;;
        website/src/features/performance/*|tgdrive/observability/*)
            printf '%s\0' tests/browser/test_browser_performance_ui.py ;;
    esac
done
