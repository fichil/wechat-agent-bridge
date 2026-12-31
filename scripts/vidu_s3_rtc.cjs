// Headless RTC. Receive-only unless explicitly given the synthetic vision fixture.
const { chromium } = require("../apps/web/node_modules/playwright");
const { createHash } = require("node:crypto");
const { createInterface } = require("node:readline");
const { readFileSync } = require("node:fs");

const sdkUrl =
  "https://g.alicdn.com/apsara-media-box/imp-web-rtc/7.1.9/aliyun-rtc-sdk.js";
const sdkHash =
  "8100338351ce622a1d25e26997247e55b09135f458b90e748995b357ce26e376";
const vision = process.argv.includes("--vision-question");

async function syntheticDevices(page) {
  // Only the known Vidu-generated question is eligible for RTC publication.
  const file = process.argv[process.argv.indexOf("--vision-question") + 1];
  const audio = readFileSync(file);
  if (
    createHash("sha256").update(audio).digest("hex") !==
    "bcf7e98fef6e1984564313e4de32133df2f9cc9672bf62148077bc4ed88d427f"
  )
    throw new Error("wrong audio fixture");
  await page.evaluate(async (base64) => {
    const context = new AudioContext({ sampleRate: 48000 });
    await context.resume();
    const question = await context.decodeAudioData(
      Uint8Array.from(atob(base64), (c) => c.charCodeAt(0)).buffer,
    );
    const audioOut = context.createMediaStreamDestination();
    const canvas = document.createElement("canvas");
    canvas.width = 640;
    canvas.height = 480;
    const g = canvas.getContext("2d");
    let item;
    function draw() {
      g.fillStyle = "white";
      g.fillRect(0, 0, 640, 480);
      if (!item) return;
      g.drawImage(item, 80, 0, 480, 480);
    }
    draw();
    const videoOut = canvas.captureStream(12);
    setInterval(draw, 80);
    window.tracks = { audio: 0, video: 0 };
    navigator.mediaDevices.getUserMedia = async (constraints) => {
      const stream = new MediaStream();
      if (constraints.audio) {
        stream.addTrack(audioOut.stream.getAudioTracks()[0].clone());
        window.tracks.audio++;
      }
      if (constraints.video) {
        stream.addTrack(videoOut.getVideoTracks()[0].clone());
        window.tracks.video++;
      }
      return stream;
    };
    window.ask = async ({ jpeg }) => {
      if (
        !window.tracks.audio ||
        !window.tracks.video ||
        context.state !== "running"
      )
        throw new Error("synthetic tracks inactive");
      const first = !item;
      const frame = new Image();
      frame.src = "data:image/jpeg;base64," + jpeg;
      await frame.decode();
      item = frame;
      draw();
      const source = context.createBufferSource();
      source.buffer = question;
      source.connect(audioOut);
      source.start(context.currentTime + (first ? 3.0 : 1.5));
    };
    if (
      context.state !== "running" ||
      question.duration < 2 ||
      !audioOut.stream.active ||
      !videoOut.active
    )
      throw new Error("missing synthetic devices");
  }, audio.toString("base64"));
}

async function main() {
  const response = await fetch(sdkUrl, {
    redirect: "error",
    signal: AbortSignal.timeout(12000),
  });
  const sdk = Buffer.from(await response.arrayBuffer());
  if (
    !response.ok ||
    createHash("sha256").update(sdk).digest("hex") !== sdkHash
  )
    throw new Error("sdk");

  const browser = await chromium.launch({
    channel: "chrome",
    headless: true,
    args: [
      "--mute-audio",
      "--use-fake-device-for-media-stream",
      "--autoplay-policy=no-user-gesture-required",
    ],
    timeout: 12000,
  });
  try {
    const page = await browser.newPage({ permissions: [] });
    const url = "http://127.0.0.1/vidu-synthetic-check";
    await page.route(url, (route) =>
      route.fulfill({ body: "<!doctype html>", contentType: "text/html" }),
    );
    await page.goto(url);
    if (vision) await syntheticDevices(page);
    await page.addScriptTag({ content: sdk.toString("utf8") });
    await page.evaluate(async (publish) => {
      if (!(await window.AliRtcEngine.isSupported()).support)
        throw new Error("unsupported");
      window.AliRtcEngine.setLogLevel(0);
      const rtc = (window.rtc = window.AliRtcEngine.getInstance());
      await rtc.publishLocalAudioStream(publish);
      await rtc.publishLocalVideoStream(publish);
      await rtc.publishLocalScreenShareStream(false);
      await rtc.setDefaultSubscribeAllRemoteAudioStreams(true);
      await rtc.setDefaultSubscribeAllRemoteVideoStreams(false);
    }, vision);
    console.log("ready");
    if (process.argv.includes("--check")) return;
    const lines = createInterface({ input: process.stdin });
    for await (const line of lines) {
      if (line === "stop") break;
      const command = JSON.parse(line);
      if (vision && command.jpeg) {
        await page.evaluate((item) => window.ask(item), command);
        console.log("asking");
        continue;
      }
      await page.evaluate(
        ({ token, user }) => window.rtc.joinChannel(token, user),
        command,
      );
      console.log("joined");
    }
    await page.evaluate(() => window.rtc.leaveChannel());
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  // Never log SDK exceptions, which may contain ephemeral RTC credentials.
  if (process.argv.includes("--check")) console.error(error.message);
  console.log("failed");
  process.exit(1);
});
