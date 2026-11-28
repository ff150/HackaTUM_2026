// Live pipeline: one WebRTC call through our backend (OpenAI "unified interface"). The browser
// makes the offer, the backend adds the session config + API key and returns OpenAI's answer.
// Audio then flows browser <-> OpenAI directly and streams as it is generated; the student can
// interrupt. Events arrive on the "oai-events" channel. The backend's sideband books the cost.
// The other pipeline (record a question, get the reply as a file) is turnCall.ts.
//
// Note: the data channel carries every server event, including session.created with the
// session's instructions. In baseline (prompt) mode that is the whole case; in controller
// mode only the vague answers and the facts already unlocked. Don't put secrets in either.
import { createLiveSession, endSession, type Mode, type SessionInfo } from "./api";

export type LiveConnection = {
  pc: RTCPeerConnection;
  dc: RTCDataChannel;
  session: SessionInfo;
  send: (event: object) => boolean;
  close: () => void;
};

export async function connectLive(opts: {
  mic: MediaStream;
  params: { case: string; persona: string; mode: Mode };
  accessCode: string;
  audioEl: HTMLAudioElement;
  onRemoteStream: (s: MediaStream) => void;
  onEvent: (e: { type: string; [k: string]: unknown }) => void;
  onState: (state: RTCPeerConnectionState) => void;
  onOpen: () => void;
  onClose: () => void;
}): Promise<LiveConnection> {
  const pc = new RTCPeerConnection();
  pc.onconnectionstatechange = () => opts.onState(pc.connectionState);
  opts.audioEl.removeAttribute("src"); // a reply file left by the turn pipeline

  // Patient audio: the <audio> element plays it (and Chrome needs it there for Web Audio).
  pc.ontrack = (e) => {
    opts.audioEl.srcObject = e.streams[0];
    opts.onRemoteStream(e.streams[0]);
  };

  opts.mic.getAudioTracks().forEach((t) => pc.addTrack(t, opts.mic));

  // "Live" means this channel is open: audio and events actually flow.
  const dc = pc.createDataChannel("oai-events");
  dc.addEventListener("open", () => opts.onOpen());
  dc.addEventListener("close", () => opts.onClose());
  dc.addEventListener("message", (m) => {
    try {
      opts.onEvent(JSON.parse(m.data));
    } catch (err) {
      console.warn("bad event", err);
    }
  });

  let session: SessionInfo | null = null;
  try {
    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    const started = await createLiveSession(offer.sdp ?? "", opts.params, opts.accessCode);
    session = started.session;
    await pc.setRemoteDescription({ type: "answer", sdp: started.answer });
    return {
      pc,
      dc,
      session,
      send: (event) => {
        if (dc.readyState !== "open") return false;
        dc.send(JSON.stringify(event));
        return true;
      },
      close: () => {
        dc.close();
        pc.close();
        opts.audioEl.srcObject = null;
      },
    };
  } catch (err) {
    pc.close();
    if (session) void endSession(session.sessionId); // the backend already started it
    throw err;
  }
}
