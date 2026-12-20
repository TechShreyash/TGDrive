#!/usr/bin/env bash
# Read NUL-delimited changed paths and emit focused pytest targets.
while IFS= read -r -d '' path; do
    case "$path" in
        website/src/app/App.tsx)
            printf '%s\0' tests/browser/test_browser_progressive_startup.py ;;
        website/src/app/location.ts)
            printf '%s\0' tests/browser/test_browser_{navigation_requests,progressive_startup}.py ;;
        tests/browser/test_*.py)
            if [[ -f "$path" ]]; then
                printf '%s\0' "$path"
            fi ;;
        website/src/features/settings/BotModeSettings*|tgdrive/settings/bot_settings.py|tgdrive/telegram/bot_*.py)
            printf '%s\0' tests/browser/test_browser_bot_settings.py ;;
        website/src/features/settings/*|tgdrive/settings/managed_settings.py|\
        tgdrive/settings/management*.py|tgdrive/settings/premium_login*.py)
            printf '%s\0' tests/browser/test_settings_feedback.py ;;
        website/src/features/files/ArchiveDialog*|website/src/features/files/archiveApi*|\
        tgdrive/web/archive_api.py|tgdrive/transfers/archive*.py)
            printf '%s\0' tests/browser/test_browser_archives.py ;;&
        website/src/features/transfers/TorrentFilePicker*|tgdrive/transfers/torrent*.py)
            printf '%s\0' tests/browser/test_browser_torrent_import.py ;;&
        website/src/features/files/*)
            printf '%s\0' tests/browser/test_browser_{file_views,marked}.py ;;
        website/src/features/shares/*|tgdrive/web/share_links.py)
            printf '%s\0' tests/browser/test_browser_{share_links,embeds}.py ;;
        website/src/features/previews/archives/*|tgdrive/media/archive_preview*.py)
            printf '%s\0' tests/browser/test_browser_zip_preview.py ;;
        website/src/features/previews/MarkdownPreview*)
            printf '%s\0' tests/browser/test_browser_document_previews.py ;;
        website/src/features/previews/pdf/*|website/scripts/patch-pdf-worker.js|website/scripts/pdfjs-assets.ts)
            printf '%s\0' tests/browser/test_browser_pdf_{features,ranges,resume}.py ;;
        website/src/features/previews/video/*|website/src/features/previews/Preview.*|website/scripts/movi-*|website/scripts/patch-movi-player.js)
            printf '%s\0' tests/browser/test_browser_player_{controls,gestures,mobile,resume,settings}.py ;;&
        website/src/features/previews/Preview.*)
            printf '%s\0' tests/browser/test_browser_{document_previews,preview_controls,zip_preview}.py ;;&
        tgdrive/media/*thumbnail*.py|tgdrive/web/thumbnail_api.py|website/src/features/performance/ThumbnailSettings*)
            printf '%s\0' tests/browser/test_browser_thumbnail_rebuild.py ;;&
        tgdrive/media/preloading.py|website/src/features/performance/Preloads*)
            printf '%s\0' tests/browser/test_browser_preloads.py ;;&
        tgdrive/web/reader_progress.py|tgdrive/storage/reader_progress.py|\
        website/src/features/previews/ReaderProgress*|\
        website/src/features/previews/*ProgressBackend*|website/src/features/previews/progressSchema*)
            printf '%s\0' tests/browser/test_browser_{player_resume,pdf_resume}.py ;;&
        website/src/features/previews/*|tgdrive/media/*|tgdrive/web/media_streaming.py|tgdrive/web/file_requests.py)
            printf '%s\0' tests/browser/test_browser_{player_controls,player_resume,pdf_ranges}.py ;;
        website/src/features/transfers/TransferHistory*|website/src/features/transfers/transferHistory*|tgdrive/transfers/task_history*.py|tgdrive/transfers/history_store.py)
            printf '%s\0' tests/browser/test_browser_transfer_pagination.py ;;&
        website/src/features/transfers/*|tgdrive/transfers/*)
            printf '%s\0' tests/browser/test_browser_{upload_pipeline,transfer_recovery}.py ;;
        website/src/features/backup/*|tgdrive/recovery/*|tgdrive/replication/*)
            printf '%s\0' tests/browser/test_browser_channel_backup.py ;;
        website/src/shared/usePolledResource.ts)
            printf '%s\0' tests/browser/test_browser_{performance_ui,preloads,owner_logs}.py ;;
        website/src/shared/useFreshnessClock.ts)
            printf '%s\0' tests/browser/test_browser_performance_ui.py ;;
        website/src/features/logs/*|tgdrive/observability/*log*.py)
            printf '%s\0' tests/browser/test_browser_owner_logs.py ;;
        website/src/features/performance/PerformancePanel*|website/src/features/performance/PerformanceOverviewTab*|website/src/features/performance/MetricChart*|tgdrive/observability/performance_api.py|tgdrive/observability/resource_metrics.py)
            printf '%s\0' tests/browser/test_browser_history_ui.py ;;&
        website/src/features/performance/PerformanceSettings*|tgdrive/settings/performance_preferences.py)
            printf '%s\0' tests/browser/test_browser_cache_controls.py ;;&
        website/src/features/performance/*|tgdrive/observability/*)
            printf '%s\0' tests/browser/test_browser_performance_ui.py ;;
    esac
done
