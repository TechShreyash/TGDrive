#!/usr/bin/env bash
# Read NUL-delimited changed paths and emit focused pytest targets.
while IFS= read -r -d '' path; do
    case "$path" in
        website/src/app/App.tsx)
            printf '%s\0' tests/browser/test_browser_{progressive_startup,shell_and_search,mobile_shell,mobile_interactions,workspace,notifications,file_manager}.py tests/browser/test_owner_pages_ui.py ;;
        website/src/app/Login.tsx|website/src/app/SidebarLogout.tsx|website/src/app/statusPolling*|website/src/app/sessionCheck*|tgdrive/web/api_v1.py)
            printf '%s\0' tests/browser/test_browser_auth_and_settings.py ;;
        website/src/app/location.ts)
            printf '%s\0' tests/browser/test_browser_{viewer_navigation,navigation_requests,progressive_startup,shell_and_search}.py ;;
        website/src/app/style.css|website/src/app/entryStyles*|website/src/app/AppShell*|website/src/shared/ThemeControl*|website/src/shared/theme*|website/src/shared/design-system.css|website/src/shared/responsive.ts)
            printf '%s\0' tests/browser/test_browser_{shell_and_search,mobile_shell,mobile_interactions,workspace}.py ;;
        website/src/shared/DemoModeNotice*|tgdrive/web/demo_access.py)
            printf '%s\0' tests/browser/test_browser_{demo_access,demo_mode}.py ;;
        website/src/shared/components.tsx|website/src/shared/DesignSystem.tsx)
            printf '%s\0' tests/browser/test_browser_{notifications,shell_and_search}.py tests/browser/test_owner_pages_ui.py ;;
        website/src/shared/useManualRefresh.ts|website/src/shared/refresh.css)
            printf '%s\0' tests/browser/test_browser_refresh_feedback.py ;;
        tests/browser/test_*.py)
            if [[ -f "$path" ]]; then
                printf '%s\0' "$path"
            fi ;;
        website/src/features/settings/MainBotCard*|tgdrive/telegram/bot_*.py|tgdrive/settings/bot_settings.py)
            printf '%s\0' tests/browser/test_browser_main_bot.py ;;&
        website/src/features/settings/WebDavSettings*|tgdrive/webdav/*)
            printf '%s\0' tests/browser/test_browser_webdav.py ;;&
        tgdrive/web/app.py)
            printf '%s\0' tests/browser/test_browser_{auth_and_settings,demo_access,demo_mode}.py ;;
        website/src/features/settings/BotModeSettings*|tgdrive/settings/bot_settings.py|tgdrive/telegram/bot_*.py)
            printf '%s\0' tests/browser/test_browser_bot_settings.py ;;
        website/src/features/settings/*|tgdrive/settings/managed_settings.py|\
        tgdrive/settings/management*.py|tgdrive/settings/premium_login*.py)
            printf '%s\0' tests/browser/test_settings_feedback.py tests/browser/test_browser_auth_and_settings.py tests/browser/test_owner_pages_ui.py ;;
        website/src/features/files/ArchiveDialog*|website/src/features/files/archiveApi*|\
        tgdrive/web/archive_api.py|tgdrive/transfers/archive*.py)
            printf '%s\0' tests/browser/test_browser_archives.py ;;&
        website/src/features/files/MoveDialog*|website/src/features/files/PublicExposureNotice*)
            printf '%s\0' tests/browser/test_browser_{move_start,file_actions,public_sharing}.py ;;&
        website/src/features/files/ItemNameDialog*)
            printf '%s\0' tests/browser/test_browser_rename.py ;;&
        website/src/features/files/FileThumbnail*|website/src/features/files/thumbnails*)
            printf '%s\0' tests/browser/test_browser_starred_thumbnails.py ;;&
        website/src/features/files/ShareDialog*)
            printf '%s\0' tests/browser/test_browser_{share_links,public_sharing}.py ;;&
        website/src/features/transfers/TorrentFilePicker*|tgdrive/transfers/torrent*.py)
            printf '%s\0' tests/browser/test_browser_torrent_import.py ;;&
        website/src/features/files/*)
            printf '%s\0' tests/browser/test_browser_{file_views,file_actions,file_manager,marked,recent,scoped_search,rename,move_start,mobile_interactions}.py ;;
        website/src/features/shares/*|tgdrive/web/share_links.py)
            printf '%s\0' tests/browser/test_browser_{share_links,public_sharing,embeds,viewer_failures}.py ;;
        website/src/features/previews/archives/*|tgdrive/media/archive_*.py|tgdrive/web/archive_delivery.py)
            printf '%s\0' tests/browser/test_browser_{zip_preview,viewer_failures}.py ;;
        website/src/features/previews/MarkdownPreview*|website/src/features/previews/markdown*)
            printf '%s\0' tests/browser/test_browser_{document_previews,previews}.py ;;
        website/src/features/previews/pdf/*|website/scripts/patch-pdf-worker.js|website/scripts/pdfjs-assets.ts)
            printf '%s\0' tests/browser/test_browser_pdf_{features,ranges,rendering,resume,search}.py tests/browser/test_browser_viewer_failures.py ;;
        website/src/features/previews/video/videoPlayerPip*)
            printf '%s\0' tests/browser/test_browser_player_pip.py ;;&
        website/src/features/previews/video/videoStoryboard*)
            printf '%s\0' tests/browser/test_browser_player_previews.py ;;&
        website/src/features/previews/video/*|website/src/features/previews/Preview.*|website/scripts/movi-*|website/scripts/patch-movi-player.js)
            printf '%s\0' tests/browser/test_browser_player_{controls,gestures,hardening,mobile,native,pip,previews,resume,settings,sync}.py tests/browser/test_browser_{preview_player,video_playback,mkv_refill}.py tests/browser/test_player_transfer_regressions.py ;;&
        website/src/features/previews/Preview.*)
            printf '%s\0' tests/browser/test_browser_{document_previews,previews,preview_controls,viewer_failures,zip_preview}.py ;;&
        tgdrive/media/*thumbnail*.py|tgdrive/web/thumbnail_api.py|website/src/features/performance/ThumbnailSettings*)
            printf '%s\0' tests/browser/test_browser_{thumbnail_rebuild,starred_thumbnails}.py ;;&
        tgdrive/media/preloading.py|website/src/features/performance/Preloads*)
            printf '%s\0' tests/browser/test_browser_preloads.py ;;&
        tgdrive/web/reader_progress.py|tgdrive/storage/reader_progress.py|\
        website/src/features/previews/ReaderProgress*|\
        website/src/features/previews/*ProgressBackend*|website/src/features/previews/progressSchema*)
            printf '%s\0' tests/browser/test_browser_{player_resume,pdf_resume}.py ;;&
        website/src/features/previews/*|tgdrive/media/*|tgdrive/web/media_streaming.py|tgdrive/web/file_requests.py)
            printf '%s\0' tests/browser/test_browser_{player_controls,player_resume,previews,pdf_ranges,video_playback,viewer_failures,viewer_navigation,mkv_refill}.py ;;
        website/src/features/transfers/DeletionNotice*)
            printf '%s\0' tests/browser/test_browser_file_actions.py ;;&
        website/src/features/transfers/TransferHistory*|website/src/features/transfers/transferHistory*|tgdrive/transfers/task_history*.py|tgdrive/transfers/history_store.py)
            printf '%s\0' tests/browser/test_browser_{transfer_pagination,transfer_panel,scoped_search}.py ;;&
        website/src/features/transfers/TransferPanel*|website/src/features/transfers/TransferRow*|website/src/features/transfers/BatchTransfer*)
            printf '%s\0' tests/browser/test_browser_{transfer_panel,transfer_layout}.py ;;&
        website/src/features/transfers/*|tgdrive/transfers/*|tgdrive/web/transfer_api.py)
            printf '%s\0' tests/browser/test_browser_{uploads,upload_pipeline,upload_progress,transfer_panel,transfer_layout,transfer_recovery}.py tests/browser/test_player_transfer_regressions.py ;;
        website/src/features/backup/*|tgdrive/recovery/*|tgdrive/replication/*)
            printf '%s\0' tests/browser/test_browser_channel_backup.py ;;
        website/src/shared/usePolledResource.ts)
            printf '%s\0' tests/browser/test_browser_{performance_ui,preloads,owner_logs,refresh_feedback}.py ;;
        website/src/shared/useFreshnessClock.ts)
            printf '%s\0' tests/browser/test_browser_performance_ui.py tests/browser/test_performance_ui.py ;;
        website/src/features/logs/*|tgdrive/observability/*log*.py)
            printf '%s\0' tests/browser/test_browser_owner_logs.py ;;
        website/src/features/performance/PerformancePanel*|website/src/features/performance/PerformanceOverviewTab*|website/src/features/performance/kit/*|tgdrive/observability/performance_api.py|tgdrive/observability/resource_metrics.py)
            printf '%s\0' tests/browser/test_browser_history_ui.py ;;&
        website/src/features/performance/PerformanceSettings*|tgdrive/settings/performance_preferences.py)
            printf '%s\0' tests/browser/test_browser_cache_controls.py ;;&
        website/src/features/performance/*|tgdrive/observability/*)
            printf '%s\0' tests/browser/test_browser_performance_ui.py tests/browser/test_performance_ui.py ;;
    esac
done
