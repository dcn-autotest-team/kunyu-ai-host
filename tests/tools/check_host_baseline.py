"""Run the audible host.html regression in Chromium and capture the observed evidence.

python tests/tools/check_host_baseline.py --out meeting_host/tmp/regression/reference
Requires Playwright and Microsoft Edge. Use the LiveTalking environment to launch
serve_host_baseline.py on port 8011 before running this check.
"""
import argparse
import json
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:8011/host.html?baseline=1")
    parser.add_argument("--save-reference", action="store_true",
                        help="Install this recorded run as the local host.html reference")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", args=["--autoplay-policy=no-user-gesture-required"])
        page = browser.new_page(viewport={"width": 1440, "height": 960})
        page.on("pageerror", lambda error: print("Browser error:", error, flush=True))
        # Record the avatar video and a mix of the WebRTC host and local guest audio.
        page.add_init_script("""window.beginRecording = async () => {
            const ctx = new AudioContext();
            await ctx.resume();
            const mix = ctx.createMediaStreamDestination();
            const host = ctx.createMediaStreamSource(document.querySelector('#audio').srcObject);
            const guest = ctx.createMediaElementSource(document.querySelector('#guestTrack'));
            guest.connect(mix); guest.connect(ctx.destination); host.connect(mix);
            const stream = new MediaStream([...video.srcObject.getVideoTracks(), ...mix.stream.getAudioTracks()]);
            const recorder = new MediaRecorder(stream, {mimeType:'video/webm;codecs=vp8,opus',videoBitsPerSecond:1300000});
            const chunks = [];
            recorder.ondataavailable = e => chunks.push(e.data);
            window.finishRecording = () => new Promise(resolve => {
                recorder.onstop = () => {
                    const a = document.createElement('a');
                    a.download = 'reference.webm'; a.href = URL.createObjectURL(new Blob(chunks,{type:'video/webm'}));
                    a.click(); resolve();
                };
                recorder.stop();
            });
            window.recordingStart = Date.now()/1000;
            recorder.start(1000);
        };""")
        page.goto(args.url)
        page.wait_for_function("document.querySelector('#audio').srcObject && document.querySelector('#video').srcObject",timeout=60000)
        page.evaluate("beginRecording()")
        page.wait_for_function("""() => baselineState.textContent.includes('本轮结束') ||
            baselineState.textContent.includes('未能开始')""", timeout=320000)
        state = page.locator("#baselineState").inner_text()
        print(state, flush=True)
        if "本轮结束" not in state:
            raise RuntimeError(state)
        details = page.locator("#baselineChecks li").all_inner_texts()
        evidence = page.evaluate("""async () => {
            const data = (await (await fetch('/api/host/status')).json()).data;
            const report = await pc.getStats();
            const inbound = [...report.values()].filter(r => r.type === 'inbound-rtp');
            return {guestOffset:data.wav_started_at-window.recordingStart,
                agenda:data.brain.agenda,transcript:data.brain.transcript,host_log:data.brain.host_log,
                video_frames:video.getVideoPlaybackQuality().totalVideoFrames,
                audio_energy:inbound.find(r=>r.kind==='audio')?.totalAudioEnergy,
                guest_seconds:guestTrack.currentTime};
        }""")
        (args.out/"result.json").write_text(json.dumps(dict(summary=state,checks=details,**evidence),ensure_ascii=False,indent=2),encoding="utf-8")
        page.screenshot(path=str(args.out/"page.png"))
        with page.expect_download() as download:
            page.evaluate("finishRecording()")
        download.value.save_as(args.out/"reference.webm")
        if args.save_reference:
            local = Path(__file__).resolve().parents[2]/"web/baseline/local"
            local.mkdir(parents=True, exist_ok=True)
            subprocess.run(["ffmpeg","-y","-loglevel","error","-i",str(args.out/"reference.webm"),
                            "-c:v","libx264","-preset","veryfast","-crf","24","-c:a","aac",
                            "-movflags","+faststart",str(local/"reference.mp4")],check=True)
            (local/"minutes.md").write_text(page.request.get(args.url.split("/host.html")[0]+"/api/host/minutes").text(),encoding="utf-8")
            (local/"result.json").write_bytes((args.out/"result.json").read_bytes())
        browser.close()
        print("\n".join(details), flush=True)
        if "待复核" in "".join(details) or not evidence["audio_energy"] or not evidence["video_frames"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
