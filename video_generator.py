"""1920x1080 instructional video: scene script, animation, narration, music and encoding."""
from __future__ import annotations

import copy
import platform
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw

from ai_service import StudioPlan, VideoChanges, safe_text
from engine import (StudioError, dashboard_sheet, ellipsize, fit_text, font, mix, normalize_hex, readable)
from thumbnail_generator import render_sheet, replace_colors, shadowed

SIZE, FPS = (1920, 1080), 24
FADE = 0.4
WORDS_PER_SECOND = 2.6
MIN_SECONDS, MAX_SECONDS = 10, 60


def _join(items, n=3) -> str:
    items = list(items)[:n]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def sheet_scene(sheet: dict, scene_id: str | None = None) -> dict:
    """Narration for one worksheet, built only from what was found in it."""
    name = sheet["name"]
    parts = [f"The {name} sheet" + (f" is organised by {_join(sheet['headers'])}." if sheet["headers"] else ".")]
    if sheet["input_columns"]:
        parts.append(f"Type your information under {_join(sheet['input_columns'])}.")
    if sheet["formula_columns"]:
        parts.append(f"Formulas fill in {_join(sheet['formula_columns'], 2)}.")
    elif sheet["formula_count"]:
        parts.append("It contains formulas, so leave those cells unchanged.")
    return {"id": scene_id or f"sheet:{name}", "kind": "sheet", "sheet": name, "title": name,
            "narration": " ".join(parts), "highlight": "input" if sheet["input_count"] else ""}


def candidate_scenes(analysis: dict) -> list[dict]:
    sheets = analysis["sheets"]
    dash = dashboard_sheet(analysis)
    entry = max(sheets, key=lambda s: (s["role"] == "tracker", s["input_count"]))
    name = analysis["name"].replace("_", " ").replace("-", " ").strip().title()
    scenes = [{"id": "intro", "kind": "intro", "sheet": dash["name"], "title": name, "highlight": "",
               "narration": f"Welcome to {name}. Here is a quick tour of how to use this Excel workbook."}]
    label = "Dashboard overview" if dash["role"] == "dashboard" else f"Start with {dash['name']}"
    kpi = f" It shows {_join([k['label'] for k in dash['kpis']])}." if dash["kpis"] else ""
    scenes.append({"id": "dashboard", "kind": "sheet", "sheet": dash["name"], "title": label, "highlight": "",
                   "narration": f"Here is the {dash['name']} sheet.{kpi}"})
    scenes.append({"id": "overview", "kind": "list", "sheet": dash["name"], "title": "Worksheets",
                   "highlight": "", "narration": f"The workbook has {len(sheets)} worksheet"
                   f"{'s' if len(sheets) > 1 else ''}: {_join([s['name'] for s in sheets], 5)}."})
    if entry["input_count"]:
        cols = f" under {_join(entry['input_columns'])}" if entry["input_columns"] else \
            f", for example in cell {entry['input_examples'][0]}"
        scenes.append({"id": "input", "kind": "sheet", "sheet": entry["name"], "title": "Where to enter data",
                       "highlight": "input",
                       "narration": f"Open {entry['name']} and enter your information{cols}. "
                                    "Input cells are highlighted."})
    calc = max(sheets, key=lambda s: s["formula_count"])
    drop = next(((s, v) for s in sheets for v in s["validations"] if v["type"] == "list"), None)
    cond = next((s for s in sheets if s["conditional_formats"]), None)
    parts, target = [], calc
    if calc["formula_count"]:
        fn = f" using {_join(calc['functions'], 2)}" if calc["functions"] else ""
        parts.append(f"{calc['name']} has formulas{fn}. Do not overwrite the highlighted cells.")
    if drop:
        where = drop[1]["header"] or drop[1]["range"]
        parts.append(f"On {drop[0]['name']}, choose {where} from the dropdown list.")
        target = target if calc["formula_count"] else drop[0]
    if cond:
        parts.append(f"{cond['name']} also uses conditional formatting.")
    if parts:
        title = "Formulas and automation" if calc["formula_count"] else "Helpful input controls"
        scenes.append({"id": "automation", "kind": "sheet", "sheet": target["name"], "title": title,
                       "highlight": "formula" if calc["formula_count"] else "input", "narration": " ".join(parts)})
    scenes.append({"id": "closing", "kind": "closing", "sheet": dash["name"], "title": "You're ready to start",
                   "highlight": "",
                   "narration": (f"Review your results on {dash['name']}. " if dash["role"] == "dashboard" else "")
                                + "Save a copy of the workbook and start entering your own information."})
    return scenes


def default_spec(analysis: dict, duration: int, brand: str = "", voiceover: bool = True,
                 music: bool = False, plan: StudioPlan | None = None, colors: dict | None = None) -> dict:
    duration = int(min(MAX_SECONDS, max(MIN_SECONDS, duration)))
    scenes = candidate_scenes(analysis)
    if plan:
        texts = {s.id: s for s in plan.scenes}
        for scene in scenes:
            if t := texts.get(scene["id"]):
                scene["title"] = safe_text(t.title, analysis, scene["title"], 60)
                scene["narration"] = safe_text(t.narration, analysis, scene["narration"], 320)
    keep = max(2, min(len(scenes), duration // 6))
    priority = ["intro", "input", "closing", "dashboard", "automation", "overview"]
    chosen = sorted(scenes, key=lambda s: priority.index(s["id"]))[:keep]
    return {"scenes": [s for s in scenes if s in chosen], "duration": duration, "brand": brand.strip()[:40],
            "colors": dict(colors or analysis["palette"]), "color_map": [], "font_family": "modern",
            "caption_scale": 1.0, "title_scale": 1.0, "show_captions": True, "layout": "visual_right",
            "voiceover": voiceover, "music": music}


def apply_changes(spec: dict, ch: VideoChanges, analysis: dict) -> dict:
    s = copy.deepcopy(spec)
    data = ch.model_dump(exclude_none=True)
    for key in ("font_family", "show_captions", "layout", "voiceover", "music"):
        if key in data:
            s[key] = data[key]
    replace_colors(s, data.get("replace_from"), data.get("replace_to"))
    for role in ("background", "primary", "accent"):
        if value := normalize_hex(data.get(role)):
            s["colors"][role] = value
    for key in ("caption_scale", "title_scale"):
        if mult := data.get(f"{key}_multiplier"):
            s[key] = round(min(1.7, max(0.7, s[key] * mult)), 3)
    for update in ch.scene_updates:
        for scene in s["scenes"]:
            if scene["id"] == update.id:
                scene["title"] = safe_text(update.title, analysis, scene["title"], 60)
                scene["narration"] = safe_text(update.narration, analysis, scene["narration"], 320)
    sheets = {x["name"]: x for x in analysis["sheets"]}
    for name in ch.add_sheet_explanations:
        if name in sheets and not any(x["id"] == f"sheet:{name}" for x in s["scenes"]):
            at = next((i for i, x in enumerate(s["scenes"]) if x["id"] == "closing"), len(s["scenes"]))
            s["scenes"].insert(at, sheet_scene(sheets[name]))
    remaining = [x for x in s["scenes"] if x["id"] not in ch.remove_scene_ids]
    s["scenes"] = remaining or s["scenes"]
    return s


def timeline(spec: dict) -> list[tuple[float, float]]:
    """(start, length) per scene, weighted by narration length and summing to the duration."""
    weights = [max(8, len(s["narration"].split())) for s in spec["scenes"]]
    out, start = [], 0.0
    for w in weights:
        length = spec["duration"] * w / sum(weights)
        out.append((start, length))
        start += length
    return out


def fit_narration(text: str, seconds: float) -> str:
    """Keep whole sentences that can be spoken and read within the scene."""
    budget = max(6, int((seconds - 0.5) * WORDS_PER_SECOND * 1.15))
    kept, count = [], 0
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        n = len(sentence.split())
        if kept and count + n > budget:
            break
        kept.append(sentence)
        count += n
    words = " ".join(kept).split()
    return " ".join(words[:budget]) + ("…" if len(words) > budget else "")


def caption_chunks(text: str, size: int = 11) -> list[str]:
    """Split by sentence, then into evenly sized pieces so no caption is a stray word."""
    chunks = []
    for sentence in re.split(r"(?<=[.!?:])\s+", text.strip()):
        words = sentence.split()
        parts = max(1, -(-len(words) // size))
        step = max(1, -(-len(words) // parts))
        chunks += [" ".join(words[i:i + step]) for i in range(0, len(words), step)]
    return chunks


class _Scene:
    """Pre-rendered layers for one scene; frame(t) only composites them."""

    def __init__(self, scene, spec, analysis, length, index, total, test_mode):
        c, family = spec["colors"], spec["font_family"]
        self.length, self.spec = length, spec
        bg = c["background"]
        base = Image.new("RGB", SIZE, bg)
        d = ImageDraw.Draw(base)
        d.rectangle((0, 0, 1920, 14), fill=c["primary"])
        text = readable(c["text"], bg, 4.5)
        heading = readable(c["primary"], bg, 3)
        sheet = next((s for s in analysis["sheets"] if s["name"] == scene["sheet"]), analysis["sheets"][0])
        hero = scene["kind"] in ("intro", "closing")
        left = spec["layout"] == "visual_left"
        text_x, text_w = (1330, 510) if left else (80, 510)
        visual_x = 70 if left else 650
        f, lines, lh = fit_text(d, scene["title"], text_w, 400, int(72 * spec["title_scale"]), True, family, 5, 28)
        y = 280 if hero else 220
        d.rounded_rectangle((text_x, y - 45, text_x + 110, y - 33), 6, fill=c["accent"])
        for line in lines:
            d.text((text_x, y), line, font=f, fill=heading)
            y += lh
        note = ""
        if scene["highlight"] == "input":
            note = "Highlighted: cells you edit"
        elif scene["highlight"] == "formula":
            note = "Highlighted: formula cells"
        elif hero:
            note = spec["brand"] or "Excel workbook guide"
        if note:
            nf, nl, nlh = fit_text(d, note, text_w, 100, 32, False, family, 2, 20)
            for line in nl:
                y += 14 if line == nl[0] else 0
                d.text((text_x, y), line, font=nf, fill=text)
                y += nlh
        small = font(26, False, family)
        d.text((80, 50), ellipsize(d, spec["brand"] or analysis["name"], small, 900), font=small, fill=text)
        d.text((1840, 50), f"{index + 1} / {total}", font=small, fill=text, anchor="ra")
        if test_mode:
            d.text((960, 50), "LOCAL TEST MODE · not AI-generated", font=small, fill=text, anchor="ma")
        self.base, self.xy = base, (visual_x, 120)
        size = (1200, 740)
        highlight = scene["highlight"]
        if scene["kind"] == "list":
            self.states = [self._list(analysis, size, n) for n in range(1, min(len(analysis["sheets"]), 8) + 1)]
            self.pulse = None
        else:
            self.states = [render_sheet(sheet, size, spec, reveal=r) for r in (0.2, 0.4, 0.6, 0.8, 1.0)]
            self.pulse = render_sheet(sheet, size, spec, highlight=highlight) if highlight else None
        self.framed = base.copy()
        shadowed(self.framed, self.states[-1], self.xy, 22, 22)
        chunks = caption_chunks(fit_narration(scene["narration"], length)) if spec["show_captions"] else []
        self.captions = [self._caption(chunk) for chunk in chunks]
        words = np.cumsum([len(chunk.split()) for chunk in chunks])
        self.caption_ends = words / words[-1] if chunks else words

    def _caption_index(self, t):
        """Each caption stays on screen in proportion to its word count."""
        return min(len(self.captions) - 1, int(np.searchsorted(self.caption_ends, t / self.length, "right")))

    def _list(self, analysis, size, count):
        c, family = self.spec["colors"], self.spec["font_family"]
        img = Image.new("RGB", size, "#FFFFFF")
        d = ImageDraw.Draw(img)
        sheets = analysis["sheets"]
        row = min(88, (size[1] - 60) // min(len(sheets), 8))
        for i, s in enumerate(sheets[:count][:8]):
            y = 30 + i * row
            d.rounded_rectangle((30, y, 1170, y + row - 12), 16, fill=mix(c["primary"], "#FFFFFF", 0.9))
            d.rounded_rectangle((30, y, 44, y + row - 12), 6, fill=c["accent"])
            label = s["name"] if i < 7 or len(sheets) <= 8 else f"{s['name']} (+{len(sheets) - 8} more)"
            f = font(32, True, family)
            d.text((70, y + (row - 12) / 2), ellipsize(d, label, f, 420), font=f, fill="#17202A", anchor="lm")
            f = font(24, False, family)
            d.text((520, y + (row - 12) / 2), ellipsize(d, s["purpose"], f, 630), font=f, fill="#4A535C", anchor="lm")
        return img

    def _caption(self, chunk):
        family = self.spec["font_family"]
        size = int(40 * self.spec["caption_scale"])
        probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
        f, lines, lh = fit_text(probe, chunk, 1640, 170, size, True, family, 2, 24)
        w = int(max(probe.textlength(x, font=f) for x in lines)) + 80
        h = lh * len(lines) + 34
        img = Image.new("RGB", (w, h), "#12161C")
        d = ImageDraw.Draw(img)
        for i, line in enumerate(lines):
            d.text((w / 2, 17 + i * lh), line, font=f, fill="#FFFFFF", anchor="ma")
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), 20, fill=235)
        return img, mask

    def frame(self, t: float) -> Image.Image:
        build = min(1.6, self.length * 0.4)
        if t < build:
            p = t / build
            img = self.base.copy()
            offset = int((1 - min(1, p * 2) ** 0.5) * 90)
            state = self.states[min(len(self.states) - 1, int(p * len(self.states)))]
            img.paste(state, (self.xy[0], self.xy[1] + offset))
        else:
            img = self.framed.copy()
            if self.pulse is not None:
                alpha = 0.55 + 0.45 * np.sin((t - build) * 3.2)
                state = Image.blend(self.states[-1], self.pulse, float(max(0.0, min(1.0, alpha))))
                img.paste(state, self.xy)
        if self.captions:
            cap, mask = self.captions[min(len(self.captions) - 1, self._caption_index(t))]
            img.paste(cap, ((1920 - cap.width) // 2, 1050 - cap.height), mask)
        d = ImageDraw.Draw(img)
        d.rectangle((0, 1068, int(1920 * min(1, t / self.length)), 1080), fill=self.spec["colors"]["accent"])
        return img


# ---------------------------------------------------------------- audio
def _run(cmd: list[str], timeout: int = 180) -> None:
    subprocess.run(cmd, check=True, capture_output=True, timeout=timeout)


def _speak(text: str, out: Path) -> bool:
    """Free local text-to-speech: espeak-ng/espeak, macOS say, Windows SAPI, or ffmpeg flite."""
    txt = out.with_suffix(".txt")
    txt.write_text(text.replace("…", "."), encoding="utf-8")
    commands = []
    if exe := shutil.which("espeak-ng") or shutil.which("espeak"):
        commands.append([exe, "-v", "en-us", "-s", "160", "-w", str(out), "-f", str(txt)])
    if platform.system() == "Darwin" and shutil.which("say"):
        commands.append(["say", "-o", str(out), "--data-format=LEI16@22050", "-f", str(txt)])
    if platform.system() == "Windows":
        script = ("Add-Type -AssemblyName System.Speech;$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
                  f"$s.SetOutputToWaveFile('{str(out).replace(chr(39), chr(39) * 2)}');"
                  f"$s.Speak((Get-Content -Raw -Encoding UTF8 '{str(txt).replace(chr(39), chr(39) * 2)}'));$s.Dispose()")
        commands.append(["powershell", "-NoProfile", "-Command", script])
    if exe := shutil.which("ffmpeg"):  # only works when ffmpeg was built with libflite
        commands.append([exe, "-y", "-f", "lavfi", "-i", f"flite=textfile={txt.name}:voice=slt", str(out)])
    for cmd in commands:
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=60, cwd=out.parent)
            if out.exists() and out.stat().st_size > 1000:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def _wav_seconds(path: Path) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / w.getframerate()
    except (wave.Error, EOFError, ZeroDivisionError):
        return 0.0


def _music(path: Path, seconds: float, rate: int = 22050) -> None:
    """Original soft chord pad synthesised locally (no third-party audio)."""
    t = np.arange(int(seconds * rate)) / rate
    chords = [(261.6, 329.6, 392.0), (220.0, 261.6, 329.6), (174.6, 220.0, 261.6), (196.0, 246.9, 293.7)]
    out = np.zeros_like(t)
    for i in range(int(seconds // 4) + 1):
        seg = (t >= i * 4) & (t < i * 4 + 4)
        local = t[seg] - i * 4
        env = np.minimum(1, np.minimum(local / 0.8, (4 - local) / 0.8))
        out[seg] = sum(np.sin(2 * np.pi * f * local) for f in chords[i % 4]) * env / 3
    out *= np.minimum(1, np.minimum(t / 1.0, (seconds - t) / 1.5)).clip(0)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((out * 0.5 * 32767).astype(np.int16).tobytes())


def build_audio(spec: dict, times, work: Path) -> tuple[Path | None, list[str]]:
    warnings, inputs, filters = [], [], []
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    if spec["voiceover"]:
        failed = 0
        for i, (scene, (start, length)) in enumerate(zip(spec["scenes"], times)):
            clip = work / f"voice{i}.wav"
            if not _speak(fit_narration(scene["narration"], length), clip) or not _wav_seconds(clip):
                failed += 1
                continue
            tempo = min(1.6, max(1.0, _wav_seconds(clip) / max(0.5, length - 0.4)))
            n = len(inputs)
            inputs.append(clip)
            filters.append(f"[{n}:a]atempo={tempo:.3f},atrim=0:{length - 0.2:.3f},"
                           f"adelay={int((start + 0.2) * 1000)}:all=1,aresample=44100[a{n}]")
        if failed:
            warnings.append(f"Voiceover unavailable for {failed} scene(s): no working local speech engine "
                            "(install espeak-ng). The video continues with captions.")
    if spec["music"]:
        try:
            clip = work / "music.wav"
            _music(clip, spec["duration"])
            n = len(inputs)
            inputs.append(clip)
            filters.append(f"[{n}:a]volume={0.12 if spec['voiceover'] else 0.3},aresample=44100[a{n}]")
        except OSError as exc:
            warnings.append(f"Background music skipped: {exc}")
    if not inputs:
        return None, warnings
    labels = "".join(f"[a{i}]" for i in range(len(inputs)))
    graph = ";".join(filters) + (f";{labels}amix=inputs={len(inputs)}:duration=longest:normalize=0,"
                                 f"apad,atrim=0:{spec['duration']}[out]")
    out = work / "audio.m4a"
    cmd = [ffmpeg, "-y"] + [x for p in inputs for x in ("-i", str(p))] + \
          ["-filter_complex", graph, "-map", "[out]", "-c:a", "aac", "-b:a", "128k", str(out)]
    try:
        _run(cmd)
        return out, warnings
    except (OSError, subprocess.SubprocessError):
        return None, warnings + ["Audio mixing failed; the video was created without sound."]


# ---------------------------------------------------------------- encoding
def _encode(frame_at, duration: float, path: Path, fps: int, progress) -> str:
    """Encode with MoviePy when installed; otherwise stream frames straight to imageio-ffmpeg."""
    total = int(round(duration * fps))
    try:
        from moviepy import VideoClip
    except ImportError:
        VideoClip = None
    if VideoClip is not None:
        def tracked(t):
            progress(min(0.95, t / duration * 0.95))
            return np.asarray(frame_at(t))
        try:
            clip = VideoClip(tracked, duration=duration)
            try:
                clip.write_videofile(str(path), fps=fps, codec="libx264", audio=False, preset="veryfast",
                                     ffmpeg_params=["-pix_fmt", "yuv420p", "-crf", "23"], logger=None)
            finally:
                clip.close()
            return "moviepy"
        except Exception:
            path.unlink(missing_ok=True)  # fall through to the direct encoder
    writer = imageio_ffmpeg.write_frames(str(path), SIZE, fps=fps, codec="libx264", macro_block_size=8,
                                         pix_fmt_out="yuv420p", ffmpeg_log_level="error",
                                         output_params=["-preset", "veryfast", "-crf", "23"])
    writer.send(None)
    try:
        for i in range(total):
            writer.send(frame_at(i / fps).tobytes())
            if i % fps == 0:
                progress(0.95 * i / total)
    finally:
        writer.close()
    return "imageio-ffmpeg"


def render_video(spec: dict, analysis: dict, out_path: str, test_mode: bool = False,
                 progress=lambda p: None, fps: int = FPS) -> dict:
    """Render the MP4 atomically. Returns {'path', 'warnings', 'audio', 'encoder'}."""
    out = Path(out_path)
    times = timeline(spec)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            scenes = [_Scene(s, spec, analysis, length, i, len(times), test_mode)
                      for i, (s, (_, length)) in enumerate(zip(spec["scenes"], times))]
            fade_color = Image.new("RGB", SIZE, spec["colors"]["background"])

            def frame_at(t):
                i = next((k for k, (s, n) in enumerate(times) if t < s + n), len(times) - 1)
                local, length = t - times[i][0], times[i][1]
                img = scenes[i].frame(local)
                edge = min(local, length - local) / FADE
                return Image.blend(fade_color, img, max(0.0, edge)) if edge < 1 else img

            silent = work / "video.mp4"
            encoder = _encode(frame_at, spec["duration"], silent, fps, progress)
            audio, warnings = build_audio(spec, times, work)
            final = silent
            if audio:
                muxed = work / "final.mp4"
                try:
                    _run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-i", str(silent), "-i", str(audio),
                          "-c", "copy", "-t", str(spec["duration"]), "-movflags", "+faststart", str(muxed)])
                    final = muxed
                except (OSError, subprocess.SubprocessError):
                    warnings.append("Could not attach audio; delivering the silent video.")
                    audio = None
            shutil.move(str(final), out)
    except (OSError, ValueError, RuntimeError, MemoryError, subprocess.SubprocessError) as exc:
        raise StudioError(f"Video rendering failed: {type(exc).__name__}: {str(exc)[:200]}") from exc
    progress(1.0)
    return {"path": str(out), "warnings": warnings, "audio": bool(audio), "encoder": encoder}
