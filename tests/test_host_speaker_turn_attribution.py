"""All fixtures here are synthetic; exercising turn attribution must never need a mic or a voice model."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

HOST = Path(__file__).resolve().parents[1] / "web" / "host.html"

NODE = r"""
const fs = require('node:fs'), vm = require('node:vm');
const html = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');
function named(name) {
  const start = html.indexOf('function ' + name + '(');
  const end = html.indexOf('\n}', start);
  if (start === -1 || end === -1) throw Error('Missing ' + name);
  return html.slice(start, end + 2);
}
const context = vm.createContext({console, URLSearchParams});
const setup = `
let _vpPrevSpeaker = null, _vpMeetingKey = 'synthetic-run', _vpDbMeetingKey = 'fixture-session';
const _vpLibrary = [{id:'sample', name:'合成甲'}], _vpSpeakers = new Map(), _vpTurnSpeakers = new Map();
const VP_MIN_TEXT_CHARS=6, VP_CAPTURE_MS=4000, VP_RATE=16000, VP_MIN_PCM_SECONDS=2;
const VP_MATCH_THRESHOLD=.62, VP_AMBIGUOUS_MARGIN=.08, VP_COLORS=['gray'];
let condition='good', posted=[], nextTurn=0;
function vpSaveLabelsSoon(){} function vpRefreshSpeakerNode(){}
function vpEnsureEngine(){return Promise.resolve(condition !== 'engine');}
function vpSliceRecent(){return condition === 'shortAudio' ? [] : new Array(32000);}
function fetch(url, req){posted.push(JSON.parse(req.body)); return Promise.resolve({json:()=>Promise.resolve({code:0})});}
const window={KunyuVoiceprint:{
  extractAveragedEmbedding(){return condition==='failure' ? Promise.reject(new Error('synthetic failure')) :
    Promise.resolve(condition==='noFeature' ? null : [1]);},
  matchSpeaker(){return {id:'sample', name:'合成甲', matched:condition !== 'noMatch',
    score:.90, runnerUpScore:condition==='ambiguous' ? .86 : .55};}
}};
`;
vm.runInContext(setup + ['vpPostSpeakerLabel','vpFallbackSpeaker','vpFinalizeSpeaker','vpIdentifyEntry'].map(named).join('\n'), context);
const run = `(async () => {
  async function turn(text, mode) {
    condition=mode;
    const id=String(++nextTurn), key='utterance-'+id;
    await vpIdentifyEntry({key, turnId:id, text, dbKey:'fixture-session', meetingId:'synthetic-run'});
    return _vpSpeakers.get(key);
  }
  const result={};
  for(const mode of ['short','engine','shortAudio','failure','noFeature','noMatch','ambiguous']){
    await turn('这是一句合成的完整发言。','good');
    posted=[];
    const speaker=await turn(mode==='short'?'好。':'这是一句用来回归的合成观众发言。',mode);
    result[mode]={speaker, posts:posted.slice()};
  }
  posted=[];
  const clear=await turn('这是一句用来确认正向链路的合成发言。','good');
  result.recovered={speaker:clear,posts:posted};
  return result;
})()`;
vm.runInContext(run,context).then(x=>console.log(JSON.stringify(x))).catch(e=>{console.error(e);process.exitCode=1;});
"""


@unittest.skipUnless(shutil.which("node"), "Node is required for the host speaker regression")
class SpeakerTurnAttributionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proc = subprocess.run(["node", "-e", NODE, str(HOST)], capture_output=True,
                              text=True, check=True, timeout=15)
        cls.rows = json.loads(proc.stdout)

    def test_uncertain_turn_cannot_borrow_last_speaker(self):
        for mode in ("short", "engine", "shortAudio", "failure", "noFeature", "noMatch", "ambiguous"):
            with self.subTest(mode=mode):
                row = self.rows[mode]
                self.assertTrue(row["speaker"].get("unknown"))
                self.assertFalse(row["speaker"].get("matched"))
                self.assertNotIn("score", row["speaker"])
                self.assertNotIn("id", row["speaker"])
                self.assertEqual(row["posts"], [])

    def test_clear_match_still_persists_exact_new_turn(self):
        row = self.rows["recovered"]
        self.assertEqual(row["speaker"]["name"], "合成甲")
        self.assertTrue(row["speaker"]["matched"])
        self.assertEqual(len(row["posts"]), 1)
        self.assertEqual(row["posts"][0]["meeting_key"], "fixture-session")
        self.assertEqual(row["posts"][0]["turn_id"], "15")
        self.assertEqual(row["posts"][0]["speaker"]["score"], .90)


EPOCH_DRIVER = r"""
const fs = require('node:fs'), vm = require('node:vm');
const html = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');
function named(name) {
  const marker = 'function '+name+'(';
  let start=html.indexOf(marker); if(start<0)throw Error(name);
  if(html.slice(start-6,start)==='async ') start-=6;
  return html.slice(start,html.indexOf('\n}',start)+2);
}
const context=vm.createContext({console,URLSearchParams,clearTimeout,setTimeout});
const setup=`
let _vpLoaded=true, _vpMeetingKey='', _vpDbMeetingKey='', _vpSynced=false, _vpSeen=new Set();
let _vpSpeakers=new Map(), _vpTurnSpeakers=new Map(), _vpQueue=Promise.resolve(), _vpLabelsTimer=null;
const _vpLibrary=[{id:'X',name:'合成甲'}], _trNodes=[];
const VP_MIN_TEXT_CHARS=6,VP_CAPTURE_MS=4000,VP_RATE=16000,VP_MIN_PCM_SECONDS=2;
const VP_MATCH_THRESHOLD=.62,VP_AMBIGUOUS_MARGIN=.08,VP_COLORS=['gray'],VP_LABEL_PREFIX='test:';
const posted=[], gets=[], stored=new Map(), sessionStorage={
  getItem:k=>stored.get(k)||null,setItem:(k,v)=>stored.set(k,v)};
const pendingReads=new Map();
function vpFetchJson(url){gets.push(url);return new Promise(r=>pendingReads.set(url,r));}
const logNodeKey=(t,text)=>String(t)+'|'+text;
let startEmbedding, unblock;
const entered=()=>new Promise(r=>startEmbedding=r);
function vpEnsureEngine(){return Promise.resolve(true);}
function vpSliceRecent(){return new Array(32000);}
function vpRefreshSpeakerNode(){} function vpResetAudioRing(){} function vpPatchSpeaker(){}
const window={KunyuVoiceprint:{extractAveragedEmbedding(){
  if(startEmbedding){startEmbedding(); startEmbedding=null;}
  return new Promise(r=>unblock=r);
},matchSpeaker(){return {id:'X',name:'合成甲',matched:true,score:.9,runnerUpScore:.3};}}};
function fetch(url,req){posted.push(JSON.parse(req.body));return Promise.resolve({json:()=>Promise.resolve({code:0})});}
`;
vm.runInContext(setup+['vpObserveTranscript','vpLoadLabels','vpApplyTurnLabels','vpPostSpeakerLabel',
  'vpSaveLabels','vpSaveLabelsSoon','vpIdentifyEntry','vpFinalizeSpeaker','vpFallbackSpeaker'].map(named).join('\n'),context);
const flow=`(async () => {
 const scenario=SCENARIO; const tick=()=>Promise.resolve();
 const observe=(id,key,rows=[])=>vpObserveTranscript(rows,id,key);
 const src={turn_id:'1',text:'这是一句完全合成的观众发言。',t:101};
 const local=()=>_vpTurnSpeakers.get('1')?.name||'';
 const seen=()=>_vpSpeakers.get(logNodeKey(src.t,src.text))?.name||'';
 if(scenario==='read'){
   observe('client','DB-A');
   // Same reusable meeting_id and same turn number, but two distinct runs.
   observe('client','DB-B');
   const old=[...pendingReads].find(([k])=>k.includes('DB-A'));
   old[1]([{meeting_key:'DB-A',turn_id:'1',speaker:{name:'旧场归属'}}]); await tick();
   const stale=local();
   const current=[...pendingReads].find(([k])=>k.includes('DB-B'));
   current[1]([{meeting_key:'DB-A',turn_id:'1',speaker:{name:'错误场次'}},
               {meeting_key:'DB-B',turn_id:'2',speaker:{name:'本场归属'}}]);
   await tick(); return {stale,foreign:local(),proper:_vpTurnSpeakers.get('2')?.name};
 }
 const key=['missing','missingOnly'].includes(scenario)?'':'DB-A';
 observe('meeting-A',key);
 const waiting=entered(); observe('meeting-A',key,[src]); await waiting;
 if(scenario==='switch'||scenario==='missing') observe('meeting-B','DB-B',[{...src,t:102}]);
 if(scenario==='reset'){observe('','');observe('meeting-A',key,[{...src,t:102}]);}
 unblock([1]); await _vpQueue; clearTimeout(_vpLabelsTimer);
 return {local:local(),seen:seen(),posts:posted,gets};
})()`.replace('SCENARIO',JSON.stringify(process.argv[2]));
vm.runInContext(flow,context).then(x=>console.log(JSON.stringify(x))).catch(e=>{console.error(e);process.exitCode=1;});
"""


@unittest.skipUnless(shutil.which("node"), "Node is required for the host speaker regression")
class SpeakerRunIsolationTest(unittest.TestCase):
    def scenario(self, mode):
        proc = subprocess.run(["node", "-e", EPOCH_DRIVER, str(HOST), mode],
                              capture_output=True, text=True, check=True, timeout=10)
        return json.loads(proc.stdout)

    def test_inflight_results_do_not_cross_switch_reset_or_reused_turn_number(self):
        for mode in ("switch", "missing", "reset"):
            with self.subTest(mode=mode):
                row = self.scenario(mode)
                self.assertEqual(row["local"], "")
                self.assertEqual(row["seen"], "")
                self.assertEqual(row["posts"], [])

    def test_success_in_the_same_run_still_writes_exact_utterance(self):
        row = self.scenario("same")
        self.assertEqual(row["local"], "合成甲")
        self.assertEqual([(x["meeting_key"], x["meeting_id"], x["turn_id"]) for x in row["posts"]],
                         [("DB-A", "meeting-A", "1")])

    def test_no_unique_run_key_never_loads_or_persists_a_client_wide_identity(self):
        row = self.scenario("missingOnly")
        self.assertEqual(row["gets"], [])
        self.assertEqual(row["posts"], [])

    def test_late_label_reads_are_discarded_and_rows_must_match_exact_run(self):
        row = self.scenario("read")
        self.assertEqual(row, {"stale": "", "foreign": "", "proper": "本场归属"})


if __name__ == "__main__":
    unittest.main()
