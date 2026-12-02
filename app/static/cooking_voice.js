/* Microphone and playback UI for an injected cooking voice API adapter. */
(() => {
  const microphoneOptions = { audio: { echoCancellation: true, noiseSuppression: true } };
  const formats = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus"];

  window.createCookingVoice = function ({
    transport, apiRequest, recipeExternalId, cookingSessionId, onStatus, onEnd, onUnauthorized,
    listenImmediately = false, onError,
  }) {
    const request = new AbortController();
    const isActive = () => !request.signal.aborted;
    let context, microphone, recorder, analyser, samples, timer, timeout, player, state;
    let chunks = [], answer = "";

    function stop() {
      if (!isActive()) return;
      request.abort();
      clearInterval(timer);
      clearTimeout(timeout);
      if (recorder?.state === "recording") recorder.stop();
      player?.disconnect();
      microphone?.getTracks().forEach(track => track.stop());
      if (context && context.state !== "closed") context.close().catch(() => {});
      chunks = [];
    }

    function fail(error) {
      if (!isActive()) return;
      stop();
      if (error?.status === 401) {
        onUnauthorized();
      } else if (onError) {
        onError(error);
      } else if (["NotAllowedError", "SecurityError", "NotFoundError"].includes(error?.name)) {
        onStatus("마이크를 사용할 수 없어요. 권한을 확인하거나 화면의 조리 순서를 이용해 주세요.", "", true);
      } else {
        onStatus("음성 안내를 연결하지 못했어요. 화면의 조리 순서를 이용하거나 다시 시도해 주세요.", "", true);
      }
    }

    function listen() {
      onStatus(state?.mode === "paused" ? "재개 명령 대기 중" : "듣는 중", answer);
      let started = 0, lastSpeech = 0;
      timer = setInterval(() => {
        analyser.getFloatTimeDomainData(samples);
        let energy = 0;
        for (const sample of samples) energy += sample * sample;
        const now = performance.now();
        if (Math.sqrt(energy / samples.length) >= 0.015) {
          lastSpeech = now;
          if (recorder.state === "inactive") {
            try {
              recorder.start();
              started = now;
            } catch (error) {
              fail(error);
            }
          }
        }
        if (recorder.state === "recording" && (now - lastSpeech >= 700 || now - started >= 9000)) {
          clearInterval(timer);
          recorder.stop();
        }
      }, 35);
    }

    function afterPlayback(shouldListen) {
      if (!isActive()) return;
      if (shouldListen) {
        listen();
      } else {
        stop();
        onStatus("음성 안내가 종료되었어요.", answer, true);
      }
    }

    async function play(audio, shouldListen) {
      const buffer = await context.decodeAudioData(audio);
      if (!isActive()) return;
      player = context.createBufferSource();
      player.buffer = buffer;
      player.connect(context.destination);
      player.onended = () => {
        player = null;
        afterPlayback(shouldListen);
      };
      player.start();
      onStatus("음성 안내 중", answer);
    }

    function handleRecording() {
      if (!isActive()) return;
      const recording = new Blob(chunks, { type: recorder.mimeType });
      chunks = [];
      if (recording.size) runTurn("utterance", recording);
      else listen();
    }

    async function runTurn(action, recording) {
      onStatus(action === "start" ? "음성 안내 연결 중…" : "음성을 확인하는 중…", answer);
      timeout = setTimeout(() => fail(new Error("Voice API timed out.")), 20000);
      try {
        const reply = await transport({
          action, recipeExternalId, cookingSessionId, state, recording, signal: request.signal, apiRequest,
        });
        if (!isActive()) return;
        state = reply.state;
        if (state?.mode === "ended") {
          onEnd();
          return;
        }
        answer = reply.answer || "";
        const shouldListen = reply.audio?.listen === true;
        if (reply.speech) await play(reply.speech, shouldListen);
        else afterPlayback(shouldListen);
      } catch (error) {
        fail(error);
      } finally {
        clearTimeout(timeout);
      }
    }

    async function start() {
      try {
        const AudioContext = window.AudioContext || window.webkitAudioContext;
        const mimeType = window.MediaRecorder && formats.find(type => MediaRecorder.isTypeSupported(type));
        if (!AudioContext || !navigator.mediaDevices?.getUserMedia || !mimeType) {
          throw new DOMException("The browser does not support local microphone capture.", "NotFoundError");
        }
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
        microphone.getAudioTracks().forEach(track => { track.onended = () => fail(new DOMException("", "NotFoundError")); });
        analyser = context.createAnalyser();
        samples = new Float32Array(analyser.fftSize);
        context.createMediaStreamSource(microphone).connect(analyser);
        if (listenImmediately) listen();
        else await runTurn("start");
      } catch (error) {
        fail(error);
      }
    }

    return { start, stop };
  };
})();
