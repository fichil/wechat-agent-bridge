// This private, one-use page receives only an ephemeral RTC join token and frames.
const socket = new WebSocket("ws://" + location.host + location.pathname + "rtc");
let rtc, ask;
async function prepare(audio) {
  navigator.mediaDevices.getDisplayMedia = async () => { throw Error(); };
  navigator.mediaDevices.getUserMedia = async () => { throw Error(); };
  if (audio) {
    const ctx = new AudioContext({sampleRate: 48000});
    await ctx.resume();
    const question = await ctx.decodeAudioData(
      Uint8Array.from(atob(audio), c => c.charCodeAt(0)).buffer);
    const mic = ctx.createMediaStreamDestination();
    const canvas = document.createElement("canvas");
    canvas.width = 640;
    canvas.height = 480;
    const g = canvas.getContext("2d");
    let frame, hasVideo, hasAudio;
    function draw() {
      g.fillStyle = "white";
      g.fillRect(0, 0, 640, 480);
      if (frame) {
        const scale = Math.min(640 / frame.width, 480 / frame.height);
        const w = scale * frame.width, h = scale * frame.height;
        g.drawImage(frame, (640-w)/2, (480-h)/2, w, h);
      }
    }
    draw();
    const camera = canvas.captureStream(12);
    setInterval(draw, 80);
    navigator.mediaDevices.getUserMedia = async constraints => {
      const stream = new MediaStream();
      if (constraints.audio) {
        stream.addTrack(mic.stream.getAudioTracks()[0].clone());
        hasAudio = true;
      }
      if (constraints.video) {
        stream.addTrack(camera.getVideoTracks()[0].clone());
        hasVideo = true;
      }
      return stream;
    };
    ask = async jpeg => {
      if (!hasVideo || !hasAudio || ctx.state !== "running") throw Error();
      const next = new Image();
      next.src = "data:image/jpeg;base64," + jpeg;
      await next.decode();
      const lead = frame ? 1.5 : 3;
      frame = next;
      draw();
      const source = ctx.createBufferSource();
      source.buffer = question;
      source.connect(mic);
      source.start(ctx.currentTime + lead);
      return lead + question.duration;
    };
  }
  await new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "./sdk.js";
    script.onload = resolve;
    script.onerror = reject;
    document.head.appendChild(script);
  });
  if (!(await window.AliRtcEngine.isSupported()).support) throw Error();
  window.AliRtcEngine.setLogLevel(0);
  rtc = window.AliRtcEngine.getInstance();
  await rtc.publishLocalAudioStream(!!audio);
  await rtc.publishLocalVideoStream(!!audio);
  await rtc.publishLocalScreenShareStream(false);
  await rtc.setDefaultSubscribeAllRemoteAudioStreams(true);
  await rtc.setDefaultSubscribeAllRemoteVideoStreams(false);
}
socket.onmessage = async event => {
  try {
    const cmd = JSON.parse(event.data);
    switch (cmd.action) {
      case "init": await prepare(cmd.audio); break;
      case "join": await rtc.joinChannel(cmd.token, cmd.user); break;
      case "ask": socket.send("ask:" + await ask(cmd.jpeg)); return;
      case "leave": await rtc.leaveChannel(); break;
      default: throw Error();
    }
    socket.send(cmd.action);
  } catch {
    socket.send("failed");
  }
};
socket.onclose = () => window.close();
