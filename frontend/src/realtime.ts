// WebRTC connection through our backend (OpenAI "unified interface"): the browser makes the
// offer, the backend adds the session config + API key and returns OpenAI's answer.
// Audio then flows browser <-> OpenAI directly; events arrive on the "oai-events" channel.
//
// Note: the data channel carries every server event, including session.created with the
// session's instructions. In baseline (prompt) mode that is the whole case; in controller
// mode only the vague answers and the facts already unlocked. Don't put secrets in either.
import { createSession, endSession, type Mode, type SessionInfo } from "./api";

export type RealtimeConnection = {
  pc: RTCPeerConnection;
  dc: RTCDataChannel;
  session: SessionInfo;
  send: (event: object) => boolean;
  close: () => void;
};

export async function connect(opts: {
  mic: MediaStream;
  params: { case: string; persona: string; mode: Mode };
  accessCode: string;
  audioEl: HTMLAudioElement;
  onRemoteStream: (s: MediaStream) => void;
  onEvent: (e: { type: string; [k: string]: unknown }) => void;
  onState: (state: RTCPeerConnectionState) => void;
  onOpen: () => void;
  onClose: () => void;
}): Promise<RealtimeConnection> {
  const pc = new RTCPeerConnection();
  pc.onconnectionstatechange = () => opts.onState(pc.connectionState);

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
    session = await createSession(offer.sdp ?? "", opts.params, opts.accessCode);
    await pc.setRemoteDescription({ type: "answer", sdp: session.answer });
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
      },
    };
  } catch (err) {
    pc.close();
    if (session) void endSession(session.sessionId); // the backend already started it
    throw err;
  }
}
