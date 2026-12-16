const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function harness(voices, transport = async () => ({answer:'어떤 재료를 넣을까요?',state:{mode:'active'},audio:{listen:true,local_text:true}}), options={}) {
  const h={clock:0,speaking:false,status:[],spoken:[],stopped:0,cancelled:0,intervals:new Map(),timeouts:new Map()};
  h.track={stop(){h.stopped++;}};
  let id=0;
  const context={AbortController,Blob,DOMException,
    navigator:{mediaDevices:{getUserMedia:async()=>({getTracks:()=>[h.track],getAudioTracks:()=>[h.track]})}},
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
    ...options,onStatus:(...args)=>h.status.push(args),onEnd(){h.ended=true;},onUnauthorized(){},
    onError(error, stage) { h.error=error; h.failedStage=stage; }});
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
  assert.equal(h.voice.display.phase,'preparing_audio');
  h.spoken[0].onstart();
  assert.equal(h.voice.display.phase,'speaking');
  h.voice.stop();
  assert.equal(h.voice.display.phase,'idle');
  assert.equal(h.cancelled,1);
  assert.equal(h.stopped,1);
  assert.equal(h.spoken[0].onend,null);
});

test('one capture shows the answer before synthesis and stopping drops late audio',async()=>{
  const events=[];
  let release;
  const h=harness([],async packet=>{
    packet.onTranscript('계란 빼줘');
    return {answer:'계란 제외',state:{mode:'active'},audio:{listen:true},speechTexts:['계란 제외'],
      synthesize:()=>new Promise(resolve=>{events.push('합성');release=resolve;})};
  },{onTranscript:text=>events.push(text),onReply:text=>events.push(text)});
  await Promise.all([h.voice.start(),h.voice.start()]);
  assert.equal(h.resumeCalls,1);
  await h.record();
  assert.deepEqual(events,['계란 빼줘','계란 제외','합성']);
  assert.equal(h.voice.display.phase,'preparing_audio');
  h.voice.stop();release(new ArrayBuffer(12));
  await new Promise(done=>setImmediate(done));
  assert.equal(h.sources?.length||0,0);
  assert.equal(h.timeouts.size,0);
});

test('a failed synthesis leaves the recognized draft available without resubmission',async()=>{
  let turns=0;
  const h=harness([],async()=>{turns++;return {answer:'구매 안 함',state:{mode:'active'},
    speechTexts:['구매 안 함'],audio:{listen:true},synthesize:async()=>{throw Error('offline');}};});
  await h.voice.start();await h.record();
  assert.equal(turns,1);
  assert.equal(h.voice.display.phase,'listening');
  assert.match(h.status.at(-1)[0],/소리를 재생하지 못/);
  assert.equal(h.status.at(-1)[1],'구매 안 함');
  h.voice.stop();
});

test('review speech chunks play in order before listening and stop cancels remaining chunks',async()=>{
  const spoken=[];
  const h=harness([],async()=>({answer:'전체 요약',state:{mode:'reviewing'},audio:{listen:true},speechTexts:['첫 부분','다음 부분'],
    synthesize:async text=>{spoken.push(text);return new ArrayBuffer(12);}}));
  await h.voice.start();await h.record();
  assert.deepEqual(spoken,['첫 부분']);
  h.sources[0].onended();await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(spoken,['첫 부분','다음 부분']);
  h.voice.stop();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.stopped,1);
  assert.ok(!h.error);
});

test('a new microphone controller can resume the same structured review',async()=>{
  let seen;
  const initial={mode:'reviewing',capture:{phase:'review',changes:[{ingredient_id:1,quantity:null}]}};
  const h=harness([],async packet=>{seen=packet.state;return {state:initial,audio:{listen:true}};},{initialState:initial});
  await h.voice.start();await h.record();
  assert.equal(seen,initial);
  h.voice.stop();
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
  let request;
  const h=harness([], turn => { request=turn; return new Promise(()=>{}); });
  await h.voice.start();await h.record();
  assert.equal(h.status.at(-1)[0], '음성 인식 중');
  request.onStage('checking_conditions');
  assert.equal(h.status.at(-1)[0], '조건 확인 중');
  assert.equal(h.timeouts.size, 1);
  const timeout=[...h.timeouts.values()][0];
  assert.equal(timeout.delay,60000);
  timeout.fn();
  assert.equal(request.signal.aborted,true);
  assert.equal(h.stopped,1);
  assert.equal(h.error?.name, 'TimeoutError');
  assert.equal(h.failedStage, 'checking_conditions');
  request.onStage('preparing_audio');
  assert.equal(h.status.at(-1)[0], '조건 확인 중');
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
  assert.equal(h.failedStage, 'playing_audio');
  assert.equal(h.stopped,1);
  assert.equal(h.status.some(row=>row[0]==='음성 안내 중'),false);
});

test('cooking displays a transcript returned by the voice adapter', async () => {
  const transcripts = [];
  const h = harness([], async ({ action }) => ({
    answer: '두부를 구워 주세요.', state: { mode: 'active' }, audio: { listen: true },
    transcript: action === 'start' ? '시작 요청의 전사 없음' : ' 두부는 얼마나 구워? ',
  }), { listenImmediately: false, onTranscript: text => transcripts.push(text) });
  await h.voice.start();
  assert.deepEqual(transcripts, []);
  await h.record();
  assert.deepEqual(transcripts, ['두부는 얼마나 구워?']);
  h.voice.stop();
});

test('an adapter can show the transcript before its answer and cannot update it after stop', async () => {
  const transcripts = [];
  let turn;
  let resolve;
  const h = harness([], request => {
    turn = request;
    return new Promise(done => { resolve = done; });
  }, { onTranscript: text => transcripts.push(text) });
  await h.voice.start();
  await h.record();
  turn.onTranscript('20분으로');
  assert.deepEqual(transcripts, ['20분으로']);
  h.voice.stop();
  turn.onTranscript('중지한 뒤 도착한 문장');
  resolve({ transcript: '늦은 문장', state: { mode: 'active' }, audio: { listen: true } });
  await new Promise(done => setImmediate(done));
  assert.deepEqual(transcripts, ['20분으로']);
});

test('muted microphone stops capture and reports the gap without submitting audio',async()=>{
  let calls=0;
  const h=harness([],async()=>{calls++;return {state:{mode:'active'},audio:{listen:true}};});
  await h.voice.start();
  h.tick(35,true);
  assert.equal(typeof h.track.onmute,'function');
  h.track.onmute();
  h.tick(1000,false);
  assert.equal(calls,0);
  assert.equal(h.stopped,1);
  assert.equal(h.failedStage,'capturing_audio');
  assert.equal(h.intervals.size,0);
  assert.equal(h.context.state,'closed');
});

test('a recording cut off by the duration limit cannot apply a partial instruction',async()=>{
  let calls=0;
  const h=harness([],async()=>{calls++;return {state:{mode:'active'},audio:{listen:true}};});
  await h.voice.start();
  h.tick(35,true);
  h.tick(9000,true);
  await new Promise(done=>setImmediate(done));
  assert.equal(calls,0);
  assert.equal(h.error?.name,'RecordingTooLongError');
  assert.equal(h.failedStage,'capturing_audio');
  assert.equal(h.stopped,1);
});

test('interrupting the final review chunk cannot clear the next turn deadline',async()=>{
  let calls=0, pending;
  const h=harness([],async turn=>{
    calls++;
    if(calls===2) {pending=turn;return new Promise(()=>{});}
    return {answer:'요약',state:{mode:'reviewing'},audio:{listen:true},
      speechTexts:['요약'],synthesize:async()=>new ArrayBuffer(8)};
  },{allowInterruption:true});
  await h.voice.start();await h.record();
  // Complete the interrupted recording in the same task, before the old
  // playback promise/finally gets its microtask. Android can queue these events.
  for(let i=0;i<4;i++)h.tick(35,true);
  h.tick(750,false);
  await new Promise(done=>setImmediate(done));
  assert.equal(calls,2);
  assert.equal(h.timeouts.size,1);
  [...h.timeouts.values()][0].fn();
  assert.equal(pending.signal.aborted,true);
  assert.equal(h.error?.name,'TimeoutError');
});

test('an unavailable track at acquisition cannot start an API turn',async()=>{
  let calls=0;
  const h=harness([],async()=>{calls++;},{listenImmediately:false});
  h.track.muted=true;
  await h.voice.start();
  assert.equal(calls,0);
  assert.equal(h.stopped,1);
  assert.equal(h.error?.name,'NotReadableError');
});

test('long silence and repeated turns do not close the session or accumulate timers',async()=>{
  let calls=0;
  const h=harness([],async()=>{calls++;return {state:{mode:'active'},audio:{listen:true}};});
  await h.voice.start();
  h.tick(3600000,false); // simulated elapsed time, not an actual one-hour test
  assert.equal(calls,0);
  assert.equal(h.stopped,0);
  for(let i=0;i<100;i++)await h.record();
  assert.equal(calls,100);
  assert.equal(h.intervals.size,1);
  assert.equal(h.timeouts.size,0);
  h.voice.stop();
  assert.equal(h.intervals.size,0);
  assert.equal(h.timeouts.size,0);
  assert.equal(h.track.onmute,null);
});


test('non-interruptible menu guidance cannot record speaker echo and resumes listening after audio',async()=>{
  let calls=0;
  const h=harness([],async()=>{calls++;return {answer:'20분으로 바꿀까요?',state:{mode:'active'},
    speech:new ArrayBuffer(8),audio:{listen:true}};},{allowInterruption:false});
  await h.voice.start();await h.record();
  for(let i=0;i<30;i++)h.tick(35,true);
  h.tick(750,false);await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls,1);assert.equal(h.audioStopped||0,0);assert.equal(h.intervals.size,0);
  h.sources[0].onended();assert.equal(h.intervals.size,1);
  h.voice.stop();
});

test('speech generation failure keeps the proposal and permits the next spoken turn with a visible warning',async()=>{
  const turns=[],draft={cook_time_limit_minutes:20};
  const h=harness([],async turn=>{turns.push(turn);return {answer:'20분으로 바꿀까요?',
    state:{mode:'active',pending_conditions:draft},audio:{listen:true,local_text:true},speechUnavailable:true};});
  await h.voice.start();await h.record();
  assert.equal(h.error,undefined);assert.equal(h.stopped,0);assert.equal(h.intervals.size,1);
  assert.equal(h.voice.display.phase,'listening');
  assert.match(h.status.at(-1)[0],/소리를 재생하지 못/);
  await h.record();assert.equal(turns[1].state.pending_conditions,draft);
  h.voice.stop();
});

test('invalid server audio uses only local Korean fallback and never reexecutes the turn',async()=>{
  let calls=0;
  const local={lang:'ko-KR',localService:true};
  const h=harness([local],async()=>{calls++;h.context.decodeAudioData=async()=>{throw Error('decode');};
    return {answer:'20분으로 바꿀까요?',state:{mode:'active'},speech:new ArrayBuffer(8),audio:{listen:true}};});
  await h.voice.start();await h.record();
  assert.equal(calls,1);assert.equal(h.spoken.length,1);assert.equal(h.spoken[0].voice,local);
  assert.equal(h.error,undefined);h.voice.stop();
});
