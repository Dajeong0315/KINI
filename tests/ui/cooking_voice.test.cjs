const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function harness(voices, transport = async () => ({answer:'어떤 재료를 넣을까요?',state:{mode:'active'},audio:{listen:true,local_text:true}}), options={}) {
  const h={clock:0,speaking:false,status:[],spoken:[],stopped:0,cancelled:0,intervals:new Map(),timeouts:new Map()};
  let id=0;
  const context={AbortController,Blob,DOMException,
    navigator:{mediaDevices:{getUserMedia:async()=>({getTracks:()=>[{stop(){h.stopped++;}}],getAudioTracks:()=>[{}]})}},
    performance:{now:()=>h.clock},
    setInterval:fn=>{const n=++id;h.intervals.set(n,fn);return n;},clearInterval:n=>h.intervals.delete(n),
    setTimeout:(fn,delay)=>{const n=++id;h.timeouts.set(n,{fn,delay});return n;},clearTimeout:n=>h.timeouts.delete(n),
    MediaRecorder:class {
      static isTypeSupported(){return true;}
      constructor(){this.state='inactive';this.mimeType='audio/webm';}
      start(){this.state='recording';}
      stop(){this.state='inactive';this.ondataavailable({data:new Blob(['audio'])});this.onstop();}
    },
    AudioContext:class {
      constructor(){h.context=this;h.resumeCalls=0;}
      state='running';
      async resume(){h.resumeCalls++;this.state='running';}
      async close(){this.state='closed';}
      async decodeAudioData(){return {};}
      createBufferSource(){
        const source={connect(){},disconnect(){},start(){
          assert.equal(h.context.state,'running','playback must not start in a suspended context');
        },stop(){h.audioStopped=(h.audioStopped||0)+1;}};
        h.sources ||= []; h.sources.push(source); return source;
      }
      createMediaStreamSource(){return {connect(){}};}
      createAnalyser(){return {fftSize:8,getFloatTimeDomainData:samples=>samples.fill(h.speaking?.1:0)};}
    },
    speechSynthesis:{getVoices:()=>voices,speak:u=>h.spoken.push(u),cancel:()=>h.cancelled++},
    SpeechSynthesisUtterance:class {constructor(text){this.text=text;}},
  };
  context.window=context;
  vm.createContext(context);
  vm.runInContext(fs.readFileSync('app/static/cooking_voice.js','utf8'),context);
  h.voice=context.createCookingVoice({transport,listenImmediately:true,turnTimeoutMs:60000,
    ...options,onStatus:(...args)=>h.status.push(args),onEnd(){h.ended=true;},onUnauthorized(){},onError:error=>{h.error=error;}});
  h.tick=(milliseconds,speaking)=>{h.clock+=milliseconds;h.speaking=speaking;for(const fn of [...h.intervals.values()])fn();};
  h.record=async()=>{
    h.speaking=true;h.clock=100;for(const fn of [...h.intervals.values()])fn();
    h.speaking=false;h.clock=1000;for(const fn of [...h.intervals.values()])fn();
    await new Promise(resolve=>setImmediate(resolve));
  };
  return h;
}

test('private condition replies use only an explicitly local Korean voice and cancel playback on stop',async()=>{
  const local={lang:'ko-KR',localService:true},remote={lang:'ko-KR',localService:false};
  const h=harness([remote,local]);
  await h.voice.start();await h.record();
  assert.equal(h.spoken.length,1);
  assert.equal(h.spoken[0].voice,local);
  h.voice.stop();
  assert.equal(h.cancelled,1);
  assert.equal(h.stopped,1);
  assert.equal(h.spoken[0].onend,null);
});

test('remote-only voices fall back to the visible question and keep listening without external speech',async()=>{
  const h=harness([{lang:'ko-KR',localService:false}]);
  await h.voice.start();await h.record();
  assert.equal(h.spoken.length,0);
  assert.ok(h.status.some(row=>row[1]==='어떤 재료를 넣을까요?'));
  assert.ok(h.intervals.size>0);
  h.voice.stop();
});

test('a stalled voice turn is bounded and releases microphone resources',async()=>{
  let signal;
  const h=harness([],async turn=>{signal=turn.signal;return new Promise(()=>{});});
  await h.voice.start();await h.record();
  const timeout=[...h.timeouts.values()][0];
  assert.equal(timeout.delay,60000);
  timeout.fn();
  assert.equal(signal.aborted,true);
  assert.equal(h.stopped,1);
  assert.ok(h.error);
});

test('Android server audio plays without a browser voice and sustained interruption preserves dialogue',async()=>{
  const turns=[]; const draft={required_ingredients:['콩'],cook_time_limit_minutes:15};
  const h=harness([],async turn=>{
    turns.push(turn);
    return {answer:'콩을 넣고 15분 이내로 이해했어요.',state:{mode:'active',pending_conditions:draft},
      speech:new ArrayBuffer(12),audio:{listen:true}};
  },{allowInterruption:true});
  await h.voice.start();await h.record();
  assert.equal(h.sources.length,1);
  assert.equal(h.spoken.length,0);
  const staleEnd=h.sources[0].onended;
  for(let index=0;index<6;index++)h.tick(35,true);
  assert.equal(h.audioStopped,1);
  assert.equal(h.stopped,0); // microphone survives interruption
  staleEnd();
  h.tick(750,false);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(turns.length,2);
  assert.equal(turns[1].state.pending_conditions,draft);
  assert.equal(h.sources.length,2);
  assert.equal(h.intervals.size,1); // obsolete playback cannot start another listener
  h.voice.stop();
});

test('short playback noise cannot submit an utterance or confirm a pending draft',async()=>{
  let count=0;
  const h=harness([],async()=>{count++;return {answer:'확인해 주세요',state:{mode:'active'},speech:new ArrayBuffer(8),audio:{listen:true}};},
    {allowInterruption:true});
  await h.voice.start();await h.record();
  h.tick(35,true);h.tick(750,false);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(count,1);
  assert.equal(h.audioStopped||0,0);
  h.voice.stop();
});

test('final confirmation is spoken before ending the microphone session',async()=>{
  const h=harness([],async()=>({answer:'변경한 조건으로 다시 추천했어요',state:{mode:'ended'},
    speech:new ArrayBuffer(8),audio:{listen:false}}));
  await h.voice.start();await h.record();
  assert.equal(h.ended,undefined);
  h.sources[0].onended();
  assert.equal(h.ended,true);
  assert.equal(h.stopped,1);
});

test('server speech resumes Android audio suspended while awaiting the response',async()=>{
  const h=harness([],async()=>{
    h.context.state='suspended';
    return {answer:'20분으로 바꿀까요?',state:{mode:'active'},speech:new ArrayBuffer(8),audio:{listen:true}};
  });
  await h.voice.start();await h.record();
  assert.equal(h.error,undefined);
  assert.equal(h.resumeCalls,2);
  assert.equal(h.sources.length,1);
  assert.ok(h.status.some(row=>row[0]==='음성 안내 중'));
  h.voice.stop();
});

test('stopping while Android audio resumes cannot start stale playback',async()=>{
  let resume;
  const h=harness([],async()=>{
    h.context.state='suspended';
    h.context.resume=()=>new Promise(resolve=>{resume=resolve;});
    return {answer:'확인해 주세요',state:{mode:'active'},speech:new ArrayBuffer(8),audio:{listen:true}};
  });
  await h.voice.start();await h.record();
  h.voice.stop();resume();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.sources?.length||0,0);
  assert.equal(h.stopped,1);
  assert.equal(h.status.some(row=>row[0]==='음성 안내 중'),false);
});

test('blocked audio is reported instead of claiming inaudible speech is playing',async()=>{
  const h=harness([],async()=>{
    h.context.state='suspended';h.context.resume=async()=>{};
    return {answer:'확인해 주세요',state:{mode:'active'},speech:new ArrayBuffer(8),audio:{listen:true}};
  });
  await h.voice.start();await h.record();
  assert.equal(h.error?.name,'AudioPlaybackError');
  assert.equal(h.stopped,1);
  assert.equal(h.status.some(row=>row[0]==='음성 안내 중'),false);
});
