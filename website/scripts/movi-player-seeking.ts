// The installed slim bundle is hash-pinned by movi-player-build.ts.
export function patchMoviSeeking(source: string): string {
    const lowMemoryDesktop =
        "!MoviPlayer._isMobileDevice && typeof navigator !== 'undefined' && navigator.deviceMemory > 0 && navigator.deviceMemory <= 4";
    const edits = [
        // A metadata probe's cursor is not a byte retained by the source.
        [
            "  getBufferedEnd() {\n    if (this.fullyBuffered && this.size > 0)",
            `  getRetainedEnd() {
    return Math.min(this.getBufferedEnd(), Math.max(this.bufferEnd, this.headFilled));
  }
  getBufferedEnd() {
    if (this.fullyBuffered && this.size > 0)`,
        ],
        [
            "      const I2 = this.source.getBufferedEnd();",
            "      const I2 = this.source.getRetainedEnd();",
        ],
        [
            "      if (this.source.isFullyCached()) return this.lastBufferedTime = A2, A2;",
            "      if (this.source.isFullyCached()) return this._bufferedLatchBytes = this.fileSize, this.lastBufferedTime = A2, A2;",
        ],
        [
            "        if (I2 >= this.fileSize && C2 <= B2) return this.lastBufferedTime = A2, A2;",
            "        if (I2 >= this.fileSize && C2 <= B2) return this._bufferedLatchBytes = I2, this.lastBufferedTime = A2, A2;",
        ],

        // Same-origin interruptions use the bounded delivery retry path.
        // The cross-origin probe cannot diagnose these requests.
        [
            "  async originRefusesUs() {",
            `  isSameOrigin() {
    try {
      return new URL(this.url, location.href).origin === location.origin;
    } catch {
      return false;
    }
  }
  async originRefusesUs() {
    if (this.isSameOrigin()) return false;`,
        ],
        [
            "      if (B3) if (Q3) E2 = 0;",
            "      if (B3 && !this.isSameOrigin()) if (Q3) E2 = 0;",
        ],
        // A 206 header alone does not show the connection delivered anything.
        ["      C2 = 0, E2 = 0, B2 ||", "      B2 ||"],
        [
            "        const { done: B3, value: Q3 } = await G2.read();",
            `        const { done: B3, value: Q3 } = await G2.read();
        if (I2 !== this.streamGeneration) break;`,
        ],
        [
            "          this.size > 0 && A4 < this.size && F2 > 0 ||",
            `          if (this.size > 0 && A4 < this.size && F2 === 0)
            throw new Error("The video range ended before delivering any data");
          this.size > 0 && A4 < this.size && F2 > 0 ||`,
        ],
        [
            "              this.atomicSetWritePos(A6);\n              const C5 =",
            "              this.atomicSetWritePos(A6);\n              if (Q3.length > 0) C2 = 0, E2 = 0;\n              const C5 =",
        ],
        // The previous range writer can be asleep in the prefetch gate when
        // cancelled. It must finish cleanup before a new writer owns the reader.
        [
            "if (await this.stopStream(), g.info(QA, `Starting stream from ${A2}`), this.fatalError)",
            `const stopped = this.stopStream();
      const generation = this.streamGeneration;
      await stopped;
      if (this.closed || this._netSuspended || generation !== this.streamGeneration) return;
      if (g.info(QA, \`Starting stream from \${A2}\`), this.fatalError)`,
        ],
        [
            "this.streamGeneration++, this.fullyBuffered = false",
            "this.fullyBuffered = false",
        ],
        [
            "this.readStreamBackground(A2).catch((A3) => {",
            "this.rangeWriter = this.readStreamBackground(A2).catch((A3) => {",
        ],
        [
            "      const M2 = R2;\n      if (403 === c2.status",
            `      if (I2 !== this.streamGeneration) {
        c2.body?.cancel().catch(() => {});
        break;
      }
      const M2 = R2;
      if (403 === c2.status`,
        ],
        // Measure the deadline when the response arrives. A prefetched response
        // may already have spent time waiting for the previous range to finish.
        [
            `    if (!bytes) return fetch(this.url, {
      headers: await this.buildRequestHeaders({offset, length: end - offset + 1, openEnded}),
      cache: "no-store", signal
    });`,
            `    if (!bytes) {
      const response = await fetch(this.url, {
        headers: await this.buildRequestHeaders({offset, length: end - offset + 1, openEnded}),
        cache: "no-store", signal
      });
      return rangeDelivery.observeRangeResponse(response);
    }`,
        ],
        [
            "      if (Q2 = 0, (c2.ok || 206 === c2.status)",
            `      this.lastRangeHttpStatus = c2.ok || c2.status === 416 ? undefined : c2.status;
      this.rangeRetryUntilMs = rangeDelivery.rangeRetryDeadlineMs(c2);
      if (c2.status === 429 || c2.status === 503) {
        c2.body?.cancel().catch(() => {});
        throw new Error(\`HTTP \${c2.status}\`);
      }
      if (Q2 = 0, (c2.ok || 206 === c2.status)`,
        ],
        [
            "      this.reader = c2.body.getReader();",
            `      const requestedEnd = s2 ? (this.size > 0 ? this.size - 1 : Infinity) : y2;
      const responseEnd = this._tgPreviewResponses.has(c2) ? y2
        : rangeDelivery.receivedRangeEnd(c2, M2, requestedEnd, this.size);
      this.invalidRangeResponse = responseEnd === undefined;
      if (responseEnd === undefined) {
        c2.body?.cancel().catch(() => {});
        throw new Error("The server returned an invalid video byte range");
      }
      this.reader = c2.body.getReader();`,
        ],
        [
            "        if (Q3) {\n          if (F2 += Q3.length,",
            `        if (Q3) {
          if (F2 + Q3.length > responseEnd - M2 + 1) {
            this.invalidRangeResponse = true;
            throw new Error("The server sent more bytes than the video range contains");
          }
          if (F2 += Q3.length,`,
        ],
        [
            'if ("AbortError" === A3.name) break;\n      const I3 = A3.message',
            'if (I2 !== this.streamGeneration || "AbortError" === A3.name) break;\n      const I3 = A3.message',
        ],
        [
            "        if (await this.originRefusesUs()) {",
            `        const refused = await this.originRefusesUs();
        if (I2 !== this.streamGeneration) break;
        if (refused) {`,
        ],
        [
            '      if (this.reader = null, "undefined" != typeof self && self.navigator && !self.navigator.onLine) {',
            `      if (I2 !== this.streamGeneration) break;
      if (this.reader = null, (this.rangeRetryUntilMs ?? 0) <= Date.now() && "undefined" != typeof self && self.navigator && !self.navigator.onLine) {`,
        ],
        // Keep the request and its reader on the same retry schedule.
        [
            "      const s3 = Math.min(1e3 * Math.pow(1.5, C2), 1e4), n3 = this.abortController?.signal;",
            `      const serverDelayMs = (this.rangeRetryUntilMs ?? 0) - Date.now();
      const s3 = Math.max(serverDelayMs, Math.min(1e3 * Math.pow(1.5, C2), 1e4)), n3 = this.abortController?.signal;`,
        ],
        [
            '          g.info(QA, "Online event during backoff — retrying immediately")',
            `          if ((this.rangeRetryUntilMs ?? 0) > Date.now()) return;
          g.info(QA, "Online event during backoff — retrying immediately")`,
        ],
        [
            "(0 === this.atomicGetWritePos() ? 6e3 : 15e3)",
            "(0 === this.atomicGetWritePos() ? rangeDelivery.FIRST_BYTE_TIMEOUT_MS : rangeDelivery.BYTE_IDLE_TIMEOUT_MS)",
        ],
        [
            "      const h3 = I3 - n2;",
            `      const retryUntilMs = this.rangeRetryUntilMs ?? 0;
      if (retryUntilMs > n2) {
        n2 = retryUntilMs;
        Q2 = Math.max(Q2, retryUntilMs + C2);
      }
      const h3 = I3 - n2;`,
        ],
        [
            `  async stopStream() {
    if (this.atomicSetStreaming(false), this.abortController && (this.abortController.abort(), this.abortController = null), this.reader) {
      try {
        await this.reader.cancel();
      } catch {
      }
      this.reader = null;
    }
  }`,
            `  async stopStream() {
    ++this.streamGeneration;
    const writer = this.rangeWriter;
    const reader = this.reader;
    this.lastRangeHttpStatus = undefined;
    this.invalidRangeResponse = false;
    this.rangeRetryUntilMs = 0;
    this.atomicSetStreaming(false);
    this.abortController?.abort();
    this.abortController = null;
    this.reader = null;
    try { await reader?.cancel(); } catch {}
    await writer;
  }`,
        ],
        // Asyncify has a single suspended stack and pending read per module.
        // Keep the result copy inside the operation, including for subtitles.
        [
            "this.module = A2, this.setupAsyncHandlers(), m.add(this);",
            "this.module = A2, this.setupAsyncHandlers(), m.add(this); serializeDemuxOperations(this);",
        ],
        // WebCodecs can decode in software on desktop too. Apply the existing
        // decoded-frame budget on desktops reporting at most 4 GiB of RAM.
        [
            "if (!I2 && (t2 || !s2)) return requested;",
            `if (!I2 && (t2 || !s2) && !(${lowMemoryDesktop})) return requested;`,
        ],
        [
            "(M2 || MoviPlayer._isMobileDevice && (this.trackManager.getActiveVideoTrack()?.width ?? 0) * (this.trackManager.getActiveVideoTrack()?.height ?? 0) < 8294400) && ((this.videoRenderer?.getQueueSize() ?? 0) + this.videoDecoder.queueSize) > N2",
            // An empty renderer may still need several input packets before a
            // reordered picture is emitted. The decoder has its own input limit.
            `(M2 || MoviPlayer._isMobileDevice && (this.trackManager.getActiveVideoTrack()?.width ?? 0) * (this.trackManager.getActiveVideoTrack()?.height ?? 0) < 8294400 || ${lowMemoryDesktop} && (this.videoRenderer?.getQueueSize() ?? 0) > 0) && ((this.videoRenderer?.getQueueSize() ?? 0) + this.videoDecoder.queueSize) > N2`,
        ],
        // The bindings notify their adapter. Forward the hint to HttpSource so
        // a search for a keyframe doesn't start downloading at every probe.
        [
            "class SourceDataAdapter {\n  source;",
            "class SourceDataAdapter {\n  source;\n  setProbeMode(enabled) { this.source.setProbeMode?.(enabled); }",
        ],
        [
            "if (!t2 && this.atomicIsStreaming() && (!this.seekHinted",
            "if (!t2 && (this._probing || this.atomicIsStreaming()) && (!this.seekHinted",
        ],
        // A demux seek can wait on a one-off range while its ordinary range
        // stays open. Apply the same first-byte and idle budgets to the probe.
        [
            "  hintSeek(A2 = -1) {",
            `  hintSeek(A2 = -1) {
    this.probeSeekAbort?.abort();
    this.probeSeekAbort = undefined;`,
        ],
        [
            "  async _readInternal(A2, I2) {",
            `  async readProbeRange(offset, length, seekSignal) {
    const controller = new AbortController();
    const signal = AbortSignal.any([this.lifetimeAbort.signal, seekSignal, controller.signal]);
    const expire = () => controller.abort(new DOMException("Video range timed out", "TimeoutError"));
    let timer = setTimeout(expire, rangeDelivery.FIRST_BYTE_TIMEOUT_MS);
    try {
      const end = offset + length - 1;
      const response = await this.fetchRangeOrPreview(offset, end, signal, false);
      if (response.status === 429 || response.status === 503) {
        this.lastRangeHttpStatus = response.status;
        clearTimeout(timer);
        response.body?.cancel().catch(() => {});
        await rangeDelivery.waitBeforeRangeFallback(response, signal);
        return null;
      }
      if (!this._tgPreviewResponses.has(response) &&
          rangeDelivery.receivedRangeEnd(response, offset, end, this.size) !== end)
        return null;
      const reader = response.body.getReader();
      const bytes = new Uint8Array(length);
      let received = 0;
      while (received < length) {
        const {done, value} = await reader.read();
        if (done || received + value.length > length) return null;
        if (!value.length) continue;
        bytes.set(value, received);
        received += value.length;
        clearTimeout(timer);
        timer = setTimeout(expire, rangeDelivery.BYTE_IDLE_TIMEOUT_MS);
      }
      return bytes;
    } finally {
      clearTimeout(timer);
      controller.abort();
    }
  }
  async _readInternal(A2, I2) {`,
        ],
        [
            `      try {
        const g2 = (this.size > 0 ? Math.min(A2 + I2 - 1, this.size - 1) : A2 + I2 - 1) - A2 + 1, C3 = await fetch(this.url, { headers: await this.buildRequestHeaders({ offset: A2, length: g2 }), signal: this.lifetimeAbort.signal });
        if (206 === C3.status || C3.ok) {
          const I3 = C3.headers.get("content-length");
          if (I3 && parseInt(I3, 10) > 1.5 * g2) throw new Error(\`Server ignored Range (Content-Length \${I3} for a \${g2}-byte request)\`);
          const B3 = await C3.arrayBuffer();
          if (206 !== C3.status && B3.byteLength > 1.5 * g2) throw new Error(\`Server ignored Range (returned \${B3.byteLength} bytes for a \${g2}-byte request)\`);
          const Q3 = new Uint8Array(B3), E3 = this.getBuffer(), t3 = A2 - this.atomicGetBufferStart();
          t3 >= 0 && t3 + Q3.length <= E3.length && E3.set(Q3, t3);
          const s3 = new Uint8Array(Q3.length);
          return s3.set(Q3), this.position = A2 + Q3.length, this.consecutiveForceRestarts = 0, this._probing || this.readIsSeekSearch(A2) || this.consecutiveOneOffFetches++, s3.buffer;
        }
      } catch (A3) {
        g.warn(QA, "One-off range fetch failed, falling back to stream restart", A3);
      }`,
            `      const generation = this.streamGeneration;
      const seekSignal = (this.probeSeekAbort ??= new AbortController()).signal;
      let bytes;
      try {
        const length = this.size > 0 ? Math.min(I2, this.size - A2) : I2;
        bytes = await this.readProbeRange(A2, length, seekSignal);
      } catch (error) {
        if (!this.closed && !seekSignal.aborted)
          g.warn(QA, "One-off range fetch failed, falling back to stream restart", error);
      }
      if (this.closed || seekSignal.aborted || generation !== this.streamGeneration)
        throw new DOMException("Video read superseded", "AbortError");
      if (bytes) {
        const buffer = this.getBuffer();
        const index = A2 - this.atomicGetBufferStart();
        if (index >= 0 && index + bytes.length <= buffer.length) buffer.set(bytes, index);
        this.position = A2 + bytes.length;
        this.consecutiveForceRestarts = 0;
        if (!this._probing && !this.readIsSeekSearch(A2)) this.consecutiveOneOffFetches++;
        return bytes.buffer;
      }`,
        ],
        // A newer seek can start while native I/O is suspended. Only its owner
        // may move the playback clock, clear decoder state or reposition audio.
        [
            "return this.demuxInFlight = false, this.abandonSupersededSeek(Q2);",
            "return this.abandonSupersededSeek(Q2);",
        ],
        [
            "await this.demuxer.seek(A2 + this.startTime), this.audioDemuxer) {",
            "await this.demuxer.seek(A2 + this.startTime), this.seekSessionId !== Q2) return this.abandonSupersededSeek(Q2);\n      if (this.audioDemuxer) {",
        ],
        [
            "for (; this.audioDemuxInFlight && I4++ < 200; ) await new Promise((A3) => setTimeout(A3, 5));",
            "for (; this.audioDemuxInFlight && I4++ < 200; ) await new Promise((A3) => setTimeout(A3, 5));\n        if (this.seekSessionId !== Q2) return this.abandonSupersededSeek(Q2);",
        ],
        [
            "this._splitAudioEof = false, this._lastSplitAudioPts = A2;",
            "if (this.seekSessionId !== Q2) return this.abandonSupersededSeek(Q2);\n        this._splitAudioEof = false, this._lastSplitAudioPts = A2;",
        ],
        [
            "throw this.seekingToKeyframe = false, this.seekSessionId === Q2 &&",
            "if (this.seekSessionId !== Q2) return this.abandonSupersededSeek(Q2);\n      throw this.seekingToKeyframe = false,",
        ],
        // After buffering, the core is "paused" until its own play() has resumed.
        // A seek in that moment must go on playing, or the picture stays frozen.
        [
            '(this.wasPlayingBeforeSeek = "playing" === C2 || "buffering" === C2',
            '(this.wasPlayingBeforeSeek = "playing" === C2 || "paused" === C2 && this._resumeToPlayPending || "buffering" === C2',
        ],
        // A viewer can pause while the picture-only recovery seek waits for bytes.
        // Leave the clock frozen and let the next play realign the moved demuxer.
        [
            "clearTimeout(t2), this.seekSessionId !== E2) return;\n      this.clock.seek(B2 + this.startTime)",
            `clearTimeout(t2), this.seekSessionId !== E2) return;
      if (this.stateManager.is("paused")) {
        this._demuxerAheadOfClock = true;
        return;
      }
      this.clock.seek(B2 + this.startTime)`,
        ],
        // Picture completion clears seekTargetTime independently of the audio
        // demux cursor. Keep its own lower bound until muxed audio catches up.
        [
            "this.seekTargetTime = A2 + this.startTime, this._audioReadPassStart",
            "this.seekTargetTime = A2 + this.startTime, this._rewindAudioFrom = this.seekTargetTime, this._audioReadPassStart",
        ],
    ];
    for (const [before, after] of edits) {
        if (!before || after === undefined)
            throw new Error("Invalid Movi seek patch entry.");
        if (source.split(before).length !== 2)
            throw new Error("The reviewed Movi seek path changed.");
        source = source.replace(before, after);
    }
    return (
        'import { serializeDemuxOperations } from "virtual:tgdrive-movi-demux-queue";\n' +
        'import * as rangeDelivery from "virtual:tgdrive-movi-range-delivery";\n' +
        source
    );
}
