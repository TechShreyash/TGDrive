import type { MoviElement, MoviPlayer } from "movi-player/element/slim";

export type PinnedMoviSource = {
    getNetworkStats?: () => { totalBytes?: number; currentSpeed?: number };
    lastRangeHttpStatus?: number;
    invalidRangeResponse?: boolean;
};

export type PinnedMoviVideoRenderer = {
    getQueueSize: () => number;
    getHeadFrameTime: () => number;
    currentTime: number;
    stopPresentationLoop: () => void;
    enableAmbientMirror?: () => void;
    disableAmbientMirror?: () => void;
};

export type PinnedMoviAudioRenderer = {
    suspendForBuffering: () => void;
    getAudioClock: () => number;
    audioContext?: { state?: string };
};

export type PinnedMoviTrack = {
    id: number;
    type?: string;
    codec?: string;
    label?: string;
    language?: string;
};

export type PinnedMoviPreviewBudget = {
    remaining: number;
};

export type PinnedMoviCore = {
    getState: MoviPlayer["getState"];
    getBindAV: MoviPlayer["getBindAV"];
    isAudioOnly: MoviPlayer["isAudioOnly"];
    isPastVideoEnd: MoviPlayer["isPastVideoEnd"];
    getChapters: MoviPlayer["getChapters"];
    getVideoTracks: () => { isAttachedPic?: boolean }[];
    getMediaInfo: () => {
        formatName?: string;
        tracks?: { type?: string; codec?: string; isAttachedPic?: boolean }[];
    } | null;
    getRenderHealth: () => {
        hostContended: boolean;
        framesPresented?: number;
        presentationDeadlineMissedAtMs?: number;
    } | null;
    pictureRunwaySeconds: () => number;
    deliveryStarved: () => boolean;
    isDecodeBound: () => boolean;
    isSoftwareDecoding: () => boolean;
    trackManager: {
        getActiveVideoTrack: () => {
            codec?: string;
            width?: number;
            height?: number;
            frameRate?: number;
        } | null;
        getActiveAudioTrack: () => { codec?: string } | null;
        getTracks: () => PinnedMoviTrack[];
        getActiveSubtitleTrack: () => { codec?: string } | null;
    };
    seek: MoviPlayer["seek"];
    on: MoviPlayer["on"];
    off: MoviPlayer["off"];
    resetClockToStartForPoster: MoviPlayer["resetClockToStartForPoster"];
    hasPicture: boolean;
    isBackgrounded: boolean;
    isPiPActive: boolean;
    eofReached: boolean;
    _eofFlushRequested: boolean;
    _eofFlushSeq: number;
    _eofFlushSettledSeq: number;
    videoDecoder: { queueSize: number; configured?: boolean };
    videoRenderer: PinnedMoviVideoRenderer;
    audioRenderer: PinnedMoviAudioRenderer;
    clock: { pause: () => void };
    stateManager: { setState: (state: string) => void };
    cancelBlackFrameWatchdog: () => void;
    wasPlayingBeforeRebuffer: boolean;
    _bufferingEntryTime: number;
    _bufferingSelfInflicted: boolean;
    _bufferingSupplyIsFine: boolean;
    _soundCarryingAlone: boolean;
    _lastSeekResumeAt: number;
    _lastRateChangeAt: number;
    hasAudioThatCanPlay: () => boolean;
    resyncVideoToAudio: (reason: string) => Promise<void>;
    /** Added by TGDrive's build when no decoder exists for the audio track. */
    unplayableAudioTrack?: PinnedMoviTrack | null;
    getSource?: () => PinnedMoviSource | null;
    getPreviewFrame: (
        time: number,
        view?: null,
        queue?: boolean,
    ) => Promise<Blob | null>;
    stopPreviewFill: () => void;
    isPreviewGenerating: boolean;
    initPreviewPipeline: () => Promise<void>;
    _tgPreviewBudget?: PinnedMoviPreviewBudget;
};

export type PinnedMoviElement = HTMLElement &
    Omit<MoviElement, keyof HTMLElement> & {
        player: MoviPlayer | null;
        currentTime: number;
        duration: number;
        playbackRate: number;
        paused: boolean;
        ended: boolean;
        muted: boolean;
        buildSettingsRoot: () => void;
        updateAudioTrackMenu: () => void;
        updateSubtitleTrackMenu: () => void;
        updateQualityMenu: () => void;
        generateTimelineStrip: (root: ShadowRoot) => Promise<void>;
        updateTimelineCurrent: () => void;
        updateChapterPill: () => void;
        isTimelineOpen: () => boolean;
        toggleTimeline: () => void;
        getMaxAllowedRate?: () => number;
        openSettingsPage: (page: string) => void;
        closeSettingsPage: (animate?: boolean) => void;
        closeSettingsMenu: () => void;
        _settingsPage: string | null;
        contextMenuRoot: () => ShadowRoot;
        isAnyMenuOpen: () => boolean;
        isControlAvailable: (control: string) => boolean;
        updateAmbientUI: () => void;
        syncTinyLayout: () => void;
        showControls: () => void;
        hideControls: () => void;
        _checkFrozenVideo: (now: number) => void;
        _frozenSince: number;
        _frozenLastFrames: number;
        closeAllBottomMenus: () => void;
        togglePiP?: () => Promise<void>;
        pickAudioTrack: (id: number) => boolean;
        _pipWindow: (Window & typeof globalThis) | null;
        _currentManualRotation: number;
        syncThumbnailRotation: (degrees: number) => void;
    };

export type PinnedMoviPrototype = PinnedMoviElement & {
    addStyles: (shadow: ShadowRoot) => void;
};

export function pinnedMoviElement(element: MoviElement): PinnedMoviElement {
    return element as unknown as PinnedMoviElement;
}

export function pinnedMoviPrototype(
    constructor: typeof MoviElement,
): PinnedMoviPrototype {
    return constructor.prototype as unknown as PinnedMoviPrototype;
}

export function pinnedMoviCore(
    core: MoviPlayer | PinnedMoviCore | null | undefined,
): PinnedMoviCore | null {
    return (core as PinnedMoviCore | null | undefined) ?? null;
}
