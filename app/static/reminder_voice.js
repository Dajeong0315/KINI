/* A reminder may play on its own. Only a tap on the microphone can answer it. */
(() => {
  window.createReminderVoice = ({api, eligible, onAction, onStatus, onPhase}) => {
    let context, source, controller, current, capture, timer, finish, stopped = false;
    let phase = 'idle';
    const seen = new Set();
    const live = () => !stopped && current && !controller.signal.aborted && eligible(current.member_id);
    const identity = r => `${r.member_id}/${r.meal_date}/${r.meal_slot}/${r.attempt}`;
    function setPhase(next) {
      phase = next;
      onPhase?.();
    }
    function silence() {
      if (!source) return;
      source.onended = null;
      try { source.stop(); } catch {}
      source = null;
    }
    function interrupt() {
      controller?.abort();
      silence();
      capture?.stop();
      finish?.('suppressed');
      setPhase('idle');
    }
    async function cancel() {
      stopped = true;
      interrupt();
      if (context?.state !== 'closed') await context?.close();
    }
    async function enable() {
      context = new (window.AudioContext || window.webkitAudioContext)();
      await context.resume();
      onStatus('음성 식사 알림이 켜졌어요. 답하려면 마이크를 눌러 주세요.');
    }
    function handleMic() {
      if (phase === 'idle' || !live()) return false;
      if (capture) {
        if (phase === 'listening' || phase === 'permission') interrupt();
        return true;
      }
      silence();
      capture = window.createCookingVoice({
        silenceMs: 900, utteranceLimitMs: 30000,
        async transport({recording, signal}) {
          if (!live()) return {};
          const value = await api.transcribeReminderVoice(current, recording, signal);
          if (!signal.aborted && live()) {
            finish('received');
            if (value.action) onAction(current, value.action);
            else onStatus('응답을 확인하지 못했어요. 화면에서 식사 알림을 선택해 주세요.');
          }
          return {};
        },
        onStatus(message, _, done) {
          if (done) {
            if (message) onStatus(message);
            finish?.('no_response');
          } else {
            setPhase(capture.display.phase);
            onStatus(message);
          }
        },
        onError() { finish?.('failed'); },
        onUnauthorized() { finish?.('failed'); },
      });
      capture.start();
      return true;
    }
    async function announce(reminder) {
      if (stopped || !eligible(reminder.member_id) || current || seen.has(identity(reminder))) return;
      seen.add(identity(reminder));
      controller = new AbortController();
      current = {...reminder};
      const result = async status => {
        if (current?.claim_id) try { await api.reminderVoiceResult(current, status); } catch {}
      };
      try {
        const reply = await api.claimReminderVoice(reminder, controller.signal);
        if (!reply.claimed) return;
        current = {...reminder, claim_id:reply.claim_id};
        if (!live()) return await result('suppressed');
        const audio = Uint8Array.from(atob(reply.audio_base64), c => c.charCodeAt(0));
        const buffer = await context.decodeAudioData(audio.buffer);
        if (!live()) return await result('suppressed');
        onStatus(reply.text);
        const outcome = await new Promise(resolve => {
          finish = resolve;
          let waitStart;
          source = context.createBufferSource();
          source.buffer = buffer;
          source.connect(context.destination);
          source.onended = () => {
            source = null;
            waitStart = Date.now();
            setPhase('reminder');
            void result('played');
          };
          setPhase('speaking');
          source.start();
          timer = setInterval(() => {
            if (!live()) interrupt();
            else if (!capture && waitStart !== undefined && Date.now() - waitStart >= 10000)
              resolve('no_response');
          }, 100);
        });
        // The transcription endpoint records 'received' for the same claim.
        if (outcome !== 'received') await result(outcome);
        if (outcome === 'failed') onStatus('음성 알림에 답하지 못했어요. 화면에서 확인해 주세요.');
      } catch {
        await result(live() ? 'failed' : 'suppressed');
        if (live()) onStatus('음성 알림을 사용할 수 없어요. 화면에서 확인해 주세요.');
      } finally {
        clearInterval(timer);
        silence();
        capture?.stop();
        capture = finish = current = null;
        setPhase('idle');
      }
    }
    return {enable, announce, interrupt, handleMic, stop:cancel, get display() { return {phase}; }};
  };
})();
