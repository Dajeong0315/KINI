const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function harness(){
  const h={now:0,eligible:true,speaking:false,intervals:new Map(),statuses:[],actions:[],tracks:0,transcriptions:0};let id=0;
  const context={Blob,AbortController,atob,DOMException,setTimeout,clearTimeout,performance:{now:()=>h.now},
    Date:class extends Date {static now(){return h.now;}},
    setInterval:fn=>{h.intervals.set(++id,fn);return id;},clearInterval:n=>h.intervals.delete(n),
    navigator:{mediaDevices:{getUserMedia:async()=>{
      h.opened=(h.opened||0)+1;
      const track={stop(){h.tracks++;}};
      return {getTracks:()=>[track],getAudioTracks:()=>[track]};
    }}},
    MediaRecorder:class{static isTypeSupported(){return true;}state='inactive';
      start(){this.state='recording';}stop(){if(this.state!=='recording')return;this.state='inactive';this.ondataavailable({data:new Blob(['audio'])});this.onstop();}},
    AudioContext:class{state='running';async resume(){}async close(){this.state='closed';}async decodeAudioData(){return {};}
      createMediaStreamSource(){return{connect(){}};}createAnalyser(){return{fftSize:8,getFloatTimeDomainData:s=>s.fill(h.speaking?0.1:0)}}
      createBufferSource(){h.source={connect(){},start(){},stop(){}};return h.source;}}
  };
  context.window=context;vm.createContext(context);
  vm.runInContext(fs.readFileSync('app/static/cooking_voice.js','utf8'),context);
  vm.runInContext(fs.readFileSync('app/static/reminder_voice.js','utf8'),context);
  h.voice=context.createReminderVoice({eligible:()=>h.eligible,onStatus:()=>{},onAction:(r,a)=>h.actions.push(a),
    api:{claimReminderVoice:async()=>({claimed:true,claim_id:'claim',audio_base64:'UklGRg==',text:'질문'}),
      reminderVoiceResult:async(r,s)=>h.statuses.push(s),
      transcribeReminderVoice:async()=>{h.transcriptions++;return{action:'record'};}}});
  h.tick=now=>{h.now=now;for(const fn of [...h.intervals.values()])fn();};
  h.reminder={member_id:'p',meal_date:'2026-12-10',meal_slot:'lunch',attempt:1};
  h.start=async()=>{await h.voice.enable();h.pending=h.voice.announce(h.reminder);await flush();h.source.onended();await flush();};
  return h;
}
test('announcing a reminder never asks for the microphone and expires without a tap',async()=>{
  const h=harness();await h.start();h.tick(10000);await h.pending;
  assert.equal(h.transcriptions,0);assert.ok(h.statuses.includes('no_response'));assert.equal(h.opened||0,0);assert.equal(h.tracks,0);
  assert.equal(h.intervals.size,0);await h.voice.stop();
});
test('one microphone tap during the response window records one reply',async()=>{
  const h=harness();await h.start();h.speaking=true;h.tick(9000);
  assert.equal(h.opened||0,0);
  assert.ok(h.voice.handleMic());await flush();
  h.tick(9900);h.tick(11000);
  assert.equal(h.transcriptions,0);h.speaking=false;h.tick(12100);await h.pending;
  assert.equal(h.transcriptions,1);assert.deepEqual(h.actions,['record']);await h.voice.stop();
});
test('starting cooking or changing screens during playback suppresses listening',async()=>{
  const h=harness();await h.voice.enable();const pending=h.voice.announce(h.reminder);await flush();
  h.eligible=false;h.tick(100);await pending;
  assert.equal(h.transcriptions,0);assert.equal(h.tracks,0);assert.ok(h.statuses.includes('suppressed'));
  await h.voice.stop();
});
test('a tap while the reminder is playing cuts playback and listens once',async()=>{
  const h=harness();await h.voice.enable();const pending=h.voice.announce(h.reminder);await flush();
  assert.equal(h.voice.display.phase,'speaking');
  assert.ok(h.voice.handleMic());await flush();
  assert.equal(h.source.onended,null);
  assert.equal(h.voice.display.phase,'listening');
  h.speaking=true;h.tick(50);h.speaking=false;h.tick(960);
  await pending;
  assert.equal(h.transcriptions,1);
  assert.equal(h.opened,1);assert.equal(h.tracks,1);
  assert.equal(h.voice.display.phase,'idle');
  assert.equal(h.intervals.size,0);
  await h.voice.stop();
});
test('explicit stop settles pending playback and releases audio resources',async()=>{
  const h=harness();await h.voice.enable();const pending=h.voice.announce(h.reminder);await flush();
  await h.voice.stop();await pending;assert.equal(h.intervals.size,0);assert.equal(h.transcriptions,0);
});
test('a menu voice interruption releases the microphone and permits the next reminder',async()=>{
  const h=harness();
  await h.start();
  h.voice.handleMic();await flush();
  h.voice.interrupt();
  assert.equal(h.tracks,1);
  await h.pending;
  assert.ok(h.statuses.includes('suppressed'));
  assert.equal(h.transcriptions,0);
  const next=h.voice.announce({...h.reminder,meal_slot:'dinner'});
  await flush();
  h.source.onended();
  await flush();
  h.tick(10000);
  await next;
  assert.ok(h.statuses.includes('no_response'));
  await h.voice.stop();
});
