/* One prompt, ten seconds to start speaking, then one bounded local STT turn. */
(() => {
  window.createReminderVoice = ({api, eligible, onAction, onStatus}) => {
    let context, stream, source, recorder, timer, controller, stopped=false, current=null, finishPlayback;
    const seen = new Set();
    const live = () => !stopped && !controller?.signal.aborted && eligible(current?.member_id);
    const identity = r => `${r.member_id}/${r.meal_date}/${r.meal_slot}/${r.attempt}`;
    function release() {
      clearInterval(timer); timer=null;
      if (recorder?.state === 'recording') recorder.stop();
      stream?.getTracks().forEach(track => track.stop()); stream=null;
      if (source) { source.onended=null; try { source.stop(); } catch {} source=null; }
      finishPlayback?.(false);finishPlayback=null;
    }
    async function result(status) {
      if (current?.claim_id) try { await api.reminderVoiceResult(current,status); } catch {}
    }
    function interrupt() {
      controller?.abort();
      release();
    }
    async function cancel() {
      stopped=true; interrupt();
      await result('suppressed'); current=null;
      if (context?.state !== 'closed') await context?.close();
    }
    async function enable() {
      // A user gesture establishes audio playback and microphone permission.
      context = new (window.AudioContext || window.webkitAudioContext)();
      await context.resume();
      const permission=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true}});
      permission.getTracks().forEach(t=>t.stop());
      onStatus('음성 식사 알림이 켜졌어요. 안내 후 10초 동안 응답을 기다려요.');
    }
    async function announce(reminder) {
      if (stopped || !eligible(reminder.member_id) || current || seen.has(identity(reminder))) return;
      seen.add(identity(reminder)); controller=new AbortController();
      current={...reminder};
      try {
        const reply=await api.claimReminderVoice(reminder,controller.signal);
        if (!reply.claimed) return;
        current={...reminder,claim_id:reply.claim_id};
        if (!live()) { await result('suppressed'); return; }
        const audio=Uint8Array.from(atob(reply.audio_base64),c=>c.charCodeAt(0));
        const buffer=await context.decodeAudioData(audio.buffer);
        if (!live()) { await result('suppressed'); return; }
        onStatus(reply.text);
        const played=await new Promise(resolve=>{
          finishPlayback=resolve;
          source=context.createBufferSource(); source.buffer=buffer; source.connect(context.destination);
          source.onended=()=>{source=null;finishPlayback=null;resolve(true);}; source.start();
          timer=setInterval(()=>{if(!live()){release();resolve(false);}},100);
        });
        clearInterval(timer);
        if (!played || !live()) { await result('suppressed'); return; }
        const waitStart=Date.now();
        void result('played');
        stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true}});
        if (!live()) { await result('suppressed'); return; }
        const analyser=context.createAnalyser(); analyser.fftSize=1024;
        context.createMediaStreamSource(stream).connect(analyser);
        const samples=new Float32Array(analyser.fftSize);
        const type=['audio/webm;codecs=opus','audio/mp4','audio/ogg;codecs=opus'].find(t=>MediaRecorder.isTypeSupported(t));
        if (!type) throw new Error('unsupported_audio');
        recorder=new MediaRecorder(stream,{mimeType:type}); const chunks=[];
        let started=0,quiet=0;
        const capture=await new Promise(resolve=>{
          recorder.ondataavailable=e=>{if(e.data.size)chunks.push(e.data);};
          recorder.onstop=()=>resolve(started ? new Blob(chunks,{type}) : null);
          recorder.onerror=()=>resolve(null); recorder.start();
          onStatus('말씀해 주세요. 10초 안에 말씀이 없으면 마이크를 닫아요.');
          timer=setInterval(()=>{
            if(!live()){started=0;recorder.stop();return;}
            analyser.getFloatTimeDomainData(samples);
            const rms=Math.sqrt(samples.reduce((sum,v)=>sum+v*v,0)/samples.length), now=Date.now();
            if(rms>0.02){started ||= now;quiet=now;}
            if(!started && now-waitStart>=10000)recorder.stop();
            else if(started && now-started>=30000){started=0;recorder.stop();}
            else if(started && now-quiet>=900)recorder.stop();
          },80);
        });
        release();
        if (!capture || !live()) { await result(live()?'no_response':'suppressed'); return; }
        const value=await api.transcribeReminderVoice(current,capture,controller.signal);
        if(live() && value.action) onAction(reminder,value.action);
        else if(live()) onStatus('응답을 확인하지 못했어요. 화면에서 식사 알림을 선택해 주세요.');
      } catch(error) {
        const interrupted = controller.signal.aborted;
        await result(interrupted ? 'suppressed' : 'failed');
        if(!stopped && !interrupted) onStatus('음성 알림을 사용할 수 없어요. 화면의 식사 알림을 확인해 주세요.');
      } finally {release();current=null;}
    }
    return {enable,announce,interrupt,stop:cancel};
  };
})();
