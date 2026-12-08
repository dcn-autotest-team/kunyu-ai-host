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


if __name__ == "__main__":
    unittest.main()
