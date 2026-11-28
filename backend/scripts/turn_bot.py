"""Talk to the turn-by-turn pipeline like students would: several interviews at once, real audio.

  cd backend
  .venv\\Scripts\\python.exe scripts\\turn_bot.py --base http://localhost:8000
  .venv\\Scripts\\python.exe scripts\\turn_bot.py --base https://<server> --code <ACCESS_CODE> --repeat 2

Every question of a script in eval/questions.json is spoken with OpenAI TTS (cached in
backend/.turn_bot_cache, so a re-run costs nothing on the student side), resampled to the 16 kHz WAV the
browser sends, and posted to /api/session/{id}/turn/{id}, the same way the browser does. For each reply it
prints where it came from (the answer bank with its entry, or the Realtime model), how long it took and
what it cost. When an interview ends it asks for the rule-based feedback and compares the facts each
question unlocked with what the script expects (the controller's contract).

Costs: the server books its own spend in its budget as usual (about $0.05-0.10 per interview with the
mini Realtime model). The student's voice is paid with OPENAI_API_KEY from the environment or
backend/.env: about a cent for a whole script, once.
"""

from __future__ import annotations

import argparse
import array
import asyncio
import base64
import hashlib
import io
import json
import os
import statistics
import sys
import time
import uuid
import wave
from dataclasses import dataclass, field
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
QUESTIONS = REPO / "eval" / "questions.json"
CACHE = BACKEND / ".turn_bot_cache"
RATE = 16_000  # what /turn accepts: mono 16 kHz 16-bit PCM WAV
DIAGNOSIS = {  # the student's guess sent to /feedback (a correct one, so the score shows the history part)
    "chest_pain_driver": "stable angina", "breathless_after_flight": "pulmonary embolism",
    "burning_chest_after_meals": "GERD", "cough_and_fever": "pneumonia", "fluttering_heart": "atrial fibrillation",
    "recurring_headaches": "migraine with aura", "panic_episodes": "panic disorder",
}


# --- the student's voice ---------------------------------------------------------------------------------------


def openai_key(arg: str | None) -> str:
    if arg:
        return arg
    if os.environ.get("OPENAI_API_KEY"):
        return os.environ["OPENAI_API_KEY"]
    env = BACKEND / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            if k.strip() == "OPENAI_API_KEY" and v.strip():
                return v.strip().strip('"').strip("'")
    sys.exit("The student's voice needs OPENAI_API_KEY (environment, backend/.env or --openai-key).")


def resample(src: array.array, rate_in: int, rate_out: int) -> array.array:
    n = len(src) * rate_out // rate_in
    out = array.array("h", bytes(2 * n))
    step, last = rate_in / rate_out, len(src) - 1
    for i in range(n):
        pos = i * step
        j = int(pos)
        out[i] = src[last] if j >= last else int(src[j] + (src[j + 1] - src[j]) * (pos - j))
    return out


_locks: dict[str, asyncio.Lock] = {}


async def student_wav(client: httpx.AsyncClient, key: str, base_url: str, text: str, voice: str) -> tuple[bytes, bool]:
    """(16 kHz WAV of the question, True if it had to be bought). Parallel interviews buy each clip once."""
    CACHE.mkdir(exist_ok=True)
    path = CACHE / (hashlib.sha1(f"{voice}|{text}".encode()).hexdigest()[:16] + ".wav")
    async with _locks.setdefault(path.name, asyncio.Lock()):
        if path.exists():
            return path.read_bytes(), False
        return await _buy_wav(client, key, base_url, text, voice, path), True


async def _buy_wav(client: httpx.AsyncClient, key: str, base_url: str, text: str, voice: str, path: Path) -> bytes:
    r = await client.post(
        f"{base_url}/v1/audio/speech", headers={"Authorization": f"Bearer {key}"}, timeout=60,
        json={"model": "gpt-4o-mini-tts", "voice": voice, "input": text, "response_format": "pcm",
              "instructions": "A friendly medical student asking a patient one question. Clear and natural, not rushed."},
    )
    r.raise_for_status()
    pcm = array.array("h")
    pcm.frombytes(r.content[: len(r.content) // 2 * 2])
    if sys.byteorder == "big":
        pcm.byteswap()
    pad = array.array("h", bytes(2 * (RATE // 5)))  # 200 ms of silence each side, like the browser's VAD padding
    audio = pad + resample(pcm, 24_000, RATE) + pad
    if sys.byteorder == "big":
        audio.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(audio.tobytes())
    path.write_bytes(buf.getvalue())
    return buf.getvalue()


# --- one interview ------------------------------------------------------------------------------------------------


@dataclass
class Turn:
    asked: str
    expect: list[str] | None  # facts the script says this question unlocks (None: no expectation)
    heard: str = ""
    reply: str = ""
    source: str = ""  # bank | realtime | ignored | none
    entry: str = ""
    ms: int = 0
    usd: float = 0.0
    error: str | None = None
    unlocked: list[str] | None = None  # from the feedback report


@dataclass
class Interview:
    case: str
    persona: str
    script: str
    session: str = ""
    turns: list[Turn] = field(default_factory=list)
    error: str | None = None
    score: dict | None = None
    history: dict | None = None
    volunteered: set[str] = field(default_factory=set)
    bought: int = 0


async def interview(client: httpx.AsyncClient, args, key: str, case: str, persona: str, script: dict,
                    sem: asyncio.Semaphore, n: int) -> Interview:
    iv = Interview(case, persona, script["id"])
    code = {"x-access-code": args.code} if args.code else {}
    async with sem:
        r = await client.post(f"{args.base}/api/session", params={"case": case, "persona": persona, "mode": args.mode},
                              headers={**code, "content-type": "application/json"}, content="{}")
        if r.status_code != 200:
            iv.error = f"could not start: HTTP {r.status_code} {r.text[:300]}"
            return iv
        iv.session = r.json()["sessionId"]
        for q in script["turns"]:
            t = Turn(q["q"], q.get("unlocks"))
            iv.turns.append(t)
            audio, bought = await student_wav(client, key, args.openai_base, q["q"], args.student_voice)
            iv.bought += bought
            t0 = time.perf_counter()
            try:
                r = await client.post(f"{args.base}/api/session/{iv.session}/turn/{uuid.uuid4()}", content=audio,
                                      headers={**code, "content-type": "audio/wav"}, timeout=90)
            except httpx.HTTPError as e:
                t.error = f"{type(e).__name__}: {e}"
                continue
            t.ms = round((time.perf_counter() - t0) * 1000)
            if r.status_code != 200:
                t.error = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code in (402, 404):
                    break
                continue
            data = r.json()
            t.error = data.get("error")
            for e in data.get("events", []):
                kind = e.get("type")
                if kind == "conversation.item.input_audio_transcription.completed":
                    t.heard, t.usd = e.get("transcript", ""), t.usd + (e.get("usd") or 0)
                    if e.get("ignored"):
                        t.source = "ignored"
                elif kind == "response.output_audio_transcript.done":
                    t.reply = e.get("transcript", "")
                elif kind == "response.done":
                    t.usd += e.get("usd") or 0
                    if e.get("source") == "vector_db":
                        t.source, t.entry = "bank", e.get("matched_entry_id", "")
                    elif not t.source:
                        t.source = "realtime"
            t.source = t.source or "none"
            if args.save_audio and data.get("audio"):
                out = Path(args.save_audio)
                out.mkdir(parents=True, exist_ok=True)
                name = f"{case}_{persona}_{n}_{len(iv.turns):02d}_{t.source}.wav"
                (out / name).write_bytes(base64.b64decode(data["audio"]))
            if args.gap:
                await asyncio.sleep(args.gap)
        await client.post(f"{args.base}/api/session/{iv.session}/end", headers=code)
        guess = [args.diagnosis or DIAGNOSIS.get(case, "")]
        r = await client.post(f"{args.base}/api/session/{iv.session}/feedback", headers=code,
                              json={"diagnosis": [g for g in guess if g]})
        if r.status_code == 200:
            report = r.json()
            iv.score, iv.history = report["score"], report["history"]
            iv.volunteered = {f["id"] for f in report["facts"] if f["volunteered"]}
            spoken = [x for x in report["transcript"] if x.get("student")]
            for t in iv.turns:  # match by the transcribed text: the report has the server's view of each turn
                hit = next((x for x in spoken if x["student"].strip() == t.heard.strip()), None)
                if hit is not None:
                    t.unlocked = hit.get("unlocked") or []
                    spoken.remove(hit)
        else:
            iv.error = f"feedback: HTTP {r.status_code} {r.text[:200]}"
    return iv


# --- printing -----------------------------------------------------------------------------------------------------


def check(t: Turn, volunteered: set[str]) -> str:
    if t.expect is None or t.unlocked is None:
        return ""
    want, got = set(t.expect) - volunteered, set(t.unlocked) - volunteered
    return "ok" if want == got else f"DIFF expected {sorted(want) or '-'} got {sorted(got) or '-'}"


def show(iv: Interview, n: int) -> None:
    print(f"\n=== {iv.case} / {iv.persona} #{n}  script {iv.script}  session {iv.session or '-'}")
    if iv.error and not iv.turns:
        print(f"    !! {iv.error}")
        return
    for i, t in enumerate(iv.turns, 1):
        print(f"{i:3}. Q  {t.asked}")
        if t.heard and t.heard.strip().rstrip("?.!").lower() != t.asked.strip().rstrip("?.!").lower():
            print(f"       (heard: {t.heard})")
        if t.reply:
            print(f"     A  {t.reply}")
        where = f"bank {t.entry}" if t.source == "bank" else t.source
        facts = "" if t.unlocked is None else f" | unlocked: {', '.join(t.unlocked) or '-'}"
        verdict = check(t, iv.volunteered)
        print(f"        [{where} | {t.ms} ms | ${t.usd:.4f}{facts}]" + (f"  {verdict}" if verdict and verdict != "ok" else ""))
        if t.error:
            print(f"        !! {t.error}")
    if iv.score:
        h = iv.history or {}
        print(f"    score {iv.score['total']}/{iv.score['max']}  (history {iv.score['history']}, diagnosis {iv.score['diagnosis']}, "
              f"communication {iv.score['communication']})  facts {h.get('found')}/{h.get('total')}, "
              f"red flags {h.get('red_flags_found')}/{h.get('red_flags_total')}")
    if iv.error:
        print(f"    !! {iv.error}")


def p50(xs: list[int]) -> str:
    return f"{statistics.median(xs):.0f} ms" if xs else "-"


def summary(ivs: list[Interview]) -> None:
    print("\n=== summary")
    print(f"{'persona':<16}{'turns':>6}{'bank':>6}{'rt':>5}{'err':>5}{'diff':>6}  {'p50 bank':>10}{'p50 rt':>10}  {'score':>6}  {'$':>7}")
    all_turns: list[Turn] = []
    for iv in ivs:
        ts = iv.turns
        all_turns += ts
        bank = [t.ms for t in ts if t.source == "bank" and not t.error]
        rt = [t.ms for t in ts if t.source == "realtime" and not t.error]
        diffs = sum(1 for t in ts if check(t, iv.volunteered) not in ("", "ok"))
        errs = sum(1 for t in ts if t.error) + (1 if iv.error else 0)
        score = f"{iv.score['total']}" if iv.score else "-"
        print(f"{iv.persona:<16}{len(ts):>6}{len(bank):>6}{len(rt):>5}{errs:>5}{diffs:>6}  {p50(bank):>10}{p50(rt):>10}  {score:>6}  {sum(t.usd for t in ts):>7.4f}")
    n_bank = sum(1 for t in all_turns if t.source == "bank")
    print(f"\n{len(all_turns)} turns, {n_bank} from the answer bank, server spend ${sum(t.usd for t in all_turns):.4f}, "
          f"student voice: {sum(iv.bought for iv in ivs)} new TTS clips")
    if all_turns and n_bank == 0:
        print("No reply came from the answer bank. On the server: ANSWER_ENGINE=1, the engine requirements installed, the "
              "models fetched and the banks ingested (backend/vector-retrival: scripts/fetch_models.py, "
              "scripts/ingest_cases.py --path .qdrant_data, with the server stopped), then restart; the server log says "
              "'answer engine ready: N bank(s) ingested'. scripts/engine_check.py shows why the engine misses. "
              "Only cough_and_fever has banks.")


# --- main -----------------------------------------------------------------------------------------------------------


def pick_script(bank: dict, case: str, wanted: str | None) -> dict:
    scripts = [s for s in bank["scripts"] if s.get("case", bank["case"]) == case and not s.get("independent")]
    if wanted:
        found = next((s for s in bank["scripts"] if s["id"] == wanted), None)
        if found is None:
            sys.exit(f"no script {wanted!r}; for {case}: {', '.join(s['id'] for s in scripts)}")
        if found.get("independent"):
            sys.exit(f"{wanted!r} asks each question on a fresh patient; pick a script that is asked in order")
        return found
    if not scripts:
        sys.exit(f"no script for case {case!r} in {QUESTIONS.name}; use --ask")
    return max(scripts, key=lambda s: len(s["turns"]))


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://localhost:8000", help="the VIP server")
    ap.add_argument("--code", default=os.environ.get("ACCESS_CODE"), help="the server's access code, if it has one")
    ap.add_argument("--case", default="cough_and_fever")
    ap.add_argument("--personas", nargs="*", help="default: every persona of the case")
    ap.add_argument("--script", help="a script id from eval/questions.json (default: the case's longest)")
    ap.add_argument("--ask", action="append", help="your own question, in order (repeat the flag); replaces the script")
    ap.add_argument("--repeat", type=int, default=1, help="interviews per persona")
    ap.add_argument("--parallel", type=int, default=3, help="interviews at the same time")
    ap.add_argument("--mode", default="controller")
    ap.add_argument("--diagnosis", help="the student's guess for the feedback (default: the right one)")
    ap.add_argument("--student-voice", default="alloy")
    ap.add_argument("--gap", type=float, default=0.0, help="seconds between questions")
    ap.add_argument("--save-audio", help="folder for the patient's replies as WAV files (listen to bank vs Realtime)")
    ap.add_argument("--openai-key")
    ap.add_argument("--openai-base", default=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com"))
    args = ap.parse_args()
    args.base = args.base.rstrip("/")
    sys.stdout.reconfigure(errors="replace")  # a curly quote in a reply must not crash a redirected run
    key = openai_key(args.openai_key)

    async with httpx.AsyncClient(timeout=30) as client:
        health = (await client.get(f"{args.base}/api/health")).json()
        if "turn" not in health.get("pipelines", []):
            sys.exit(f"The server doesn't allow the turn pipeline (pipelines: {health.get('pipelines')}). "
                     "Set ALLOWED_PIPELINES=live,turn and restart.")
        config = (await client.get(f"{args.base}/api/config")).json()
        if config.get("access_code_required") and not args.code:
            sys.exit("This server needs its access code: --code <ACCESS_CODE>")
        case = next((c for c in config["cases"] if c["id"] == args.case), None)
        if case is None:
            sys.exit(f"no case {args.case!r} on the server: {', '.join(c['id'] for c in config['cases'])}")
        personas = args.personas or [p["id"] for p in case["personas"]]
        if args.ask:
            script = {"id": "custom", "turns": [{"q": q} for q in args.ask]}
        else:
            script = pick_script(json.loads(QUESTIONS.read_text(encoding="utf-8")), args.case, args.script)
        print(f"server {args.base}: model {health.get('model')}, mode {args.mode}, pipelines {health.get('pipelines')}")
        print(f"{args.case}: {len(personas)} persona(s) x {args.repeat}, script {script['id']} ({len(script['turns'])} questions), "
              f"{args.parallel} at a time")

        sem = asyncio.Semaphore(max(1, args.parallel))
        jobs = [(p, n) for n in range(1, args.repeat + 1) for p in personas]

        async def run(p: str, n: int) -> Interview:
            try:
                iv = await interview(client, args, key, args.case, p, script, sem, n)
            except Exception as e:  # one broken interview must not hide the others
                iv = Interview(args.case, p, script["id"], error=f"{type(e).__name__}: {str(e)[:300]}")
            show(iv, n)  # printed as each interview ends, so the parallel ones don't interleave
            return iv

        ivs = await asyncio.gather(*(run(p, n) for p, n in jobs))
    summary(list(ivs))


if __name__ == "__main__":
    asyncio.run(main())
