"""The AI side: llama.cpp server management (one model in RAM at a time, switched by profile), streaming chat, vision snapshots,
and the voice pipeline (whisper.cpp for speech-to-text, piper for text-to-speech)."""
import http.client, os, re, json, time, base64, threading, subprocess, tempfile, wave, shlex, urllib.request, urllib.error
from core import expand
from bimo import BimoFeed


class Brain:
    def __init__(self, cfg, state, on_reply=None, av=None):
        self.av = av; self.cfg = cfg; self.state = state; self.on_reply = on_reply or (lambda text, final: None)
        self.proc = None; self.profile = None; self.history = []; self.lock = threading.Lock()
        self.feed = BimoFeed(cfg, state)                                  # every answered ask goes to BIMO's memory and dataset

    # ---- server / profiles
    def _prof(self): return self.cfg["ai"]["profiles"].get(self.profile or "", {})
    def _endpoint(self): return str(self._prof().get("endpoint") or self.cfg["ai"]["endpoint"]).rstrip("/")
    def _headers(self):
        h = {"Content-Type": "application/json"}
        if self._prof().get("api_key"): h["Authorization"] = "Bearer " + str(self._prof()["api_key"])
        return h
    def _alive(self):
        remote = bool(self._prof().get("endpoint"))                       # a profile with its own endpoint = a server elsewhere (home PC over Tailscale)
        try: return urllib.request.urlopen(urllib.request.Request(self._endpoint() + ("/v1/models" if remote else "/health"), headers=self._headers()), timeout=4 if remote else 1.5).status == 200
        except Exception: return False

    def set_profile(self, name):
        ai = self.cfg["ai"]; prof = ai["profiles"].get(name)
        if not prof: self.state.set("ui.toast", ("no profile " + name, time.time())); return False
        if prof.get("endpoint"):                                          # the model runs elsewhere (home PC over Tailscale): nothing to start here
            with self.lock:
                self.profile = name; self.history = []; self.stop_server()   # free the RAM
                self.state.update("ai", {"profile": name, "model_name": "%s @ %s" % (prof.get("model", "default"), prof["endpoint"].split("//")[-1]), "status": "loading"})
            if self._alive(): self.state.set("ai.status", "ready"); return True
            self.state.set("ai.status", "offline"); self.state.set("ai.error", "cannot reach " + prof["endpoint"])
            fb = prof.get("fallback")
            if fb and fb != name: self.state.set("ui.toast", ("home PC unreachable - using " + fb, time.time())); return self.set_profile(fb)
            return False
        with self.lock:
            self.profile = name; self.history = []
            self.state.update("ai", {"profile": name, "model_name": os.path.basename(prof.get("model", "")), "status": "loading"})
            if not ai.get("manage_server", True):
                self.state.set("ai.status", "ready" if self._alive() else "offline"); return True
            self.stop_server()
            model = os.path.expanduser(prof["model"]); binary = os.path.expanduser(ai["server_bin"])
            if not os.path.exists(binary) or not os.path.exists(model):
                self.state.set("ai.status", "offline"); self.state.set("ai.error", "missing " + (binary if not os.path.exists(binary) else model)); return False
            port = ai["endpoint"].rsplit(":", 1)[-1].strip("/")
            cmd = [binary, "-m", model, "-c", str(prof.get("ctx", 4096)), "-t", str(ai.get("threads", 4)), "--host", "127.0.0.1", "--port", port]
            if prof.get("mmproj"): cmd += ["--mmproj", os.path.expanduser(prof["mmproj"])]
            cmd += shlex.split(str(prof.get("args", "")))
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(180):                                              # a cold model load from eMMC takes a while
            if self._alive(): self.state.set("ai.status", "ready"); return True
            if self.proc.poll() is not None: break
            time.sleep(1)
        self.state.set("ai.status", "offline"); self.state.set("ai.error", "llama-server did not come up"); return False

    def stop_server(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try: self.proc.wait(10)
            except subprocess.TimeoutExpired: self.proc.kill()
        self.proc = None

    def new_chat(self): self.history = []; self.state.chat_clear(); self.state.set("ui.toast", ("new conversation", time.time()))

    # ---- chat
    def _system(self):
        prof = self.cfg["ai"]["profiles"].get(self.profile or "", {}); text = prof.get("system", "")
        if self.cfg["ai"].get("context_from_sensors"):
            s = self.state.snapshot()
            try:                                                         # the board's clock is UTC: say the owner's local time (ui.timezone)
                import datetime, zoneinfo
                now = datetime.datetime.now(zoneinfo.ZoneInfo(str(self.cfg["ui"].get("timezone") or "UTC")))
            except Exception: now = datetime.datetime.now()
            bits = [now.strftime("local time %H:%M, %A %d %B %Y")]
            us = str(self.cfg["ui"].get("units", "us")).lower() != "metric"
            if "temperature" in s["thermo"]: bits.append(("air %.1f F" % s["thermo"].get("temperature_f", 0) if us else "air %.1f C" % s["thermo"]["temperature"]) + ", %.0f%% RH" % s["thermo"].get("humidity", 0))
            if s["gps"].get("fix", 0) > 0: bits.append("GPS %.5f,%.5f alt " % (s["gps"]["lat"], s["gps"]["lon"]) + ("%.0f ft" % s["gps"].get("alt_ft", 0) if us else "%.0f m" % s["gps"].get("alt", 0)))
            if us: bits.append("the user uses US units (Fahrenheit, feet, miles, mph)")
            text += "\nDevice context: " + "; ".join(bits) + "."
        return text

    def ask(self, prompt, image_jpeg=None):
        """blocking; streams into the chat log and on_reply(text, final). Returns the full reply."""
        if self.profile is None: self.set_profile(self.cfg["ai"]["default_profile"])
        self.state.chat_add("user", prompt + (" [image]" if image_jpeg else "")); self.state.chat_add("assistant", "…")
        if not self._alive():
            msg = "The model server is offline (%s)." % self.state.get("ai.error", "not started"); self.state.chat_update_last(msg); self.on_reply(msg, True); return msg
        content = prompt if not image_jpeg else [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode()}}]
        msgs = [{"role": "system", "content": self._system()}] + self.history[-12:] + [{"role": "user", "content": content}]
        payload = {"messages": msgs, "stream": True, "max_tokens": self._prof().get("max_tokens", self.cfg["ai"].get("max_tokens", 384)), "temperature": 0.4}
        if self._prof().get("model") and self._prof().get("endpoint"): payload["model"] = self._prof()["model"]
        native = self._prof().get("think") is False                       # Ollama's own API: the only way to switch a thinking model's reasoning off
        if native:
            payload = {"model": payload.get("model"), "messages": msgs, "stream": True, "think": False,
                       "options": {"num_predict": payload["max_tokens"], "temperature": payload["temperature"]}}
        req = urllib.request.Request(self._endpoint() + ("/api/chat" if native else "/v1/chat/completions"), json.dumps(payload).encode(), self._headers())
        self.state.set("ai.status", "thinking"); text = ""; t0 = time.time(); n = 0; last_push = 0
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if native:
                        if not line: continue
                        delta = (json.loads(line).get("message") or {}).get("content") or ""
                    else:
                        if not line.startswith("data:") or line.endswith("[DONE]"): continue
                        delta = json.loads(line[5:])["choices"][0].get("delta", {}).get("content") or ""
                    if not delta: continue
                    text += delta; n += 1; self.state.chat_update_last(text); self.state.set("ai.tokens_per_s", n / max(0.2, time.time() - t0))
                    if time.time() - last_push > 1.0: last_push = time.time(); self.on_reply(text, False)
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, KeyError) as e: text = text or "Model error: %s" % e
        text = re.sub(r"(?s)<think>.*?</think>\s*", "", text).strip() or text.strip()     # reasoning models: keep the answer, drop the thinking
        self.state.chat_update_last(text); self.state.set("ai.status", "ready")
        self.history += [{"role": "user", "content": prompt}, {"role": "assistant", "content": text}]
        if not image_jpeg: self.feed.record(prompt, text, speaker=str(self.cfg.get("bimo", {}).get("speaker") or ""))
        self.on_reply(text, True); return text

    def snapshot(self, prompt):
        out = os.path.join(tempfile.gettempdir(), "deck_snapshot.jpg")
        try:
            if self.av is not None and self.av.online: self.av.jpeg(); time.sleep(0.4); data = self.av.jpeg()      # the second frame has settled exposure
            else: subprocess.run(expand(self.cfg["vision"]["capture"]).replace("{out}", out), shell=True, timeout=20, check=True); data = open(out, "rb").read()
        except Exception as e: self.state.chat_add("system", "camera capture failed: %s" % e); return ""
        if "mmproj" not in self._prof() and not self._prof().get("vision"): self.set_profile(self.cfg["ai"].get("vision_profile", "vision"))
        return self.ask(prompt or "Describe this image.", data)


class Voice:
    def __init__(self, cfg, state, av=None):
        self.cfg = cfg; self.state = state; self.av = av; self.player = None; self.lock = threading.Lock(); self.piper = None; self.cancel = False
        self.whisper = None
        threading.Thread(target=self._load_piper, daemon=True).start(); threading.Thread(target=self._load_whisper, daemon=True).start()

    def _load_piper(self):
        """keep the piper voice in memory: starting the engine costs ~10 s, a sentence afterwards about as long as it takes to say it"""
        path = os.path.expanduser(str(self.cfg["voice"].get("piper_model") or ""))
        if not path or not os.path.exists(path): self.state.set("voice.engine", "command"); return
        try:
            from piper import PiperVoice
            self.piper = PiperVoice.load(path); self.state.set("voice.engine", "piper (in memory)")
        except Exception as e: self.state.set("voice.engine", "command"); self.state.set("voice.error", "piper: %s" % e)

    def _load_whisper(self):
        """speech-to-text in memory as well (pip package faster-whisper; the model is fetched on first use into ~/models/whisper)"""
        name = self.cfg["voice"].get("whisper_model")
        if not name: self.state.set("voice.stt", "command"); return
        try:
            from faster_whisper import WhisperModel
            self.whisper = WhisperModel(str(name), device="cpu", compute_type="int8", cpu_threads=int(self.cfg["ai"].get("threads", 4)), download_root=os.path.expanduser("~/models/whisper"))
            self.state.set("voice.stt", "faster-whisper %s (in memory)" % name)
        except Exception as e: self.state.set("voice.stt", "command"); self.state.set("voice.error", "whisper: %s" % e)

    def _synthesize(self, text, path):
        url = str(self.cfg["voice"].get("tts_url") or "")
        if url:                                                              # BIMO's own voice (Kokoro on the home PC): the same voice everywhere
            try:
                body = json.dumps({"text": text[:600], "voice": self.cfg["voice"].get("tts_voice") or "bm_george", "speed": float(self.cfg["voice"].get("tts_speed") or 1.0)}).encode()
                with urllib.request.urlopen(urllib.request.Request(url, body, {"Content-Type": "application/json"}), timeout=20) as r: wav = r.read()
                if wav[:4] == b"RIFF":
                    with open(path, "wb") as f: f.write(wav)
                    self.state.set("voice.engine", "kokoro @ " + url.split("//")[-1].split("/")[0]); return
            except Exception as e: self.state.set("voice.error", "tts_url: %s" % str(e)[:80])
        if self.piper is not None:
            with wave.open(path, "wb") as w: self.piper.synthesize_wav(text, w)
            self.state.set("voice.engine", "piper (in memory)")
        else: subprocess.run(expand(self.cfg["voice"]["tts_cmd"]).replace("{wav}", path), shell=True, input=text, text=True, capture_output=True, timeout=120, check=True)

    def _play(self, path):
        url = str(self.cfg["voice"].get("play_url") or "")
        if url and self.state.get("radar.base"): url = str(self.state.get("radar.base")).rstrip("/") + "/play"   # the bridge address that answered last
        if url:                                                              # the Pi 5's speaker (the radar bridge's /play): its mixer is the deck's one volume
            try:
                with open(path, "rb") as f: wav = f.read()
                with urllib.request.urlopen(urllib.request.Request(url, wav, {"Content-Type": "audio/wav"}), timeout=60) as r:
                    if json.loads(r.read() or b"{}").get("played"): self.state.set("voice.speaker", "pi5"); return
            except Exception as e: self.state.set("voice.error", "play_url: %s" % str(e)[:80])
        if self.av is not None and self.av.online: self.av.play_wav(path); self.state.set("voice.speaker", "satellite")   # the ESP32 satellite
        else:
            self.state.set("voice.speaker", "local")
            self.player = subprocess.Popen(expand(self.cfg["voice"]["play_cmd"]).replace("{wav}", path), shell=True); self.player.wait()

    def transcribe(self, pcm, rate):
        if len(pcm) < rate // 2: return ""                                  # under a quarter of a second: ignore
        path = os.path.join(tempfile.gettempdir(), "deck_voice.wav")
        with wave.open(path, "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)
        self.state.set("voice.status", "transcribing")
        try:
            if self.whisper is not None:
                segs, _ = self.whisper.transcribe(path, beam_size=1, language=self.cfg["voice"].get("language", "en"), vad_filter=True)
                return " ".join(x.text.strip() for x in segs).strip()
            r = subprocess.run(expand(self.cfg["voice"]["stt_cmd"]).replace("{wav}", path), shell=True, capture_output=True, text=True, timeout=120)
            text = " ".join(l.strip() for l in r.stdout.splitlines() if l.strip() and not l.strip().startswith("["))
            if r.returncode != 0 and not text: self.state.set("voice.error", (r.stderr or "stt failed")[-200:])
            return text.replace("[BLANK_AUDIO]", "").strip()
        except Exception as e: self.state.set("voice.error", str(e)); return ""
        finally: self.state.set("voice.status", "idle")

    def say(self, text):
        if self.state.get("voice.muted") or not text.strip(): return
        text = re.sub(r"[*_#`]+", "", text)                                   # markdown is not for reading aloud
        with self.lock:
            self.cancel = False; self.state.set("voice.status", "speaking")
            try:
                parts = [p.strip() for p in re.split(r"(?<=[.!?:;])\s+|\n+", text) if p.strip()] or [text]
                merged = []
                for p in parts:                                                # sentence by sentence: the first words come out early
                    if merged and len(merged[-1]) < 60: merged[-1] += " " + p
                    else: merged.append(p)
                nxt = os.path.join(tempfile.gettempdir(), "deck_tts_0.wav"); self._synthesize(merged[0], nxt)
                for i in range(len(merged)):
                    if self.cancel: break
                    cur = nxt; t = None
                    if i + 1 < len(merged):                                    # synthesize the next sentence while this one plays
                        nxt = os.path.join(tempfile.gettempdir(), "deck_tts_%d.wav" % ((i + 1) % 2))
                        t = threading.Thread(target=self._synthesize, args=(merged[i + 1], nxt)); t.start()
                    self._play(cur)
                    if t: t.join()
            except Exception as e: self.state.set("voice.error", str(e))
            finally: self.player = None; self.state.set("voice.status", "idle")

    def stop(self):
        self.cancel = True; p = self.player
        if p and p.poll() is None: p.terminate()
        if self.av is not None and self.av.online: self.av.stop()
