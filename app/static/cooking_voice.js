/* Microphone and playback UI for an injected cooking voice API adapter. */
(() => {
  const microphoneOptions = { audio: { echoCancellation: true, noiseSuppression: true } };
  const formats = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus"];
  const silenceMs = 700, utteranceLimitMs = 9000;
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
    listenImmediately = false, onError,
    turnTimeoutMs = 20000,
    allowInterruption = false, initialState = null,
  }) {
    const request = new AbortController();
    const isActive = () => !request.signal.aborted;
    let context, microphone, recorder, analyser, samples, timer, player, state = initialState;
    let deadline;
    let chunks = [], answer = "";
    let phase = "idle";
    let spoken, finishGeneratedPlayback;
    let speaking = false, playbackEpoch = 0, recordingAccepted = true;

    function cancelOutput() {
      playbackEpoch++;
      speaking = false;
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

    function stop() {
      if (!isActive()) return;
      phase = "idle";
      request.abort();
      clearInterval(timer);
      clearTimeout(deadline);
      if (recorder?.state === "recording") recorder.stop();
      cancelOutput();
      microphone?.getTracks().forEach(track => {
        track.onended = track.onmute = null;
        track.stop();
      });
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
      if (!speaking) {
        phase = "listening";
        onStatus(state?.mode === "paused" ? "재개 명령 대기 중" : "듣는 중", answer);
      }
      if (timer) return;
      let started = 0, lastSpeech = 0, speechSince = 0;
      timer = setInterval(() => {
        analyser.getFloatTimeDomainData(samples);
        let energy = 0;
        for (const sample of samples) energy += sample * sample;
        const now = performance.now();
        if (Math.sqrt(energy / samples.length) >= (speaking ? 0.03 : 0.015)) {
          if (!speechSince || now-lastSpeech>100) speechSince=now;
          lastSpeech = now;
          if (recorder.state === "inactive") {
            try {
              recorder.start();
              started = now;
              recordingAccepted = !speaking;
            } catch (error) {
              fail(error);
            }
          }
          if (speaking && allowInterruption && state?.mode!=='ended' && now-speechSince>=90) {
            recordingAccepted = true;
            cancelOutput();
            phase = "listening";
            onStatus("듣는 중 · 말씀으로 조건을 고쳐 주세요", answer);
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

    function afterPlayback(shouldListen) {
      if (!isActive()) return;
      speaking = false;
      if (recorder?.state === 'recording' && !recordingAccepted) {
        clearInterval(timer); timer = null;
        recorder.stop();
        return;
      }
      if (shouldListen) {
        listen();
      } else {
        stop();
        onStatus("음성 안내가 종료되었어요.", answer, true);
        if (state?.mode === 'ended') onEnd();
      }
    }

    async function play(audio, shouldListen, done) {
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
      const epoch=++playbackEpoch;
      speaking=true;
      player.onended = () => {
        if (epoch!==playbackEpoch || !isActive()) return;
        player = null;
        if (done) done();
        else afterPlayback(shouldListen);
      };
      player.start();
      phase = "speaking";
      onStatus("음성 안내 중", answer);
      if (allowInterruption && shouldListen) listen();
    }

    function audioUnavailable(shouldListen) {
      // A valid proposal/result remains usable even without an installed local
      // voice. Never label a text fallback as successful audible playback.
      afterPlayback(shouldListen);
      if (isActive()) onStatus("안내 소리를 재생하지 못했어요. 화면의 변경안을 확인하고 말씀해 주세요.", answer, false, { warning: true });
    }

    function speakLocal(shouldListen) {
      // Only OS/browser voices explicitly marked local. Never use a remote
      // speech service as an implicit fallback for private condition dialogue.
      const voice = window.speechSynthesis?.getVoices().find(v => v.localService===true && /^ko(?:-|$)/i.test(v.lang));
      if (!voice || !window.SpeechSynthesisUtterance || !answer) return false;
      spoken = new window.SpeechSynthesisUtterance(answer);
      const epoch=++playbackEpoch;
      speaking=true;
      spoken.voice = voice;
      spoken.lang = voice.lang;
      spoken.onstart = () => {
        if (epoch !== playbackEpoch || !isActive()) return;
        phase = "speaking";
        onStatus("음성 안내 중", answer);
      };
      spoken.onend = () => {
        if (epoch!==playbackEpoch || !isActive()) return;
        spoken = null;
        afterPlayback(shouldListen);
      };
      spoken.onerror = () => {
        if (epoch!==playbackEpoch || !isActive()) return;
        spoken = null;
        fail(new DOMException('Local speech playback failed.', 'AudioPlaybackError'), 'playing_audio');
      };
      window.speechSynthesis.speak(spoken);
      if (allowInterruption && shouldListen) listen();
      return true;
    }

    function handleRecording() {
      if (!isActive()) return;
      const recording = new Blob(chunks, { type: recorder.mimeType });
      chunks = [];
      if (recording.size && recordingAccepted) runTurn("utterance", recording);
      else listen();
    }

    async function playReply(reply, setStage) {
      const shouldListen = reply.audio?.listen === true && state?.mode !== 'ended';
      const generate = reply.speechTexts?.length && reply.synthesize;
      if (!generate && !reply.speech) {
        if (reply.audio?.local_text) {
          setStage('playing_audio');
          if (speakLocal(shouldListen)) return;
        }
        return reply.speechUnavailable ? audioUnavailable(shouldListen) : afterPlayback(shouldListen);
      }
      const chunks = generate ? reply.speechTexts : [reply.speech];
      for (const [index, chunk] of chunks.entries()) {
        const epoch = playbackEpoch;
        try {
          if (generate) setStage('preparing_audio');
          const audio = generate ? await reply.synthesize(chunk) : chunk;
          if (!isActive() || epoch !== playbackEpoch) return;
          setStage('playing_audio');
          if (index === chunks.length - 1) {
            await play(audio, shouldListen);
            return;
          }
          // Only a multi-part summary waits for the previous piece to finish.
          const finished = new Promise(resolve => { finishGeneratedPlayback = resolve; });
          await play(audio, shouldListen, finishGeneratedPlayback);
          const playing = playbackEpoch;
          await finished;
          if (!isActive() || playing !== playbackEpoch) return;
          finishGeneratedPlayback = null;
        } catch (error) {
          if (!isActive()) return;
          if (error.status === 401 || error.name === 'AbortError' || context.state !== 'running') throw error;
          if (!speakLocal(shouldListen)) audioUnavailable(shouldListen);
          return;
        }
      }
    }

    async function runTurn(action, recording) {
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
      const publishTranscript = onTranscript && action === "utterance" ? value => {
        if (!turnPending || !isActive() || transcriptShown || typeof value !== "string" || value.length > 1000) return;
        const text = value.trim();
        if (!text) return;
        transcriptShown = true;
        onTranscript(text);
      } : undefined;
      try {
        setStage(action === 'start' ? 'connecting' : 'transcribing');
        const reply = await transport({
          action, recipeExternalId, cookingSessionId, state, recording, signal: request.signal, apiRequest,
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
        if (listenImmediately) listen();
        else await runTurn("start");
      } catch (error) {
        fail(error);
      }
    }

    return { start, stop, get display() { return { phase }; } };
  };
})();
