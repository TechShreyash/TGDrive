// The installed slim bundle is hash-pinned by movi-player-build.ts.

/** Let TGDrive decide when a late picture is corrected, and keep a picture playing without sound. */
export function patchMoviPlayback(source: string): string {
    const edits = [
        // TGDrive's picture guard also acts when the device cannot keep up, and
        // it knows when to stop. Two independent correctors would compete.
        [
            "this._videoLagResyncs < MoviPlayer.MAX_VIDEO_LAG_RESYNCS",
            "MoviPlayer.TGDRIVE_OWNS_PICTURE_SYNC !== true",
        ],
        [
            "  static MAX_VIDEO_LAG_RESYNCS = 3;",
            "  static MAX_VIDEO_LAG_RESYNCS = 3;\n  static TGDRIVE_OWNS_PICTURE_SYNC = true;",
        ],
        // An audio track without a decoder used to hold the picture forever:
        // playback waited for sound that could never arrive.
        [
            `g.warn(Je, "Failed to configure audio decoder");`,
            `this.silenceUnplayableAudio(I2);`,
        ],
        [
            "if (g.info(Je, `Audio track changed to track ${A2.id}, reconfiguring decoder`), ",
            "const wasSilenced = this.releaseSilencedAudio();\n        if (g.info(Je, `Audio track changed to track ${A2.id}, reconfiguring decoder`), ",
        ],
        [
            "            g.info(Je, `Audio decoder reconfigured for track ${A2.id}: ${A2.codec} ${A2.sampleRate}Hz ${A2.channels}ch`);",
            "            g.info(Je, `Audio decoder reconfigured for track ${A2.id}: ${A2.codec} ${A2.sampleRate}Hz ${A2.channels}ch`);\n            if (wasSilenced) this.audioRenderer.configure(A2.sampleRate, A2.channels), await this.audioRenderer.init();",
        ],
        [
            "g.warn(Je, `Failed to reconfigure audio decoder for track ${A2.id}`);\n        }\n        this.applyStreamDiscard();",
            "this.silenceUnplayableAudio(A2);\n        }\n        this.applyStreamDiscard();\n        // Sound was not read while it was off. Start both again from here.\n        if (wasSilenced && !this.disableAudio) this.seek(this.getCurrentTime()).catch(() => {});",
        ],
        [
            "  async recoverBrokenAudio() {",
            `  unplayableAudioTrack = null;
  silenceUnplayableAudio(track) {
    g.warn(Je, "No decoder for the audio track; playing the picture without sound");
    this.unplayableAudioTrack = track;
    this.disableAudio = true;
    this.audioDecoder.pendingChunks = [];
    try {
      this.audioRenderer.pause();
    } catch {
    }
  }
  releaseSilencedAudio() {
    if (!this.unplayableAudioTrack) return false;
    this.unplayableAudioTrack = null;
    this.disableAudio = false;
    return true;
  }
  async recoverBrokenAudio() {`,
        ],
    ] as const;
    let patched = source;
    for (const [before, after] of edits) {
        if (patched.split(before).length !== 2)
            throw new Error("The reviewed Movi playback anchor changed.");
        patched = patched.replace(before, () => after);
    }
    return patched;
}
