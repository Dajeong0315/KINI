/* Microphone and playback UI for an injected cooking voice API adapter. */
(() => {
  const microphoneOptions = { audio: { echoCancellation: true, noiseSuppression: true } };
  const formats = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus"];
  const waitForSpeechMs = 10000;
  const stageLabels = {
    connecting: "음성 안내 연결 중…",
    transcribing: "음성 인식 중",
    thinking: "답변 준비 중",
    checking_conditions: "조건 확인 중",
    recovering: "이전 요청을 확인하고 있어요. 잠시만 기다려 주세요.",
    preparing_audio: "안내 소리 준비 중",
    playing_audio: "안내 소리 준비 중",
  };

  window.createCookingVoice = function ({
    transport, apiRequest, recipeExternalId, cookingSessionId, onStatus, onEnd, onUnauthorized, onTranscript, onReply,
    onError, turnTimeoutMs = 20000, initialState = null,
    silenceMs = 700, utteranceLimitMs = 9000,
  }) {
    const request = new AbortController();
    const isActive = () => !request.signal.aborted;
    let context, microphone, recorder, analyser, samples, timer, player, state = initialState;
    let deadline;
    let chunks = [], answer = "";
    let phase = "idle";
    let spoken, finishGeneratedPlayback;

    function cancelOutput() {
      if (player) {
        player.onended = null;
        try { player.stop(); } catch {}
        player.disconnect();
        player = null;
      }
      if (spoken) {
        spoken.onstart = spoken.onend = spoken.onerror = null;
        window.speechSynthesis.cancel();
        spoken = null;
      }
      finishGeneratedPlayback?.();
      finishGeneratedPlayback = null;
    }

    function releaseInput() {
      clearInterval(timer);
      microphone?.getTracks().forEach(track => {
        track.onended = track.onmute = null;
        track.stop();
      });
      microphone = null;
    }

    function stop() {
      if (!isActive()) return;
      phase = "idle";
      request.abort();
      clearTimeout(deadline);
      if (recorder?.state === "recording") recorder.stop();
      releaseInput();
      cancelOutput();
      if (context && context.state !== "closed") context.close().catch(() => {});
      chunks = [];
    }

    function fail(error, stage) {
      if (!isActive()) return;
      stop();
      if (error?.status === 401) {
        onUnauthorized();
      } else if (onError) {
        onError(error, stage);
      } else if (["NotAllowedError", "SecurityError", "NotFoundError"].includes(error?.name)) {
        onStatus("마이크를 사용할 수 없어요. 권한을 확인하거나 화면의 조리 순서를 이용해 주세요.", "", true);
      } else {
        onStatus("음성 안내를 연결하지 못했어요. 화면의 조리 순서를 이용하거나 다시 시도해 주세요.", "", true);
      }
    }

    function listen() {
      if (!isActive()) return;
      phase = "listening";
      onStatus("듣는 중", answer);
      const waitingSince = performance.now();
      let started = 0, lastSpeech = 0;
      timer = setInterval(() => {
        analyser.getFloatTimeDomainData(samples);
        let energy = 0;
        for (const sample of samples) energy += sample * sample;
        const now = performance.now();
        if (recorder.state === "inactive" && now - waitingSince >= waitForSpeechMs) {
          stop();
          onStatus("말소리가 없어 마이크를 껐어요. 다시 누르면 들을게요.", "", true);
          return;
        }
        if (Math.sqrt(energy / samples.length) >= 0.015) {
          lastSpeech = now;
          if (recorder.state === "inactive") {
            try {
              recorder.start();
              started = now;
            } catch (error) {
              fail(error);
              return;
            }
          }
        }
        if (recorder.state !== "recording") return;
        if (now - lastSpeech >= silenceMs) {
          clearInterval(timer);
          timer = null;
          recorder.stop();
        } else if (now - started >= utteranceLimitMs) {
          // Never submit a partial correction or negation.
          fail(new DOMException('Recording exceeded the utterance limit.', 'RecordingTooLongError'), 'capturing_audio');
        }
      }, 35);
    }

    // One controller owns one button press. A reply may ask a follow-up
    // question, but its audio.listen flag never authorizes microphone access.
    function afterPlayback(warning = "") {
      if (!isActive()) return;
      stop();
      onStatus(warning, answer, true, { warning: Boolean(warning) });
      if (state?.mode === 'ended') onEnd?.();
    }

    async function play(audio, done) {
      const buffer = await context.decodeAudioData(audio);
      if (!isActive()) return;
      // Android may suspend output while the microphone/network turn runs.
      // Scheduling a source in that state succeeds but produces no sound.
      if (context.state !== 'running') {
        await context.resume();
        if (!isActive()) return;
        if (context.state !== 'running') throw new Error('Local audio playback could not resume.');
      }
      player = context.createBufferSource();
      player.buffer = buffer;
      player.connect(context.destination);
      player.onended = () => {
        if (!isActive()) return;
        player = null;
        if (done) done();
        else afterPlayback();
      };
      player.start();
      phase = "speaking";
      onStatus("음성 안내 중", answer);
    }

    function audioUnavailable() {
      // A valid proposal/result remains usable even without an installed local
      // voice. Never label a text fallback as successful audible playback.
      afterPlayback("안내 소리를 재생하지 못했어요. 화면에서 답변을 확인해 주세요.");
    }

    function speakLocal() {
      // Only OS/browser voices explicitly marked local. Never use a remote
      // speech service as an implicit fallback for private condition dialogue.
      const voice = window.speechSynthesis?.getVoices().find(v => v.localService===true && /^ko(?:-|$)/i.test(v.lang));
      if (!voice || !window.SpeechSynthesisUtterance || !answer) return false;
      spoken = new window.SpeechSynthesisUtterance(answer);
      spoken.voice = voice;
      spoken.lang = voice.lang;
      spoken.onstart = () => {
        if (!isActive()) return;
        phase = "speaking";
        onStatus("음성 안내 중", answer);
      };
      spoken.onend = () => {
        if (!isActive()) return;
        spoken = null;
        afterPlayback();
      };
      spoken.onerror = () => {
        if (!isActive()) return;
        spoken = null;
        fail(new DOMException('Local speech playback failed.', 'AudioPlaybackError'), 'playing_audio');
      };
      window.speechSynthesis.speak(spoken);
      return true;
    }

    function handleRecording() {
      if (!isActive()) return;
      // Close the hardware input before transcription, keeping only the
      // output context alive for the answer.
      releaseInput();
      const recording = new Blob(chunks, { type: recorder.mimeType });
      chunks = [];
      if (recording.size) runTurn(recording);
      else {
        stop();
        onStatus("녹음된 소리가 없어요. 마이크를 다시 눌러 주세요.", "", true);
      }
    }

    async function playReply(reply, setStage) {
      const generate = reply.speechTexts?.length && reply.synthesize;
      if (!generate && !reply.speech) {
        if (reply.audio?.local_text) {
          setStage('playing_audio');
          if (speakLocal()) return;
        }
        return reply.speechUnavailable ? audioUnavailable() : afterPlayback();
      }
      const chunks = generate ? reply.speechTexts : [reply.speech];
      for (const [index, chunk] of chunks.entries()) {
        try {
          if (generate) setStage('preparing_audio');
          const audio = generate ? await reply.synthesize(chunk) : chunk;
          if (!isActive()) return;
          setStage('playing_audio');
          if (index === chunks.length - 1) {
            await play(audio);
            return;
          }
          // Only a multi-part summary waits for the previous piece to finish.
          const finished = new Promise(resolve => { finishGeneratedPlayback = resolve; });
          await play(audio, finishGeneratedPlayback);
          await finished;
          if (!isActive()) return;
          finishGeneratedPlayback = null;
        } catch (error) {
          if (!isActive()) return;
          if (error.status === 401 || error.name === 'AbortError' || context.state !== 'running') throw error;
          if (!speakLocal()) audioUnavailable();
          return;
        }
      }
    }

    async function runTurn(recording) {
      answer = "";
      let stage, timeout;
      function setStage(next) {
        if (stage === next || !isActive() || !Object.hasOwn(stageLabels, next)) return;
        // Audio can be queued or decoding before playback actually starts.
        const nextPhase = next === "playing_audio" ? "preparing_audio" : next;
        const changed = phase !== nextPhase;
        phase = nextPhase;
        stage = next;
        clearTimeout(deadline);
        deadline = timeout = setTimeout(() => fail(new DOMException('Voice request timed out.', 'TimeoutError'), stage),
          Math.min(60000, Math.max(1000, turnTimeoutMs)));
        if (changed) onStatus(stageLabels[stage], answer);
      }
      let transcriptShown = false;
      let turnPending = true;
      const publishTranscript = onTranscript ? value => {
        if (!turnPending || !isActive() || transcriptShown || typeof value !== "string" || value.length > 1000) return;
        const text = value.trim();
        if (!text) return;
        transcriptShown = true;
        onTranscript(text);
      } : undefined;
      try {
        setStage('transcribing');
        const reply = await transport({
          action: "utterance", recipeExternalId, cookingSessionId, state, recording, signal: request.signal, apiRequest,
          onStage: next => { if (turnPending) setStage(next); },
          ...(publishTranscript ? { onTranscript: publishTranscript } : {}),
        });
        if (!isActive()) return;
        publishTranscript?.(reply.transcript);
        turnPending = false;
        state = reply.state;
        answer = reply.answer || "";
        if (answer) onReply?.(answer);
        if (isActive()) await playReply(reply, setStage);
      } catch (error) {
        fail(stage === 'playing_audio' ? new DOMException('Audio playback failed.', 'AudioPlaybackError') : error, stage);
      } finally {
        turnPending = false;
        // Interrupted playback may still be unwinding after the next turn
        // starts. It owns only its own deadline, never the next request's.
        if (timeout === deadline) clearTimeout(deadline);
      }
    }

    async function start() {
      if (!isActive() || phase !== 'idle') return;
      try {
        const AudioContext = window.AudioContext || window.webkitAudioContext;
        const mimeType = window.MediaRecorder && formats.find(type => MediaRecorder.isTypeSupported(type));
        if (!AudioContext || !navigator.mediaDevices?.getUserMedia || !mimeType) {
          throw new DOMException("The browser does not support local microphone capture.", "NotFoundError");
        }
        phase = "permission";
        onStatus("마이크 권한 확인 중…", "");
        context = new AudioContext();
        await Promise.all([
          context.resume(),
          navigator.mediaDevices.getUserMedia(microphoneOptions).then(stream => {
            if (isActive()) microphone = stream;
            else stream.getTracks().forEach(track => track.stop());
          }),
        ]);
        if (!isActive()) return;
        recorder = new MediaRecorder(microphone, { mimeType });
        recorder.ondataavailable = event => { if (isActive() && event.data.size) chunks.push(event.data); };
        recorder.onstop = handleRecording;
        recorder.onerror = event => fail(event.error);
        microphone.getAudioTracks().forEach(track => {
          track.onended = () => fail(new DOMException('', 'NotFoundError'), 'capturing_audio');
          track.onmute = () => fail(new DOMException('Microphone input was interrupted.', 'NotReadableError'), 'capturing_audio');
          if (track.muted || track.readyState === 'ended') {
            fail(new DOMException('Microphone input is unavailable.', 'NotReadableError'), 'capturing_audio');
          }
        });
        if (!isActive()) return;
        analyser = context.createAnalyser();
        samples = new Float32Array(analyser.fftSize);
        context.createMediaStreamSource(microphone).connect(analyser);
        listen();
      } catch (error) {
        fail(error);
      }
    }

    return { start, stop, get display() { return { phase }; } };
  };
})();
